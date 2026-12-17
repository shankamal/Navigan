"""Regression candidate: real isolated LOGINs, never production.

Run via scripts/ci/verify-backend-container.sh against its disposable navigan_test
database. No AWS credentials are mounted; EventBridge is mocked.
"""
import json
import os
from pathlib import Path
import secrets
import re
from types import SimpleNamespace
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
import pytest

from navigan.shared import database, outbox
from navigan.modules.access_management.handler import lambda_handler as access_handler
from navigan.modules.cluster_management.handler import lambda_handler as cluster_handler
from navigan.modules.migration_management.workspace_collection import claim
import test_integration as customers
import test_environment_integration as environments
import test_migration_planning_integration as migrations

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires isolated PostgreSQL"),
]


@pytest.fixture
def runtime_logins(monkeypatch):
    admin_dsn = os.environ["DATABASE_URL"]
    # The existing CI container creates this DB. Reject normal production/test
    # connection names before connecting, and verify identity again server-side.
    dsn = conninfo_to_dict(admin_dsn)
    if (dsn.get("dbname") != "navigan_test"
            or not re.fullmatch(r"navigan-test-[a-f0-9]{12}", dsn.get("host", ""))):
        pytest.skip("Run only in the isolated repository backend container")
    suffix = uuid.uuid4().hex
    roles = {"DB_SECRET_ARN": ("identity_api_" + suffix, "navigan_api"),
             "EVENTS_DB_SECRET_ARN": ("identity_events_" + suffix, "navigan_events")}
    dsns = {}
    with psycopg.connect(admin_dsn) as owner:
        assert owner.execute("SELECT current_database()").fetchone()[0] == "navigan_test"
        owner.execute((Path(__file__).resolve().parents[1] / "database/bootstrap/roles.sql").read_text())
        for key, (login, group) in roles.items():
            password = secrets.token_urlsafe(32)
            owner.execute(sql.SQL(
                "CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                "NOREPLICATION NOBYPASSRLS PASSWORD {} IN ROLE {}"
            ).format(sql.Identifier(login), sql.Literal(password), sql.Identifier(group)))
            dsns[key] = make_conninfo(admin_dsn, user=login, password=password)

    def restricted_connect(secret_env="DB_SECRET_ARN"):
        assert secret_env in dsns, "Unreviewed runtime secret binding"
        conn = psycopg.connect(dsns[secret_env], row_factory=dict_row)
        try:
            row = conn.execute("SELECT current_user::text AS login,session_user::text AS session, "
                               "current_database() AS db").fetchone()
            assert row["login"] == row["session"] == roles[secret_env][0]
            assert row["db"] == "navigan_test"
            conn.rollback()  # Preserve original transaction isolation semantics.
            return conn
        except BaseException:
            conn.close()
            raise

    try:
        monkeypatch.setattr(database, "connect", restricted_connect)
        yield restricted_connect
    finally:
        with psycopg.connect(admin_dsn) as owner:
            for login, _ in roles.values():
                owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))


def test_non_admin_login_and_role_boundaries(runtime_logins):
    with runtime_logins() as api, runtime_logins("EVENTS_DB_SECRET_ARN") as events:
        for conn, allowed, denied in [
            (api, "navigan_api", "navigan_events"),
            (events, "navigan_events", "navigan_api"),
        ]:
            row = conn.execute(
                "SELECT pg_has_role(current_user,%s,'MEMBER') AS allowed,"
                "pg_has_role(current_user,%s,'MEMBER') AS denied,"
                "NOT(rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls) AS restricted "
                "FROM pg_roles WHERE rolname=current_user", [allowed, denied]).fetchone()
            assert row == {"allowed": True, "denied": False, "restricted": True}
        assert api.execute("SELECT NOT has_table_privilege(current_user,"
                           "'platform.schema_migrations','INSERT,UPDATE,DELETE') AS denied").fetchone()["denied"]
        assert api.execute("SELECT NOT has_table_privilege(current_user,"
                           "'migration_management.staging_execution_receipts','INSERT,UPDATE,DELETE') AS denied").fetchone()["denied"]
        # Text relation resolution itself requires schema USAGE. Resolve only
        # the catalog OIDs so the check works for an intentionally denied role.
        denied = events.execute(
            "SELECT NOT has_schema_privilege(current_user,n.oid,'USAGE') AS schema_denied,"
            "NOT has_table_privilege(current_user,c.oid,'SELECT,INSERT,UPDATE,DELETE') AS table_denied "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='customer_management' AND c.relname='customers'"
        ).fetchone()
        assert denied == {"schema_denied": True, "table_denied": True}
        # Verify an actual read is denied as well; clear the failed transaction.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            events.execute("SELECT 1 FROM customer_management.customers LIMIT 0")
        events.rollback()


