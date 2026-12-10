from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from navigan.modules.migration_management.validation_contracts import ValidationTask
from navigan.modules.migration_management.validation_core import CheckError, namespace_policy_observation
from navigan.modules.migration_management.validation_jobs import (
    record_eks_admission_run,
    run_eks_admission_job, run_leased_nonpersisting_check,
)
from navigan.modules.migration_management.validation_preparation import digest
from navigan.modules.migration_management.validation_placement import placement_observations
from navigan.modules.migration_management.validation_results import (
    admission_evidence_record,
    persist_admission_evidence,
    read_job_evidence,
)

from test_migration_validation_contracts import NOW, plan


@pytest.fixture
def check():
    document = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "apps"},
    }
    task = ValidationTask(
        taskId="admission", capability="KUBERNETES_ADMISSION",
        inputDigest=digest(document), validationMode="TARGET_CONTEXT",
    )
    approved = plan(tasks=[task])
    job = {
        "job_id": "RUN-test", "plan_id": approved.planId,
        "plan_digest": approved.plan_digest(), "lease_token": "fixture",
    }
    db, transport = Mock(), Mock()
    db.execute.return_value.fetchone.return_value = {"job_id": job["job_id"]}
    transport.request.return_value = document
    return db, job, approved, task, document, transport


def test_run_checks_current_binding_and_lease_then_sends_dry_run(check):
    db, job, approved, _, document, transport = check
    result = run_leased_nonpersisting_check(*check, current_binding=lambda: approved.binding)

    sql, params = db.execute.call_args.args
    assert "j.status='RUNNING'" in sql and "p.approved_plan_digest=j.plan_digest" in sql
    assert "j.lease_until>clock_timestamp()" in sql
    assert params == [
        job["job_id"], approved.planId, approved.plan_digest(), job["lease_token"],
        "EKS", approved.createdAt, approved.validUntil,
    ]
    transport.request.assert_called_once_with(
        "POST", "/apis/apps/v1/namespaces/apps/deployments",
        body=document, query={"dryRun": "All", "fieldValidation": "Strict"},
    )
    assert result["outcome"] == "PASSED"


@pytest.mark.parametrize(("failure", "code"), [
    ("lease", "VALIDATION_LEASE_INACTIVE"),
    ("binding", "VALIDATION_BINDING_CHANGED"),
    ("digest", "VALIDATION_LEASE_PLAN_MISMATCH"),
])
def test_stale_job_cannot_send_request(check, failure, code):
    db, job, approved, _, _, transport = check
    binding = approved.binding
    if failure == "lease":
        db.execute.return_value.fetchone.return_value = None
    elif failure == "binding":
        binding = binding.model_copy(update={"migrationVersion": 2})
    else:
        job["plan_digest"] = "b" * 64

    with pytest.raises(CheckError, match=code):
        run_leased_nonpersisting_check(*check, current_binding=lambda: binding)

    transport.request.assert_not_called()



