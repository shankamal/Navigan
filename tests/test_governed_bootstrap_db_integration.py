"""Exercise real PostgreSQL 046 constraints and review queue in disposable CI."""
import os
import json
import uuid
from unittest.mock import Mock

import psycopg
from psycopg.rows import dict_row
import pytest

from navigan.modules.environment_management.bootstrap_contract import Binding, BootstrapContractError
from navigan.modules.environment_management.bootstrap_control import governed_required
from navigan.modules.environment_management.bootstrap_ledger import BootstrapLedger
from navigan.modules.environment_management.bootstrap_ownership import ownership_facts, latest_review, submit_review
from navigan.modules.environment_management.remediation import BootstrapRemediationService


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL"),
]


def parent(provider):
    from test_environment_integration import parent as create_parent
    return create_parent(provider)


def create_scope(db, customer_id, account, *, offboarded=False):
    cid = "CAC-" + uuid.uuid4().hex
    request_id = "BRQ-" + uuid.uuid4().hex
    role = f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"
    db.execute(
        "INSERT INTO environment_management.cloud_connections "
        "(connection_id,customer_id,account_id,discovery_role_arn,external_id_secret_arn,"
        "default_region,status,created_by,verified_at) VALUES (%s,%s,%s,%s,%s,'ap-south-1',%s,'maker',now())",
        [cid, customer_id, account, role, "test-secret-" + cid, "OFFBOARDED" if offboarded else "VERIFIED"],
    )
    db.execute(
        "INSERT INTO environment_management.bootstrap_remediation_requests "
        "(request_id,customer_id,account_id,region,discovery_role_arn,missing_resources,requested_actions,"
        "status,confirmed_by,confirmed_at,requested_by,decided_by,decided_at,version,correlation_id) "
        "VALUES (%s,%s,%s,'ap-south-1',%s,'[]','[]','APPROVED','maker',now(),'maker','architect',now(),2,'test')",
        [request_id, customer_id, account, role],
    )
    return {"requestId": request_id, "customerId": customer_id, "accountId": account,
            "region": "ap-south-1", "version": 2, "status": "APPROVED", "requestedBy": "maker"}, {"connection_id": cid}


def test_lineage_reservation_and_immutable_run_under_api_role():
    customer = parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        req, conn = create_scope(db, customer, account)
        b = Binding(req["requestId"], 2, customer, account, "ap-south-1", conn["connection_id"],
                    "BBL-" + uuid.uuid4().hex, "a"*64, "b"*64, "c"*64, "1.16.2")
        db.execute("SET LOCAL ROLE navigan_api")
        ledger = BootstrapLedger(db, b, "maker")
        ledger.create(ownership_evidence_sha256="d"*64)
        assert governed_required(db, request_id=b.request_id)
        assert ledger.confirm_authorization("PLAN", 1, "e"*64) == {"status": "READY_TO_PLAN", "version": 2}
        with pytest.raises(BootstrapContractError):
            ledger.confirm_authorization("PLAN", 1, "e"*64)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE environment_management.bootstrap_execution_runs SET binding_sha256=%s WHERE request_id=%s",
                       ["f"*64, b.request_id])
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute("UPDATE environment_management.bootstrap_execution_runs SET status='COMPLETED',version=3 WHERE request_id=%s",
                       [b.request_id])
        with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
            db.execute(
                "INSERT INTO environment_management.bootstrap_execution_lineages "
                "(lineage_id,account_id,customer_id,connection_id,created_by,ownership_evidence_sha256) VALUES (%s,%s,%s,%s,'maker',%s)",
                ["BBL-" + uuid.uuid4().hex, account, customer, conn["connection_id"], "d"*64],
            )
        db.rollback()


