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