@pytest.mark.parametrize("first_rejected", [False, True])
def test_eks_admission_runner_checks_bound_document_under_the_job_lease(
    check, monkeypatch, first_rejected,
):
    from navigan.modules.migration_management import validation_eks_credentials
    from navigan.modules.migration_management import validation_eks_transport

    db, job, approved, task, document, transport = check
    second_document = {**document, "metadata": {"name": "second", "namespace": "apps"}}
    second_task = task.model_copy(update={"taskId": "second", "inputDigest": digest(second_document)})
    approved = approved.model_copy(update={"tasks": [task, second_task]})
    job["plan_digest"] = approved.plan_digest()
    first_response = CheckError("EKS_VALIDATION_HTTP_422") if first_rejected else document
    transport.request.side_effect = [
        {"apiVersion": "v1", "kind": "ResourceQuotaList", "metadata": {},
         "items": [{"metadata": {"namespace": "apps"}}]},
        {"apiVersion": "v1", "kind": "LimitRangeList", "metadata": {}, "items": []},
        first_response, second_document,
    ]
    registration = {
        "binding": approved.binding,
        "region": "ap-south-1",
        "clusterArn": "arn:aws:eks:ap-south-1:111111111111:cluster/demo-eks",
        "workerRoleArn": "arn:aws:iam::111111111111:role/validator",
    }
    loader = Mock(return_value=registration)
    session = Mock()
    token = Mock()
    provider = Mock(return_value=token)
    constructor = Mock(return_value=transport)
    monkeypatch.setattr(validation_eks_credentials, "EksTokenProvider", provider)
    monkeypatch.setattr(validation_eks_transport, "EksValidationTransport", constructor)

    result = run_eks_admission_job(
        db, job, approved, {task.taskId: document, second_task.taskId: second_document},
        session=session, load_target_registration=loader,
    )

    provider.assert_called_once_with(
        session=session, cluster_name="demo-eks", region="ap-south-1",
        expected_role_arn=registration["workerRoleArn"],
    )
    constructor.assert_called_once_with(
        registered_arn=registration["clusterArn"], region="ap-south-1",
        namespaces={"apps"}, token_provider=token, client=session.client.return_value,
    )
    assert loader.call_count == 5
    assert db.execute.call_count == 4
    assert transport.request.call_count == 4
    assert transport.request.call_args_list[0].args == ("GET", "/api/v1/namespaces/apps/resourcequotas")
    assert transport.request.call_args_list[1].args == ("GET", "/api/v1/namespaces/apps/limitranges")
    assert result[task.taskId]["namespacePolicy"] == {
        "status": "POLICIES_OBSERVED", "resourceQuotas": 1, "limitRanges": 0,
    }
    assert result[second_task.taskId]["outcome"] == "PASSED"
    if first_rejected:
        assert result[task.taskId]["outcome"] == "REMEDIATION_REQUIRED"
        assert result[task.taskId]["reason"] == "EKS_VALIDATION_HTTP_422"
    else:
        assert result[task.taskId]["outcome"] == "PASSED"


def test_partial_quota_list_does_not_report_an_empty_namespace():
    transport = Mock()
    transport.request.return_value = {
        "apiVersion": "v1", "kind": "ResourceQuotaList",
        "metadata": {"continue": "next-page"}, "items": [],
    }
    authorize = Mock()

    assert namespace_policy_observation(transport, "apps", authorize) == {"status": "UNAVAILABLE"}
    authorize.assert_called_once_with()
    transport.request.assert_called_once()


def test_rendered_stateful_workload_placement_uses_target_inventory():
    workload = {
        "kind": "StatefulSet", "metadata": {"name": "db", "namespace": "apps"},
        "spec": {
            "template": {"spec": {
                "containers": [{"resources": {"requests": {"cpu": "100m", "memory": "128Mi"}}}],
                "nodeSelector": {"pool": "data"},
            }},
            "volumeClaimTemplates": [{
                "metadata": {"name": "data"},
                "spec": {"storageClassName": "gp3", "accessModes": ["ReadWriteOnce"],
                         "resources": {"requests": {"storage": "1Gi"}}},
            }],
        },
    }
    snapshot = {
        "nodeCapacity": [{"allocatableCpu": "1", "allocatableMemory": "1Gi",
                          "unschedulable": False, "taintCount": 0, "nodeLabels": {"pool": "data"}}],
        "nodeCapacityCoverage": {"observedNodes": 1, "nodesWithCapacity": 1},
        "storageClasses": ["gp3"],
        "storageClassDetails": [{"name": "gp3", "provisioner": "ebs.csi.aws.com",
                                 "volumeBindingMode": "WaitForFirstConsumer"}],
        "csiDrivers": ["ebs.csi.aws.com"],
    }

    assert placement_observations(workload, snapshot) == {
        "scheduling": "CANDIDATE_NODES_OBSERVED", "storage": "CLASS_AND_DRIVER_OBSERVED",
    }
    snapshot["nodeCapacity"][0]["nodeLabels"]["pool"] = "different"
    snapshot["csiDrivers"] = []
    assert placement_observations(workload, snapshot) == {
        "scheduling": "NO_CANDIDATE_NODES_OBSERVED", "storage": "PENDING_EVIDENCE",
    }
    assert placement_observations(workload, {}) == {
        "scheduling": "PENDING_EVIDENCE", "storage": "PENDING_EVIDENCE",
    }


