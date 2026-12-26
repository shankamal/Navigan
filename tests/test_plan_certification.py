"""Offline contract tests spanning the runner, StatusFunction and apply gate."""

from copy import deepcopy
import os
from unittest.mock import MagicMock

import pytest

from navigan.modules.cluster_management import certification, plan_policy
from navigan.modules.cluster_management.repository import serialize
from navigan.shared.errors import ApiError
from test_system_node_plan import functions, inputs
from test_provisioning import cluster, configured


def scenario(monkeypatch):
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "project:build")
    runner = functions()
    runner.update(plan_policy=plan_policy, os=os)
    plan, request, after = inputs()
    request.update(clusterId="CLU-test", mode="plan", executionId="run-1", terraformModuleVersion="1.0.0")
    plan["complete"] = True
    plan["resource_changes"][0]["mode"] = "managed"
    after["capacity_type"] = "ON_DEMAND"
    return runner, plan, request, after


@pytest.mark.parametrize("action", ["create", "update", "no-op"])
def test_managed_contract_round_trip(monkeypatch, plan_evidence, action):
    runner, plan, request, after = scenario(monkeypatch)
    plan["resource_changes"][0]["change"]["actions"] = [action]
    row = {**cluster(), "configuration": request["configuration"]}
    result, build, s3 = plan_evidence(row, name="system")
    validation = {"valid": True, "error_count": 0, "warning_count": 1}
    result["securityScan"], result["certification"] = runner["assess_plan"](
        plan, request, validation, row["plan_sha256"]
    )
    cb = MagicMock()
    cb.batch_get_builds.return_value = {"builds": [build]}
    monkeypatch.setattr(certification.boto3, "client", lambda service: cb)
    proof = certification.verify_result(row, result, s3)
    cb.batch_get_builds.assert_called_once_with(ids=["project:build"])
    row["workflow"]["certification"] = proof
    assert certification.certified(row)
    request.update(
        mode="apply", approvedPolicyVersion=proof["policyVersion"], approvedPlanFacts=proof["facts"]
    )
    runner["require_approved_plan"](plan, request, validation, row["plan_sha256"])
    after["taint"] = []
    with pytest.raises(ValueError):
        runner["require_approved_plan"](plan, request, validation, row["plan_sha256"])


@pytest.mark.parametrize(
    "fault",
    [
        "incomplete",
        "unknown",
        "empty",
        "application",
        "duplicate",
        "adoptedNew",
        "spot",
        "labels",
        "platform",
        "purpose",
        "taint",
        "minimum",
        "desired",
        "wrongAddress",
        "deleted",
    ],
)
def test_no_false_positive_on_managed_plan(monkeypatch, fault):
    runner, plan, request, after = scenario(monkeypatch)
    resource = plan["resource_changes"][0]
    groups = request["configuration"]["nodeGroups"]
    if fault == "incomplete":
        del plan["complete"]
    elif fault == "unknown":
        after["labels"] = None
        resource["change"]["after_unknown"] = {"labels": True}
    elif fault == "empty":
        groups.clear()
    elif fault == "application":
        groups[0]["purpose"] = "APPLICATION"
    elif fault == "duplicate":
        plan["resource_changes"].append(deepcopy(resource))
    elif fault == "adoptedNew":
        groups[0]["managementMode"] = "ADOPTED"
        plan["resource_changes"] = [{"type": "aws_eks_cluster", "change": {"actions": ["create"]}}]
    elif fault == "spot":
        after["capacity_type"] = "SPOT"
    elif fault == "labels":
        del after["labels"]
        del after["taint"]
    elif fault == "platform":
        del after["labels"]["navigan.io/platform-services"]
    elif fault == "purpose":
        del after["labels"]["navigan.io/node-purpose"]
    elif fault == "taint":
        after["taint"][0]["effect"] = "PREFER_NO_SCHEDULE"
    elif fault == "minimum":
        after["scaling_config"][0]["min_size"] = 1
    elif fault == "desired":
        after["scaling_config"][0]["desired_size"] = 1
    elif fault == "wrongAddress":
        resource["address"] = "unrelated"
    elif fault == "deleted":
        resource["change"]["actions"] = ["delete"]
    _, proof = runner["assess_plan"](plan, request, {"valid": True, "error_count": 0}, "a" * 64)
    assert proof["status"] == "FAILED"
    assert False in proof["checks"].values()


