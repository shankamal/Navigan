"""Renew only previously approved registrations, using independent PostgreSQL sessions."""

import os
from pathlib import Path
import uuid

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from test_migration_planning_integration import create_validator_targets
from test_migration_scoped_validator_integration import as_session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Disposable PostgreSQL required"),
]
BOOTSTRAP = Path(__file__).resolve().parents[1] / "database/bootstrap"


def test_automated_renewal_separation_and_replay():
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        try:
            db.execute((BOOTSTRAP / "roles.sql").read_text())
            db.execute((BOOTSTRAP / "readiness_roles.sql").read_text())
            customer, _, targets = create_validator_targets(db)
            target = targets[0]
            inspector, worker, preflight = ["test_" + uuid.uuid4().hex for _ in range(3)]
            for user, group in [
                (inspector, "navigan_readiness_inspector"),
                (worker, "navigan_scoped_validator"),
                (preflight, "navigan_scoped_staging_preflight"),
            ]:
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN IN ROLE {}").format(
                        sql.Identifier(user), sql.Identifier(group)
                    )
                )
                assert not db.execute(
                    """SELECT has_function_privilege(%s,
                  'migration_management.attest_target_validator(text,bigint,text[],text)','EXECUTE') AS can""",
                    [user],
                ).fetchone()["can"]
            db.execute(
                "INSERT INTO migration_management.readiness_domains VALUES (%s,%s,'111111111111','ap-south-1')",
                [inspector, customer],
            )
            prefix = "arn:aws:iam::111111111111:role/"
            db.execute(
                "SELECT migration_management.enroll_target_validator(%s,0,%s::name,%s,%s)",
                [target, worker, prefix + worker, ["orders"]],
            )
            db.execute(
                "SELECT migration_management.enroll_staging_preflight(%s,0,%s::name,%s,%s,%s)",
                [
                    target,
                    preflight,
                    prefix + preflight,
                    ["orders"],
                    ["111111111111.dkr.ecr.ap-south-1.amazonaws.com/orders/api"],
                ],
            )
            cycle = "SELECT * FROM migration_management.start_readiness_cycle()"
            as_session(db, inspector)
            assert not db.execute(cycle).fetchall()
            db.execute("RESET SESSION AUTHORIZATION")
            db.execute(
                "SELECT migration_management.attest_target_validator(%s,1,%s,'manual')",
                [target, ["PRIVATE_ROUTING", "DRY_RUN_GUARD", "NAMESPACE_RBAC"]],
            )
            db.execute(
                "SELECT migration_management.attest_staging_preflight(%s,1,%s,'manual')",
                [target, ["PRIVATE_ROUTING", "GET_ONLY_NAMESPACE_RBAC", "EXACT_REGISTRY_SCOPE"]],
            )
            # Simulate one expired and one approaching expiry.
            db.execute(
                """UPDATE migration_management.target_validator_registrations
                SET status='ENABLED',approved_at=now()-interval '25 hours',readiness_expires_at=now()-interval '1 hour',
                heartbeat_expires_at=now()-interval '1 hour' WHERE target_cluster_id=%s""",
                [target],
            )
            db.execute(
                """UPDATE migration_management.target_staging_preflight_registrations
                SET readiness_expires_at=now()+interval '3 hours' WHERE target_cluster_id=%s""",
                [target],
            )
            as_session(db, inspector)
            assert sorted(r["state"] for r in db.execute(cycle)) == ["REQUESTED", "REQUESTED"]
            assert all(r["state"] == "DEFERRED" for r in db.execute(cycle))
            db.execute("RESET SESSION AUTHORIZATION")
            request = "SELECT migration_management.worker_readiness_request(%s,%s) AS r"
            prove = "SELECT migration_management.record_worker_probe(%s,true) AS ok"
            finish = "SELECT migration_management.finish_readiness_check(%s,true) AS ok"
            as_session(db, worker)
            assert db.execute(request, [target, "preflight"]).fetchone()["r"] is None
            admission = db.execute(request, [target, "admission"]).fetchone()["r"]["challenge"]
            db.execute("RESET SESSION AUTHORIZATION")
            as_session(db, inspector)
            assert not db.execute(finish, [admission]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            as_session(db, preflight)
            assert not db.execute(prove, [admission]).fetchone()["ok"]
            stage = db.execute(request, [target, "preflight"]).fetchone()["r"]["challenge"]
            assert db.execute(prove, [stage]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            as_session(db, worker)
            assert db.execute(prove, [admission]).fetchone()["ok"]
            assert not db.execute(prove, [admission]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            db.execute("SELECT migration_management.disable_staging_preflight(%s,1)", [target])
            as_session(db, inspector)
            assert not db.execute(finish, [stage]).fetchone()["ok"]
            assert db.execute(finish, [admission]).fetchone()["ok"]
            assert not db.execute(finish, [admission]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            row = db.execute(
                """SELECT status,heartbeat_expires_at,binding_digest FROM
                migration_management.target_validator_registrations WHERE target_cluster_id=%s""",
                [target],
            ).fetchone()
            assert row["status"] == "PENDING" and row["heartbeat_expires_at"] is None
            as_session(db, worker)
            assert db.execute(
                "SELECT migration_management.scoped_validator_heartbeat(1,%s) AS ok", [row["binding_digest"]]
            ).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            as_session(db, inspector)
            observed = db.execute(
                "SELECT v AS item FROM migration_management.pending_readiness_checks() v"
            ).fetchall()
            assert [r["item"]["state"] for r in observed] == ["VERIFIED"]
        finally:
            db.rollback()