def test_eks_admission_runner_rejects_changed_input_before_accessing_target(check):
    db, job, approved, task, document, _ = check
    loader, session = Mock(), Mock()
    modified = {**document, "metadata": {"name": "changed", "namespace": "apps"}}

    with pytest.raises(CheckError, match="VALIDATION_TASK_INPUTS_MISMATCH"):
        run_eks_admission_job(
            db, job, approved, {task.taskId: modified},
            session=session, load_target_registration=loader,
        )

    loader.assert_not_called()
    session.client.assert_not_called()


def test_admission_evidence_binds_run_and_excludes_raw_response(check):
    _, job, approved, task, document, _ = check
    result = {
        "outcome": "REMEDIATION_REQUIRED",
        "mode": task.validationMode,
        "check": "DRY_RUN_CREATE",
        "inputDigest": task.inputDigest,
        "reason": "EKS_VALIDATION_HTTP_422",
        "rawResponse": "private Kubernetes response",
        "namespacePolicy": {
            "status": "POLICIES_OBSERVED", "resourceQuotas": 1, "limitRanges": 0,
            "rawPolicy": "private policy body",
        },
    }
    evidence, report = admission_evidence_record(
        approved, task, document, result, run_id=job["job_id"], executor_id="EXEC-test",
        observed_at=NOW, expires_at=approved.validUntil + timedelta(minutes=1),
    )

    assert evidence.planDigest == job["plan_digest"]
    assert evidence.taskId == task.taskId
    assert evidence.runId == job["job_id"]
    assert evidence.reportDigest == digest(report)
    assert evidence.expiresAt == approved.validUntil
    assert report["reason"] == "EKS_VALIDATION_HTTP_422"
    assert report["resource"]["namespace"] == "apps"
    assert "rawResponse" not in report
    assert report["namespacePolicy"] == {
        "status": "POLICIES_OBSERVED", "resourceQuotas": 1, "limitRanges": 0,
    }


def test_evidence_write_requires_live_lease_and_approved_plan(check):
    db, job, approved, task, document, _ = check
    report = {
        "outcome": "PASSED",
        "mode": task.validationMode,
        "check": "DRY_RUN_CREATE",
        "inputDigest": task.inputDigest,
    }
    db.execute.return_value.fetchone.return_value = None
    with pytest.raises(CheckError, match="VALIDATION_EVIDENCE_WRITE_REJECTED"):
        persist_admission_evidence(
            db, job, approved, task, document, report, executor_id="EXEC-test",
            observed_at=NOW, expires_at=approved.validUntil,
        )

    sql, params = db.execute.call_args.args
    assert "j.lease_token = %s" in sql
    assert "p.approved_plan_digest = j.plan_digest" in sql
    assert "FOR UPDATE OF p, j" in sql
    assert params[:5] == [job["job_id"], approved.planId, approved.plan_digest(),
                          job["lease_token"], "EKS"]


