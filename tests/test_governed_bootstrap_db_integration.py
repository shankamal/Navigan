"""Exercise real PostgreSQL 046 constraints and review queue in disposable CI."""
import os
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


def test_expired_unaccepted_plan_recovery_preserves_attempt_and_enforces_generation():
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
        b = Binding(req["requestId"], 2, customer, account, "ap-south-1", conn["connection_id"],
                    "BBL-"+uuid.uuid4().hex, "a"*64, "b"*64, "c"*64, "1.16.2")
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