def test_bootstrap_preserves_protected_audit_sequences(runtime_logins):
    protected = (
        "target_validator_audit_id_seq",
        "staging_preflight_audit_id_seq",
        "staging_writer_audit_id_seq",
    )
    # Model the historical broad bootstrap grant exclusively in disposable CI.
    # Re-bootstrap must correct it and retain ordinary API audit sequences.
    with psycopg.connect(os.environ["DATABASE_URL"]) as owner:
        assert owner.execute("SELECT current_database()").fetchone()[0] == "navigan_test"
        for sequence in protected:
            owner.execute(sql.SQL("GRANT USAGE ON SEQUENCE {}.{} TO navigan_api").format(
                sql.Identifier("migration_management"), sql.Identifier(sequence)))
        owner.execute((Path(__file__).resolve().parents[1] / "database/bootstrap/roles.sql").read_text())
    with runtime_logins() as api:
        for sequence in protected:
            qualified = "migration_management." + sequence
            assert not api.execute(
                "SELECT has_sequence_privilege(current_user,to_regclass(%s),"
                "'USAGE,SELECT,UPDATE') AS allowed", [qualified]).fetchone()["allowed"]
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                api.execute("SELECT nextval(%s::regclass)", [qualified])
            api.rollback()
        for sequence in (
            "migration_status_history_history_id_seq",
            "migration_audit_log_audit_id_seq",
            "source_cluster_audit_log_audit_id_seq",
            "migration_target_assessments_id_seq",
        ):
            assert api.execute(
                "SELECT has_sequence_privilege(current_user,to_regclass(%s),'USAGE') AS allowed",
                ["migration_management." + sequence]).fetchone()["allowed"]


def test_customer_lifecycle_and_tenant_authorization(runtime_logins):
    customers.test_complete_onboarding_and_terminal_state()
    customers.test_customer_scope_all_routes_and_listing()


@pytest.mark.parametrize("provider,dist", [("AWS", "EKS"), ("AZURE", "AKS")])
def test_environment_lifecycle(runtime_logins, provider, dist):
    environments.test_full_lifecycle_and_approved_version(provider, dist)


def test_migration_planning_and_idempotency(runtime_logins):
    migrations.test_planning_persistence_audit_concurrency_and_idempotency()


def test_access_and_cluster_read_paths(runtime_logins):
    request = {"requestContext": {"http": {"method": "GET"},
               "authorizer": {"jwt": {"claims": {"sub": "identity-" + uuid.uuid4().hex,
                   "roles": ["PLATFORM_ARCHITECT"], "customer_ids": [],
                   "platform_scope": "true", "customer_create": "false"}}}}}
    for handler, path in [(access_handler,"/api/v1/access/me"),
                          (cluster_handler,"/api/v1/clusters"),
                          (cluster_handler,"/api/v1/clusters/summary")]:
        response = handler({**request,"rawPath":path},SimpleNamespace(aws_request_id="identity-test"))
        assert response["statusCode"] == 200, (path,response["body"])


def test_workspace_collection_claim_privileges_without_persisting(runtime_logins):
    conn = runtime_logins()
    try:
        # Existing production worker code, isolated transaction. Even if a prior
        # disposable test queued a job, roll back any claim or expired lease update.
        claim(conn, "REPOSITORY_DEFINITION")
    finally:
        conn.rollback()
        conn.close()


def test_distinct_event_publisher_login(runtime_logins, monkeypatch):
    # Isolate the existing outbox fixture inside the disposable database only.
    with psycopg.connect(os.environ["DATABASE_URL"]) as owner:
        owner.execute("UPDATE platform.event_outbox SET published_at=now() WHERE published_at IS NULL")
    customers.create_customer()
    customers.create_customer()

    class Events:
        def put_events(self, Entries):
            assert len(Entries) == 2
            assert all("contacts" not in json.loads(entry["Detail"]) for entry in Entries)
            return {"Entries": [{"EventId":"ok"},{"ErrorCode":"InternalFailure"}],"FailedEntryCount":1}

    def client(service, *, config):
        assert service == "events"
        return Events()
    import boto3
    monkeypatch.setattr(boto3,"client",client)
    monkeypatch.setenv("EVENT_BUS_NAME","identity-test")
    assert outbox.lambda_handler({},None) == {"published":1,"failed":1}
    with psycopg.connect(os.environ["DATABASE_URL"]) as owner:
        assert owner.execute("SELECT count(*) FROM platform.event_outbox "
                             "WHERE published_at IS NULL AND last_error='InternalFailure'").fetchone()[0] == 1