@pytest.mark.parametrize("module_version", ["1.0.0", "1.1.0"])
@pytest.mark.parametrize("missing", [("labels",), ("taint",), ("labels", "taint")])
def test_new_managed_pool_cannot_inherit_legacy_reconciliation_exemption(
    monkeypatch, module_version, missing
):
    runner, plan, request, after = scenario(monkeypatch)
    request["terraformModuleVersion"] = module_version
    request["configuration"]["nodeGroups"] = [
        {"name": "system", "purpose": "SYSTEM", "managementMode": "MANAGED"}
    ]
    for kind, address in (("aws_eks_cluster", "this"), ("aws_launch_template", 'node["system"]')):
        plan["resource_changes"].append(
            {
                "mode": "managed",
                "type": kind,
                "address": f"{kind}.{address}",
                "change": {"actions": ["create"], "after": {}},
            }
        )
    for field in missing:
        del after[field]
    # Even if the historical scan skips 1.0.0 and reports success, the saved
    # plan facts must independently block certification and apply.
    validation = {"valid": True, "error_count": 0, "warning_count": 1}
    assert runner["security_scan"](plan, request)["status"] == "FAILED"
    monkeypatch.setitem(runner, "security_scan", lambda *_: {"status": "PASSED"})
    _, proof = runner["assess_plan"](plan, request, validation, "a" * 64)
    assert proof["checks"]["securityPolicy"] is True
    assert proof["status"] == "FAILED"
    if "labels" in missing:
        assert not proof["checks"]["platformServices"] and not proof["checks"]["systemPurpose"]
    if "taint" in missing:
        assert not proof["checks"]["systemOnly"]
    request.update(mode="apply", approvedPolicyVersion=plan_policy.VERSION, approvedPlanFacts=proof["facts"])
    with pytest.raises(ValueError, match="approved Terraform policy"):
        runner["require_approved_plan"](plan, request, validation, "a" * 64)


def test_existing_adopted_group_remains_outside_managed_scope(monkeypatch):
    runner, plan, request, _ = scenario(monkeypatch)
    request["configuration"]["nodeGroups"][0]["managementMode"] = "ADOPTED"
    plan["resource_changes"] = [
        {"type": "aws_eks_cluster", "mode": "managed", "change": {"actions": ["no-op"]}}
    ]
    _, proof = runner["assess_plan"](plan, request, {"valid": True, "error_count": 0}, "a" * 64)
    assert proof["status"] == "PASSED"
    assert proof["scope"] == "adopted"
    assert proof["checks"]["existingAdoptedPool"]


@pytest.mark.parametrize(
    "fault",
    [
        "legacy",
        "image",
        "project",
        "build",
        "status",
        "bytes",
        "empty",
        "policy",
        "checks",
        "hash",
        "pool",
        "cluster",
        "execution",
        "mode",
        "security",
        "validation",
        "incomplete",
        "noRead",
    ],
)
def test_callback_rejects_unverified_result(plan_evidence, fault):
    row = {**cluster(), "configuration": {"nodeGroups": [{"name": "general"}]}}
    result, build, s3 = plan_evidence(row)
    cert = result["certification"]
    cert["artifactVerified"] = True
    if fault == "legacy":
        result["certification"] = {"status": "PASSED"}
    elif fault == "image":
        build["environment"]["image"] = "runner:latest"
    elif fault == "project":
        build["projectName"] = "other"
    elif fault == "build":
        build["id"] = "project:other"
    elif fault == "status":
        build["buildStatus"] = "FAILED"
    elif fault == "bytes":
        s3.get_object.return_value["Body"].iter_chunks.return_value = [b"other"]
    elif fault == "empty":
        s3.get_object.return_value["Body"].iter_chunks.return_value = []
    elif fault == "policy":
        cert["policyVersion"] = "old"
    elif fault == "checks":
        del cert["checks"]["systemOnly"]
    elif fault == "hash":
        cert["planSha256"] = "b" * 64
    elif fault == "pool":
        cert["systemGroup"] = "other"
    elif fault == "cluster":
        cert["clusterId"] = "other"
    elif fault == "execution":
        cert["executionId"] = "other"
    elif fault == "mode":
        result["mode"] = "storage-plan"
    elif fault == "security":
        result["securityScan"]["blockingFindings"] = 1
    elif fault == "validation":
        result["validation"]["valid"] = False
    elif fault == "incomplete":
        del cert["facts"]["systemOnly"]
    elif fault == "noRead":
        s3.get_object.side_effect = OSError()
    denied = certification.verify_result(row, result, s3, build=build)
    assert denied["status"] == "FAILED"
    assert not denied.get("artifactVerified")