def test_review_is_scoped_auditable_and_never_releases_lineage(monkeypatch):
    old, new = parent("AWS")["customerId"], parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    monkeypatch.delenv("NAVIGAN_BOOTSTRAP_RELEASE", raising=False)
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        create_scope(db, old, account, offboarded=True)
        req, conn = create_scope(db, new, account)
        db.execute("SET LOCAL ROLE navigan_api")
        principal = Mock(user_id="maker", platform_scope=True)
        service = BootstrapRemediationService(Mock(db=db, principal=principal), "test")
        assert ownership_facts(db, req, conn)["stateRetirementVerified"] is False
        submit_review(db, service, req, conn, {"action": "requestOwnershipReview", "version": 2,
                                             "evidenceReference": "SEC-123"}, "maker")
        review = latest_review(db, req, conn)
        assert review["status"] == "AWAITING_REVIEW"
        assert governed_required(db, request_id=req["requestId"])
        principal.user_id = "architect"
        page = service.list({"page": 0, "pageSize": 10, "status": "REQUESTED", "search": req["requestId"]})
        assert "OWNERSHIP_REVIEW_PENDING" in str(page)
        submit_review(db, service, req, conn, {"action": "recordOwnershipReview", "version": 2,
                                              "reviewId": review["reviewId"], "outcome": "STATE_RETIREMENT_EVIDENCE_REQUIRED"}, "architect")
        assert latest_review(db, req, conn)["status"] == "REVIEW_RECORDED"
        assert governed_required(db, request_id=req["requestId"])
        db.rollback()