def test_reads_only_current_digest_bound_evidence(check):
    db, job, approved, task, document, _ = check
    now = datetime.now(timezone.utc)
    approved = approved.model_copy(update={
        "createdAt": now - timedelta(minutes=2),
        "validUntil": now + timedelta(minutes=5),
    })
    evidence, report = admission_evidence_record(
        approved, task, document,
        {"mode": "TARGET_CONTEXT", "outcome": "PASSED", "check": "DRY_RUN_CREATE",
         "inputDigest": task.inputDigest},
        run_id=job["job_id"], executor_id="EXEC-test", observed_at=now, expires_at=approved.validUntil,
    )
    row = {
        "job_id": job["job_id"], "status": "COMPLETED",
        "evidence": evidence.model_dump(mode="json"), "report": report,
    }
    db.execute.return_value.fetchall.return_value = [
        row,
        {**row, "report": {**report, "resource": {**report["resource"], "name": "tampered"}}},
    ]

    result = read_job_evidence(db, approved.binding.migrationId, approved.planId, approved.plan_digest())

    assert db.execute.call_args.args[1] == [
        approved.binding.migrationId, approved.planId, approved.plan_digest(),
    ]
    assert result == {"status": "COMPLETED", "admissionFindings": [{
        "taskId": task.taskId, "resource": report["resource"], "outcome": "PASSED", "reason": None,
    }]}


def test_completes_run_only_after_recording_the_full_approved_task_set(check):
    db, job, approved, task, document, _ = check
    result = {
        "outcome": "PASSED", "mode": "TARGET_CONTEXT",
        "check": "DRY_RUN_CREATE", "inputDigest": task.inputDigest,
    }
    options = dict(
        current_binding=lambda: approved.binding, executor_id="EXEC-test",
        observed_at=NOW, expires_at=approved.validUntil,
    )

    with pytest.raises(CheckError, match="VALIDATION_ADMISSION_RESULTS_INCOMPLETE"):
        record_eks_admission_run(db, job, approved, {task.taskId: document}, {}, **options)
    db.execute.assert_not_called()

    record_eks_admission_run(
        db, job, approved, {task.taskId: document}, {task.taskId: result}, **options,
    )
    evidence_write, close_run = db.execute.call_args_list
    assert "INSERT INTO migration_management.validation_job_evidence" in evidence_write.args[0]
    assert "lease_token = %s" in close_run.args[0]
    assert "p.approved_plan_digest = j.plan_digest" in close_run.args[0]
    assert close_run.args[1] == [
        job["job_id"], approved.planId, approved.plan_digest(),
        job["lease_token"], approved.validUntil,
    ]


def test_registered_worker_checks_private_namespace_before_reporting_readiness(monkeypatch):
    from navigan.modules.migration_management import validation_worker

    transport = Mock()
    transport.request.side_effect = [
        {"kind": "Namespace", "metadata": {"name": "apps"}, "status": {"phase": "Active"}},
        {"kind": "Namespace", "metadata": {"name": "other"}, "status": {"phase": "Terminating"}},
    ]
    create_transport = Mock(return_value=transport)
    monkeypatch.setattr(validation_worker, "EksValidationTransport", create_transport)
    monkeypatch.setattr(validation_worker, "EksTokenProvider", Mock())
    cluster = "arn:aws:eks:ap-south-1:111111111111:cluster/demo"
    role = "arn:aws:iam::111111111111:role/validator"
    registration = {
        "target_cluster_id": "CLU-test", "cluster_arn": cluster,
        "worker_role_arn": role, "allowed_namespaces": ["apps", "other"],
    }
    options = {"target_id": "CLU-test", "cluster_arn": cluster, "region": "ap-south-1", "role_arn": role}
    with pytest.raises(CheckError, match="VALIDATION_EKS_REGISTRATION_CHANGED"):
        validation_worker.prove_target_access(Mock(), registration, **{**options, "target_id": "CLU-other"})
    create_transport.assert_not_called()
    with pytest.raises(CheckError, match="VALIDATION_WORKER_NAMESPACE_UNAVAILABLE"):
        validation_worker.prove_target_access(Mock(), registration, **options)
    assert create_transport.call_args.kwargs["private_only"] is True
    assert [call.args for call in transport.request.call_args_list] == [
        ("GET", "/api/v1/namespaces/apps"), ("GET", "/api/v1/namespaces/other"),
    ]