@pytest.mark.parametrize("fault", ["pin", "hash", "key", "tenant", "group", "scope", "check", "old", "build"])
def test_invalid_apply_is_blocked_before_any_write(monkeypatch, plan_evidence, fault):
    provisioner, s3, cb = configured(monkeypatch)
    row = {**cluster(), "status": "PLAN_READY", "configuration": {"nodeGroups": [{"name": "general"}]}}
    plan_evidence(row)
    if fault == "pin":
        monkeypatch.setenv("TERRAFORM_RUNNER_IMAGE", os.environ["TERRAFORM_RUNNER_IMAGE"][:-1] + "d")
        assert serialize(row)["workflow"]["certification"]["status"] == "FAILED"
        assert row["workflow"]["certification"]["status"] == "PASSED"
    elif fault == "hash":
        row["plan_sha256"] = "a" * 64
    elif fault == "key":
        row["plan_artifact_key"] = "executions/other/terraform.tfplan"
    elif fault == "tenant":
        row["customer_id"] = "other"
    elif fault == "group":
        row["configuration"]["nodeGroups"][0]["name"] = "changed"
    elif fault == "check":
        del row["workflow"]["certification"]["checks"]["minimum"]
    elif fault == "old":
        row["workflow"]["certification"] = {"status": "PASSED"}
    elif fault == "build":
        row["provider_execution_id"] = "project:other"
    with pytest.raises(ApiError) as error:
        provisioner.start("storage-apply" if fault == "scope" else "apply", row, {})
    assert error.value.code == "PLAN_NOT_CERTIFIED"
    s3.put_object.assert_not_called()
    cb.start_build.assert_not_called()


@pytest.mark.parametrize("mode", ["stop", "start", "delete"])
def test_lifecycle_keeps_original_runner_without_certification(monkeypatch, mode):
    provisioner, _, cb = configured(monkeypatch)
    monkeypatch.delenv("TERRAFORM_RUNNER_IMAGE")
    row = cluster()
    before = deepcopy(row)
    provisioner.start(mode, row, {})
    assert row == before
    assert "imageOverride" not in cb.start_build.call_args.kwargs


def test_mutable_image_stops_plan_before_writes(monkeypatch):
    provisioner, s3, cb = configured(monkeypatch)
    monkeypatch.setenv("TERRAFORM_RUNNER_IMAGE", "runner:latest")
    with pytest.raises(ApiError) as error:
        provisioner.start("plan", cluster(), {})
    assert error.value.code == "RUNNER_NOT_PINNED"
    s3.put_object.assert_not_called()
    cb.start_build.assert_not_called()


@pytest.mark.parametrize("drift", ["system", "network", "other", None])
def test_application_scope_cannot_modify_existing_clusters(monkeypatch, drift):
    runner, plan, request, _ = scenario(monkeypatch)
    plan["resource_changes"][0]["change"]["actions"] = ["no-op"]
    request["applicationGroup"] = "apps"
    for name in ('aws_launch_template.node["apps"]', 'aws_eks_node_group.this["apps"]'):
        plan["resource_changes"].append(
            {
                "mode": "managed",
                "address": name,
                "change": {"actions": ["create"]},
            }
        )
    if drift == "system":
        plan["resource_changes"][0]["change"]["actions"] = ["update"]
    elif drift:
        plan["resource_changes"].append(
            {
                "mode": "managed",
                "address": "aws_security_group.managed_nodes" if drift == "network" else "other",
                "change": {"actions": ["create"]},
            }
        )
    _, proof = runner["assess_plan"](plan, request, {"valid": True, "error_count": 0}, "a" * 64)
    assert proof["checks"]["applicationOnly"] == (drift is None)
    assert proof["status"] == ("PASSED" if drift is None else "FAILED")