def test_legacy_retirement_registry_is_admin_write_only_and_review_bound():
    from navigan.modules.environment_management.bootstrap_contract import digest
    from navigan.modules.environment_management.bootstrap_ownership import registered_retirement, approved_retirement
    old, new = parent("AWS")["customerId"], parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        _, prev = create_scope(db, old, account, offboarded=True)
        req, conn = create_scope(db, new, account)
        db.execute("UPDATE environment_management.cloud_connections SET offboarding=%s::jsonb WHERE connection_id=%s",
                   ['{"discoveryAssumption":"DENIED","completedAt":"2026-12-31","completedBy":"operator","revocationEvidence":"test"}',
                    prev["connection_id"]])
        conn["reconnect_after"] = prev["connection_id"]
        db.execute("UPDATE environment_management.cloud_connections SET reconnect_after=%s WHERE connection_id=%s",
                   [prev["connection_id"], conn["connection_id"]])
        query = ("INSERT INTO environment_management.bootstrap_legacy_retirements "
                 "(request_id,account_id,customer_id,region,connection_id,previous_connection_id,request_version,"
                 "receipt_sha256,state_sha256,kms_key_arn,custodian_actor) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
        values = [req["requestId"], account, new, req["region"], conn["connection_id"], prev["connection_id"],
                  req["version"], uuid.uuid4().hex*2, "b"*64, f"arn:aws:kms:{req['region']}:{account}:key/test",
                  "custodian"]
        db.execute("SET LOCAL ROLE navigan_api")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute(query, values)
        db.execute("RESET ROLE")
        db.execute(query, values)
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute("UPDATE environment_management.bootstrap_legacy_retirements SET custodian_actor='other' WHERE request_id=%s",
                       [req["requestId"]])
        db.execute("SET LOCAL ROLE navigan_api")
        principal = Mock(user_id="maker", platform_scope=True)
        service = BootstrapRemediationService(Mock(db=db, principal=principal), "test")
        facts = ownership_facts(db, req, conn)
        registry = registered_retirement(db, req, conn, facts)
        assert registry["receiptSha256"] == values[7]
        assert approved_retirement(req, conn, facts, registry, latest_review(db, req, conn)) is None
        submit_review(db, service, req, conn, {"action": "requestOwnershipReview", "version": 2,
                                              "evidenceReference": "SEC-456"}, "maker")
        review = latest_review(db, req, conn)
        body = {"action":"confirmOwnershipRetirement", "version":2,"reviewId":review["reviewId"],
                "evidenceSha256":digest(registry)}
        with pytest.raises(BootstrapContractError):
            submit_review(db, service, req, conn, body, "custodian")
        principal.user_id = "architect"
        submit_review(db, service, req, conn, body, "architect")
        proof = approved_retirement(req, conn, facts, registry, latest_review(db, req, conn))
        assert proof["reviewer"] == "architect"
        assert governed_required(db, request_id=req["requestId"])
        db.rollback()


@pytest.mark.parametrize("renewal", [False, True], ids=["ordinary-apply", "shared-expired-generation-two"])
def test_expired_unaccepted_plan_recovery_preserves_attempt_and_enforces_generation(renewal, monkeypatch):
    """Real database constraints: transition only from a proven expired PLAN;
    fresh attempts use the same run/lineage, old rows remain immutable, and the
    ordinary fresh plan -> approval -> apply sequence uses the new generation.
    """
    from datetime import timedelta
    from hashlib import sha256
    from dataclasses import replace
    from navigan.modules.environment_management.bootstrap_contract import PlanCertificate, digest
    from navigan.modules.environment_management.bootstrap_dispatch import Dispatch
    from navigan.modules.environment_management.bootstrap_control import record
    customer = parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        now = db.execute("SELECT now() AS n").fetchone()["n"]
        req, conn = create_scope(db, customer, account)
        spec_digest = "c"*64
        if renewal:
            now -= timedelta(hours=3)
            release, kms, proof_of_ownership, spec_digest = shared_inputs(db, req, conn)
            release["PLAN"]["buildspecSha256"] = sha256(b"test").hexdigest()
        b = Binding(req["requestId"], 2, customer, account, "ap-south-1", conn["connection_id"],
                    "BBL-"+uuid.uuid4().hex, "a"*64, "b"*64, spec_digest, "1.16.2")
        d = Dispatch(b, "PLAN", "BBA-"+uuid.uuid4().hex,
            "arn:aws:codebuild:ap-south-1:900000000000:project/test-plan",
            "arn:aws:iam::900000000000:role/test-plan",
            "900000000000.dkr.ecr.ap-south-1.amazonaws.com/navigan/bootstrap@sha256:" + b.image_sha256,
            "input-v1", "d"*64, sha256(b"test").hexdigest())
        proof = {"buildArn": d.project_arn.replace(":project/",":build/")+":"+str(uuid.uuid4()),
                 "dispatchSha256":d.identity, "complete":True,"status":"SUCCEEDED"}
        old_expiry = now-timedelta(hours=1)
        ledger = BootstrapLedger(db,b,"maker")
        db.execute("SET LOCAL ROLE navigan_api")
        ledger.create(ownership_evidence_sha256="d"*64)
        def authorization(generation, phase, expiry):
            db.execute("INSERT INTO environment_management.bootstrap_execution_authorizations "
                       "(request_id,phase,plan_generation,grant_secret,issued_at,expires_at,template_sha256) "
                       "VALUES (%s,%s,%s,'{}',%s,%s,%s)",
                       [b.request_id,phase,generation,expiry-timedelta(minutes=55),expiry,"e"*64])
        authorization(1,"PLAN",old_expiry)
        ledger.confirm_authorization("PLAN",1,"e"*64)
        ledger.dispatch_intent(d,2)
        ledger.bind_provider(d,proof,3)
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute("UPDATE environment_management.bootstrap_execution_runs SET "
                       "status='AWAITING_PLAN_AUTHORIZATION',version=5,plan_generation=2,updated_at=now() "
                       "WHERE request_id=%s",[b.request_id])
        old_cert = PlanCertificate(b.identity,"a"*64,"b"*64,"old-plan",8,old_expiry.isoformat(),digest({}))
        with pytest.raises(BootstrapContractError):
            ledger.recover_expired_plan(d,proof,replace(old_cert,expires_at=(now+timedelta(minutes=1)).isoformat()),
                                       "old-result","f"*64,4,old_expiry,"a"*64,now=now)
        assert ledger.recover_expired_plan(d,proof,old_cert,"old-result","f"*64,4,old_expiry,"a"*64,now=now) == {
            "status":"AWAITING_PLAN_AUTHORIZATION","version":5}
        run = db.execute("SELECT * FROM environment_management.bootstrap_execution_runs WHERE request_id=%s",
                         [b.request_id]).fetchone()
        assert run["plan_generation"] == 2 and run["binding_sha256"] == b.identity and run["lineage_id"] == b.lineage_id
        assert record(db,"bootstrap_execution_attempts",b.request_id,phase="PLAN") is None
        assert record(db,"bootstrap_execution_authorizations",b.request_id,phase="PLAN") is None
        assert record(db,"bootstrap_execution_results",b.request_id,attempt_id=d.attempt_id)["result_sha256"] == "f"*64
        assert record(db,"bootstrap_execution_certificates",b.request_id) is None
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute("DELETE FROM environment_management.bootstrap_expired_plan_recoveries WHERE request_id=%s",[b.request_id])
        with pytest.raises(psycopg.Error), db.transaction():
            authorization(1,"APPLY",now+timedelta(minutes=55))
        # Fresh explicit authorization then new exact attempt; retired dispatch cannot bind new evidence.
        authorization(2,"PLAN",now+timedelta(minutes=50))
        ledger.confirm_authorization("PLAN",5,"e"*64)
        new_d=replace(d,attempt_id="BBA-"+uuid.uuid4().hex,input_version="input-v2")
        ledger.dispatch_intent(new_d,6)
        with pytest.raises(BootstrapContractError):
            ledger.bind_provider(d,proof,7)
        new_proof=proof|{"buildArn":d.project_arn.replace(":project/",":build/")+":"+str(uuid.uuid4()),
                         "dispatchSha256":new_d.identity}
        ledger.bind_provider(new_d,new_proof,7)
        current = PlanCertificate(b.identity,"a"*64,"b"*64,"new-plan",8,(now+timedelta(minutes=45)).isoformat(),digest({}))
        from dataclasses import asdict
        evidence = {"certificate":asdict(current),"certificateSha256":current.identity,"managedPolicyRecords":{},
                    "grant":{"bindingSha256":b.identity,"roleArn":b.role_arn("PLAN"),
                             "roleId":"AROA"+"A"*16,"policySha256":"c"*64,
                             "expiresAt":(now+timedelta(minutes=50)).isoformat()}}
        assert ledger.accept_plan(new_d,new_proof,evidence,"new-result","e"*64,8,now=now)["status"] == "PLAN_READY"
        with pytest.raises(BootstrapContractError):
            ledger.decide_plan(approved=True,certificate_sha256=current.identity,expected_version=9,
                               reason="reviewed",requester="maker",now=now)
        assert BootstrapLedger(db,b,"architect").decide_plan(approved=True,certificate_sha256=current.identity,
            expected_version=9,reason="reviewed",requester="maker",now=now)["status"] == "AWAITING_APPLY_AUTHORIZATION"
        if renewal:
            db.execute("INSERT INTO environment_management.bootstrap_execution_inputs "
                       "(request_id,kms_key_arn,provisioning_secret,release,ownership_proof) "
                       "VALUES (%s,%s,'{}',%s::jsonb,%s::jsonb)", [b.request_id,kms,json.dumps(release),
                                                               json.dumps(proof_of_ownership)])
            db.commit()
            check_shared_renewal(monkeypatch, req, b, current.identity, release, kms)
            return
        authorization(2,"APPLY",now+timedelta(minutes=45))
        ledger.confirm_authorization("APPLY",10,"e"*64)
        apply_d=replace(new_d,phase="APPLY",attempt_id="BBA-"+uuid.uuid4().hex,
                        project_arn=new_d.project_arn.replace("-plan","-apply"),
                        worker_role_arn=new_d.worker_role_arn.replace("-plan","-apply"))
        assert ledger.dispatch_intent(apply_d,11)["status"] == "APPLY_STARTING"
        assert record(db,"bootstrap_execution_attempts",b.request_id,phase="APPLY")["plan_generation"] == 2
        assert db.execute("SELECT count(*) AS n FROM environment_management.bootstrap_execution_attempts "
                          "WHERE request_id=%s AND phase='PLAN'",[b.request_id]).fetchone()["n"] == 2
        db.rollback()


def shared_inputs(db, req, conn):
    """Reconnected shared account, with an independent retirement approval."""
    from navigan.modules.environment_management.bootstrap_contract import digest
    from navigan.modules.environment_management.bootstrap_ownership import (
        approved_retirement,
        registered_retirement,
    )
    from navigan.modules.environment_management.bootstrap_spec import spec
    from navigan.modules.environment_management.bootstrap_control import PROVIDER_VERSION

    customer, account = req["customerId"], req["accountId"]
    _, previous = create_scope(db, parent("AWS")["customerId"], account, offboarded=True)
    db.execute(
        "UPDATE environment_management.cloud_connections SET offboarding=%s::jsonb WHERE connection_id=%s",
        [
            json.dumps(
                dict(
                    discoveryAssumption="DENIED",
                    completedAt="2026-12-31",
                    completedBy="op",
                    revocationEvidence="test",
                )
            ),
            previous["connection_id"],
        ],
    )
    conn["reconnect_after"] = previous["connection_id"]
    db.execute(
        "UPDATE environment_management.cloud_connections SET reconnect_after=%s WHERE connection_id=%s",
        [previous["connection_id"], conn["connection_id"]],
    )
    kms = f"arn:aws:kms:ap-south-1:{account}:key/{uuid.uuid4()}"
    db.execute(
        "INSERT INTO environment_management.bootstrap_legacy_retirements "
        "(request_id,account_id,customer_id,region,connection_id,previous_connection_id,request_version,"
        "receipt_sha256,state_sha256,kms_key_arn,custodian_actor) VALUES (%s,%s,%s,%s,%s,%s,2,%s,%s,%s,'custodian')",
        [
            req["requestId"],
            account,
            customer,
            req["region"],
            conn["connection_id"],
            previous["connection_id"],
            uuid.uuid4().hex * 2,
            "d" * 64,
            kms,
        ],
    )
    principal = Mock(user_id="maker", platform_scope=True)
    service = BootstrapRemediationService(Mock(db=db, principal=principal), "test")
    facts = ownership_facts(db, req, conn)
    registry = registered_retirement(db, req, conn, facts)
    submit_review(
        db,
        service,
        req,
        conn,
        {"action": "requestOwnershipReview", "version": 2, "evidenceReference": "SEC-456"},
        "maker",
    )
    principal.user_id = "architect"
    submit_review(
        db,
        service,
        req,
        conn,
        {
            "action": "confirmOwnershipRetirement",
            "version": 2,
            "reviewId": latest_review(db, req, conn)["reviewId"],
            "evidenceSha256": digest(registry),
        },
        "architect",
    )
    proof = approved_retirement(req, conn, facts, registry, latest_review(db, req, conn))
    assert proof
    suffix = customer.removeprefix("CUS-")[:24]
    names = {
        "EKS_CLUSTER_ROLE": "NaviganEksClusterRole-" + suffix,
        "EKS_NODE_ROLE": "NaviganEksNodeRole-" + suffix,
        "PROVISIONING_ROLE": "NaviganProvisioningRole",
        "EXTERNAL_ID_SECRET": f"navigan/provisioning/{customer}/{account}/external-id",
    }
    req["desiredResources"] = names
    actions = [
        "CREATE_EKS_CLUSTER_ROLE",
        "CREATE_EKS_NODE_ROLE",
        "CREATE_PROVISIONING_ROLE",
        "REGISTER_EXTERNAL_ID_SECRET",
    ]
    db.execute(
        "UPDATE environment_management.bootstrap_remediation_requests SET missing_resources=%s::jsonb,"
        "requested_actions=%s::jsonb,desired_resources=%s::jsonb WHERE request_id=%s",
        [json.dumps(list(names)), json.dumps(actions), json.dumps(names), req["requestId"]],
    )
    owner = "900000000000"
    principals = {
        k: f"arn:aws:iam::{owner}:role/{k}" for k in ["execution", "validation", "automatic", "manual"]
    }
    release = {
        "owner": owner,
        "bucket": "private",
        "kms": f"arn:aws:kms:ap-south-1:{owner}:key/test",
        "principals": principals,
        "moduleSha256": "a" * 64,
    }
    for phase in ("PLAN", "APPLY"):
        release[phase] = {
            "projectArn": f"arn:aws:codebuild:ap-south-1:{owner}:project/test-{phase.lower()}",
            "workerRoleArn": f"arn:aws:iam::{owner}:role/test-{phase.lower()}",
            "imageUri": f"{owner}.dkr.ecr.ap-south-1.amazonaws.com/navigan/bootstrap@sha256:" + "b" * 64,
            "buildspecSha256": "a" * 64,
        }
    return release, kms, proof, digest(spec(req, principals, "c" * 64, kms, PROVIDER_VERSION))


def check_shared_renewal(monkeypatch, req, old, certificate, release, kms):
    from dataclasses import asdict
    from datetime import timedelta
    from test_environment_integration import call
    from navigan.modules.environment_management import bootstrap_control as control
    from navigan.modules.environment_management.bootstrap_contract import digest, PlanCertificate
    from navigan.modules.environment_management.bootstrap_spec import spec, resource_facts

    release["moduleSha256"] = "d" * 64
    for phase in ("PLAN", "APPLY"):
        release[phase]["imageUri"] = release[phase]["imageUri"].replace("b" * 64, "e" * 64)
    artifacts = Mock(s3=None)
    artifacts.verify_empty_state_for_recovery.return_value = "e" * 64
    artifacts.read_secret.return_value = "c" * 64
    artifacts.renew_plan_secret.return_value = {"version": "third"}
    artifacts.write.return_value = ("input-v3", "e" * 64)
    monkeypatch.setattr(control, "frozen_release", lambda: release)
    monkeypatch.setattr(control, "PlatformArtifacts", lambda *args: artifacts)
    inventory = {
        "account": {"accountId": old.account_id},
        "roleArn": f"arn:aws:iam::{old.account_id}:role/NaviganDiscoveryRole",
        "regions": [{"region": old.region, "kmsKeys": [{"keyArn": kms, "eligibility": "READY"}]}],
        "iamRoles": [],
        "provisioningRoles": [],
        "provisioningSecrets": [],
        "onboardingReadiness": {"checks": []},
        "fetchedAt": control.NOW().isoformat(),
    }
    discover = Mock(return_value=inventory)
    monkeypatch.setattr(control.GovernedBootstrap, "inventory", discover)
    start = Mock(
        side_effect=lambda build, d: {
            "buildArn": d.project_arn.replace(":project/", ":build/") + ":" + str(uuid.uuid4()),
            "dispatchSha256": d.identity,
        }
    )
    monkeypatch.setattr(control, "start", start)
    base = "/bootstrap-remediations"
    path = base + "/" + old.request_id + "/execution"

    def post(action, version=10, actor="maker", role="CLOUD_ENGINEER", **body):
        return call("POST", path, {"action": action, "version": version, **body}, role=role, actor=actor)[:2]

    def queue():
        status, result, _ = call(
            "GET",
            base,
            role="PLATFORM_ARCHITECT",
            actor="pa",
            query={"status": "REQUESTED", "search": old.request_id},
        )
        assert status == 200, result
        return "FRESH_PLAN_REQUESTED" in str(result)

    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        db.execute("SET LOCAL ROLE navigan_api")
        run = control.run_row(db, req)
        prior = control.record(db, "bootstrap_execution_certificates", old.request_id)
        assert not control.renewable(db, run, prior, prior["expires_at"] - timedelta(seconds=1))
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(
                "UPDATE environment_management.bootstrap_execution_runs SET "
                "status='AWAITING_PLAN_AUTHORIZATION',version=11,plan_generation=3,updated_at=now() "
                "WHERE request_id=%s",
                [old.request_id],
            )
        # Even expired APPLY access disqualifies the request. Roll back this
        # artificial conflicting authorization before the positive scenario.
        db.execute(
            "INSERT INTO environment_management.bootstrap_execution_authorizations "
            "(request_id,phase,plan_generation,grant_secret,issued_at,expires_at,template_sha256) "
            "VALUES (%s,'APPLY',2,'{}',now()-interval '2 hours',now()-interval '90 minutes',%s)",
            [old.request_id, "e" * 64],
        )
        assert not control.renewable(db, run, prior, control.NOW())
        db.rollback()

    initial = call("GET", path)[1]
    assert initial["planGeneration"] == 2 and initial["version"] == 10
    assert initial["freshPlanReview"] == {"status": "AVAILABLE", "reviewId": "0", "canRequest": True}
    assert not queue()
    discover.assert_not_called()
    assert post("authorization")[0] == 409
    fields = dict(certificateSha256=certificate, reviewId="0")
    assert post("requestFreshPlan", actor="other", **fields)[0] == 409
    assert post("requestFreshPlan", version=9, **fields)[0] == 409
    assert post("requestFreshPlan", **(fields | {"certificateSha256": "9" * 64}))[0] == 409
    assert post("requestFreshPlan", release={}, **fields)[0] == 409
    release["bucket"] = "different"
    assert post("requestFreshPlan", **fields)[0] == 409
    release["bucket"] = "private"
    discover.assert_not_called()
    inventory["iamRoles"] = [{"roleName": "naviganprovisioningrole"}]
    assert post("requestFreshPlan", **fields)[0] == 409
    inventory["iamRoles"] = []
    artifacts.verify_empty_state_for_recovery.side_effect = BootstrapContractError("BOOTSTRAP_STATE_LOCKED")
    assert post("requestFreshPlan", **fields)[0] == 409
    artifacts.verify_empty_state_for_recovery.side_effect = None
    status, pending = post("requestFreshPlan", **fields)
    assert status == 200, pending
    assert pending["freshPlanReview"]["status"] == "FRESH_PLAN_REQUESTED" and queue()
    assert post("requestFreshPlan", **fields)[0] == 409
    review = dict(
        fields, reviewId=pending["freshPlanReview"]["reviewId"], approved=True, reason="Checked scope"
    )
    assert post("reviewFreshPlan", **review)[0] == 403
    assert post("reviewFreshPlan", role="PLATFORM_ARCHITECT", **review)[0] == 409

    def decide(**override):
        return post("reviewFreshPlan", role="PLATFORM_ARCHITECT", actor="pa", **(review | override))

    status, declined = decide(approved=False)
    assert status == 200 and not queue()
    assert decide()[0] == 409
    fields["reviewId"] = declined["freshPlanReview"]["reviewId"]
    retry = post("requestFreshPlan", **fields)[1]
    assert decide()[0] == 409
    review["reviewId"] = retry["freshPlanReview"]["reviewId"]
    inventory["regions"][0]["kmsKeys"][0]["eligibility"] = "BLOCKED"
    assert decide()[0] == 409
    inventory["regions"][0]["kmsKeys"][0]["eligibility"] = "READY"
    status, renewed = decide()
    assert status == 200, renewed
    assert renewed["version"] == 11 and renewed["planGeneration"] == 3 and "certificate" not in renewed
    assert renewed["status"] == "AWAITING_PLAN_AUTHORIZATION" and not queue()
    assert decide()[0] == 409
    start.assert_not_called()
    artifacts.renew_plan_secret.assert_not_called()
    assert post("start", 11)[0] == 409
    status, consent = post("authorization", 11)
    assert status == 200, consent
    assert consent["phase"] == "PLAN" and consent["stackUpdateRequired"]
    artifacts.renew_plan_secret.assert_called_once()
    assert post("confirm", 11, templateSha256="e" * 64, confirmed=True)[0] == 409
    assert post("confirm", 11, templateSha256=consent["templateSha256"], confirmed=True)[0] == 200
    inventory["provisioningSecrets"] = [{"name": req["desiredResources"]["EXTERNAL_ID_SECRET"]}]
    assert post("start", 12)[0] == 409
    inventory["provisioningSecrets"] = []
    start.assert_not_called()
    result = post("start", 12)
    assert result[0] == 200 and result[1]["status"] == "PLAN_RUNNING", result
    assert post("start", 12)[0] == 409
    start.assert_called_once()
    dispatch = start.call_args.args[1]
    b = dispatch.binding
    assert dispatch.phase == "PLAN" and b.lineage_id == old.lineage_id and b.identity != old.identity
    assert (
        b.module_sha256 == "d" * 64
        and b.image_sha256 == "e" * 64
        and b.expected_spec_sha256 == old.expected_spec_sha256
    )
    payload = artifacts.write.call_args.args[1]
    assert payload["retirementProof"] and payload["grantSecret"] == {"version": "third"}
    facts = resource_facts(spec(req, release["principals"], "c" * 64, kms, control.PROVIDER_VERSION))
    cert = PlanCertificate(
        b.identity,
        "1" * 64,
        "2" * 64,
        "plan-v3",
        8,
        (control.NOW() + timedelta(minutes=40)).isoformat(),
        digest({}),
    )

    def observe(build, d, arn):
        proof = {"buildArn": arn, "dispatchSha256": d.identity, "complete": True, "status": "SUCCEEDED"}
        evidence = {
            "certificate": asdict(cert),
            "certificateSha256": cert.identity,
            "resources": facts,
            "managedPolicyRecords": {},
            "grant": {
                "bindingSha256": b.identity,
                "roleArn": b.role_arn("PLAN"),
                "roleId": "AROA" + "A" * 16,
                "policySha256": "3" * 64,
                "expiresAt": payload["grantExpiresAt"],
            },
        }
        artifacts.read.return_value = (
            dict(
                proof,
                attemptId=d.attempt_id,
                phase="PLAN",
                bindingSha256=b.identity,
                schemaVersion=1,
                outcome="PLAN_READY",
                evidence=evidence,
            ),
            "v3",
            "4" * 64,
        )
        return proof

    monkeypatch.setattr(control, "observe", observe)
    result = post("refresh", 14)
    assert result[0] == 200 and result[1]["status"] == "PLAN_READY", result
    assert post("authorization", 15)[0] == 409
    assert post("start", 15)[0] == 409
    decision = dict(approved=True, reason="Checked new certificate", role="PLATFORM_ARCHITECT", actor="pa")
    assert post("decide", 15, certificateSha256=certificate, **decision)[0] == 409
    result = post("decide", 15, certificateSha256=cert.identity, **decision)
    assert result[0] == 200 and result[1]["status"] == "AWAITING_APPLY_AUTHORIZATION", result
    assert post("start", 16)[0] == 409
    start.assert_called_once()
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        assert governed_required(db, account_id=b.account_id, customer_id=b.customer_id)
        assert (
            control.record(db, "bootstrap_execution_approvals", b.request_id)["certificate_sha256"]
            == cert.identity
        )
        assert not control.record(db, "bootstrap_execution_authorizations", b.request_id, phase="APPLY")
        for table in ["certificates", "approvals", "grants"]:
            rows = db.execute(
                "SELECT approval_cycle FROM environment_management.bootstrap_execution_"
                + table
                + " WHERE request_id=%s ORDER BY approval_cycle",
                [b.request_id],
            ).fetchall()
            assert [r["approval_cycle"] for r in rows] == [0, 3]
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(
                "DELETE FROM environment_management.bootstrap_plan_renewals WHERE request_id=%s",
                [b.request_id],
            )