@pytest.mark.parametrize("legacy", [True, False])
def test_trusted_callback_to_cluster_apply(installer_sessions, monkeypatch, plan_evidence, legacy):
    from contextlib import nullcontext
    from io import BytesIO
    import json
    from navigan.modules.cluster_management import status_handler
    from navigan.modules.cluster_management.service import Service
    from test_cluster import row, repository

    value = row("PLAN_RUNNING")
    result, build, s3 = plan_evidence(value)
    value["workflow"] = {"currentExecution": {"mode": "plan", "buildId": build["id"]}}
    value["plan_sha256"] = None
    if legacy:
        result["certification"] = {"status": "PASSED", "planSha256": result["planSha256"]}
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = value
    cb = MagicMock()
    cb.batch_get_builds.return_value = {"builds": [build]}
    monkeypatch.setattr(certification.boto3, "client", lambda service: cb)
    monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))
    s3.get_object.side_effect = [{"Body": BytesIO(json.dumps(result).encode())}, s3.get_object.return_value]
    monkeypatch.setattr(status_handler, "s3", s3)
    outcome = status_handler.lambda_handler(
        {"detail": {"build-id": build["id"], "build-status": "SUCCEEDED"}}, None
    )
    assert outcome["status"] == "PLAN_READY"
    values = db.execute.call_args_list[1].args[1]
    value.update(status=values[0], version=values[1], plan_sha256=values[2], workflow=json.loads(values[4]))
    provisioner = MagicMock()
    provisioner.start.return_value = ("project:apply", "executions/apply")
    api = Service(repository("PLATFORM_ARCHITECT", value, "architect"), "test", provisioner)
    if legacy:
        assert value["workflow"]["certification"]["status"] == "FAILED"
        with pytest.raises(ApiError) as error:
            api.change("CLU-test", "apply", {"version": value["version"]})
        assert error.value.code == "PLAN_NOT_CERTIFIED"
        provisioner.start.assert_not_called()
    else:
        assert value["workflow"]["certification"]["artifactVerified"] is True
        assert api.change("CLU-test", "apply", {"version": value["version"]})["status"] == "APPLYING"


@pytest.mark.parametrize("prior", ["new", "stateful", "apply_failed", "adopted", "storage", "unknown"])
def test_initial_replan_only_for_unprovisioned_request(prior):
    from navigan.modules.cluster_management.service import Service
    from test_cluster import row, repository

    value = row("PLAN_READY")
    value["workflow"]["approved"] = {"by": "reviewer"}
    repo = repository("PLATFORM_ARCHITECT", value, "reviewer")
    repo.only_initial_planning.return_value = prior != "apply_failed"
    if prior == "stateful":
        value["outputs"] = {"cluster_name": "live"}
    elif prior == "adopted":
        value["configuration"]["nodeGroups"][0]["managementMode"] = "ADOPTED"
    elif prior == "storage":
        value["workflow"]["ebsCsiEnrollment"] = {"status": "FAILED"}
    elif prior == "unknown":
        value["workflow"].pop("approved")
    p = MagicMock()
    p.start.return_value = ("project:plan", "executions/plan")
    api = Service(repo, "test", p)
    if prior == "storage":
        assert api._plan_target(value) is value
        return
    api.change(value["cluster_id"], "plan", {"version": 1})
    sent = p.start.call_args.args[1]
    assert sent["terraform_module_version"] == ("1.1.0" if prior == "new" else "1.0.0")
    assert value["terraform_module_version"] == "1.0.0"
    assert bool(value["workflow"]["currentExecution"].get("initialModuleUpgrade")) == (prior == "new")
    assert "initial_module_upgrade" not in value


@pytest.mark.parametrize("state", ["missing", "present", "forbidden", "no_bucket"])
def test_initial_transition_fails_closed_on_existing_or_unknown_state(state):
    from botocore.exceptions import ClientError

    runner = functions()
    runner["ClientError"] = ClientError
    client = MagicMock()
    if state != "present":
        code = {"missing": "404", "forbidden": "AccessDenied", "no_bucket": "NoSuchBucket"}[state]
        client.head_object.side_effect = ClientError({"Error": {"Code": code}}, "HeadObject")
    payload = {"mode": "plan", "terraformModuleVersion": "1.1.0", "state": {"bucket": "test", "key": "state"}}
    if state == "missing":
        runner["require_unprovisioned_state"](payload, client)
    else:
        with pytest.raises((ClientError, ValueError)):
            runner["require_unprovisioned_state"](payload, client)
    client.head_object.assert_called_once_with(Bucket="test", Key="state")


@pytest.mark.parametrize("action", ["create", "update", "no-op", "delete", "import", "move", "other"])
def test_replacement_plan_is_creation_only(action):
    item = {
        "type": "aws_eks_cluster",
        "address": "aws_eks_cluster.this",
        "mode": "managed",
        "change": {"actions": ["create"]},
    }
    changes = [item]
    if action == "import":
        item["change"]["importing"] = {"id": "imported"}
    elif action == "move":
        item["previous_address"] = "old"
    elif action == "other":
        changes.append({"type": "aws_security_group", "mode": "managed", "change": {"actions": ["update"]}})
    else:
        item["change"]["actions"] = [action]
    assert plan_policy.initial_creation({"resource_changes": changes}) is (action == "create")


@pytest.mark.parametrize("outcome", ["pass", "wrong_version", "missing_confirmation", "bad_artifact"])
def test_repin_requires_verified_initial_plan(installer_sessions, monkeypatch, plan_evidence, outcome):
    import json
    from contextlib import nullcontext
    from io import BytesIO
    from navigan.modules.cluster_management import status_handler
    from test_cluster import row

    value = row("PLAN_RUNNING")
    value["terraform_module_version"] = "1.1.0"
    result, build, s3 = plan_evidence(value)
    value["terraform_module_version"] = "1.0.0"
    value["workflow"] = {
        "currentExecution": {"mode": "plan", "buildId": build["id"], "initialModuleUpgrade": True}
    }
    value["plan_sha256"] = None
    result["initialCreationVerified"] = outcome != "missing_confirmation"
    if outcome == "wrong_version":
        result["certification"]["terraformModuleVersion"] = "1.0.0"
    if outcome == "bad_artifact":
        s3.get_object.return_value["Body"].iter_chunks.return_value = [b"different"]
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = value
    cb = MagicMock()
    cb.batch_get_builds.return_value = {"builds": [build]}
    monkeypatch.setattr(certification.boto3, "client", lambda service: cb)
    monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))
    s3.get_object.side_effect = [{"Body": BytesIO(json.dumps(result).encode())}, s3.get_object.return_value]
    monkeypatch.setattr(status_handler, "s3", s3)
    status_handler.lambda_handler({"detail": {"build-id": build["id"], "build-status": "SUCCEEDED"}}, None)
    sql, vals = db.execute.call_args_list[1].args
    proof = json.loads(vals[4])["certification"]
    assert ("terraform_module_version=%s" in sql) == (outcome == "pass")
    assert (proof["status"] == "PASSED") == (outcome == "pass")
    if outcome == "pass":
        assert vals[-2] == "1.1.0"
        value.update(plan_sha256=vals[2], workflow=json.loads(vals[4]))
        assert not certification.certified(value)
        value["terraform_module_version"] = "1.1.0"
        assert certification.certified(value)


def test_module_selection_never_falls_back_to_newer_networking(tmp_path):
    import hashlib

    runner = functions()
    runner["hashlib"] = hashlib
    (tmp_path / "module-version").write_text("1.1.0")
    request = {"configuration": {}, "terraformModuleVersion": "1.0.0"}
    with pytest.raises(FileNotFoundError):
        runner["module_directory"](request, tmp_path)
    legacy = tmp_path / "modules/aws-eks-1.0.0"
    legacy.mkdir(parents=True)
    (legacy / "main.tf").write_text("unexpected")
    with pytest.raises(ValueError, match="Unverified legacy"):
        runner["module_directory"](request, tmp_path)
    request["terraformModuleVersion"] = "1.1.0"
    assert runner["module_directory"](request, tmp_path) == tmp_path / "modules/aws-eks"


def test_legacy_archive_requires_exact_main_and_keeps_original_format(monkeypatch):
    import importlib.util
    import hashlib
    from pathlib import Path
    import tarfile
    from io import BytesIO

    spec = importlib.util.spec_from_file_location(
        "release", Path(__file__).parents[1] / "scripts/deploy-terraform-runner-prod.py"
    )
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    data = BytesIO()
    files = {"main.tf": b"historical bytes  \n", "variables.tf": b"unchanged"}
    with tarfile.open(fileobj=data, mode="w") as stream:
        for version in ("1.0.0", "1.1.0"):
            for key, raw in files.items():
                info = tarfile.TarInfo(f"app/modules/{version}/{key}")
                info.size = len(raw)
                stream.addfile(info, BytesIO(raw))
    with pytest.raises(ValueError):
        release.read_module_archive(BytesIO(data.getvalue()))
    monkeypatch.setattr(release, "LEGACY_MAIN", hashlib.sha256(files["main.tf"]).hexdigest())
    assert release.read_module_archive(BytesIO(data.getvalue())) == files


def test_legacy_module_cannot_create_even_with_correct_labels(monkeypatch):
    runner, plan, request, _ = scenario(monkeypatch)
    plan["resource_changes"].append(
        {
            "address": "aws_eks_cluster.this",
            "type": "aws_eks_cluster",
            "mode": "managed",
            "change": {"actions": ["create"], "after": {}},
        }
    )
    assert runner["security_scan"](plan, request)["findings"][0]["rule"] == "LEGACY_MODULE_CREATE"
    request["terraformModuleVersion"] = "1.1.0"
    assert runner["security_scan"](plan, request)["status"] == "PASSED"


@pytest.mark.parametrize("mode", ["plan", "apply"])
@pytest.mark.parametrize("outcome", ["absent", "exists", "denied", "wrong_name", "replacement", "existing_update"])
def test_create_requires_unused_approved_name_in_customer_account(mode, outcome):
    from botocore.exceptions import ClientError

    runner = functions()
    runner["ClientError"] = ClientError
    eks = MagicMock()
    request = {"mode": mode, "clusterName": "customer-demo"}
    change = {"actions": ["create"], "after": {"name": "customer-demo"}}
    shown = {"resource_changes": [{
        "address": "aws_eks_cluster.this", "type": "aws_eks_cluster", "mode": "managed", "change": change,
    }]}
    if outcome in {"absent", "denied"}:
        code = "ResourceNotFoundException" if outcome == "absent" else "AccessDeniedException"
        eks.describe_cluster.side_effect = ClientError({"Error": {"Code": code}}, "DescribeCluster")
    elif outcome == "wrong_name":
        change["after"]["name"] = "other"
    elif outcome == "replacement":
        change["actions"] = ["delete", "create"]
    elif outcome == "existing_update":
        change["actions"] = ["update"]
    if outcome in {"absent", "existing_update"}:
        runner["check_cluster_creation"](shown, request, eks)
    else:
        with pytest.raises(ClientError if outcome == "denied" else ValueError):
            runner["check_cluster_creation"](shown, request, eks)
    if outcome in {"absent", "denied", "exists"}:
        eks.describe_cluster.assert_called_once_with(name="customer-demo")
    else:
        eks.describe_cluster.assert_not_called()


@pytest.mark.parametrize("version,protected,removal", [
    ("1.0.0", True, False),
    ("1.0.0", False, False),
    ("1.0.0", True, True),
    ("1.1.0", True, False),
])
def test_existing_pool_certification_uses_proposed_metadata(monkeypatch, version, protected, removal):
    runner, plan, request, after = scenario(monkeypatch)
    request["terraformModuleVersion"] = version
    change = plan["resource_changes"][0]["change"]
    change["actions"] = ["update" if removal else "no-op"]
    if protected:
        change["before"] = deepcopy(after)
    if not protected or removal:
        del after["labels"]["navigan.io/node-purpose"]
        after["taint"] = []
    if not protected:
        change["before"] = deepcopy(after)
    _, proof = runner["assess_plan"](plan, request, {"valid": True, "error_count": 0}, "a" * 64)
    assert proof["checks"]["platformServices"] is True
    expected = protected and not removal
    assert proof["checks"]["systemPurpose"] is expected
    assert proof["checks"]["systemOnly"] is expected
    assert proof["status"] == ("PASSED" if expected else "FAILED")
