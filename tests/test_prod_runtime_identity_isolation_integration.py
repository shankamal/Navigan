"""Dedicated PROD runtime identity contract on a disposable two-database cluster."""
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
import pytest

from navigan.shared import database
import test_runtime_identity_separation_integration as runtime

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "database/bootstrap/prod_runtime_roles.sql"
GROUPS = ("navigan_prod_api", "navigan_prod_events")
LOGINS = ("navigan_prod_api_login", "navigan_prod_events_login")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="Requires disposable PostgreSQL")]

# Compare effective schema/table/column/function/sequence permissions, including
# inherited/PUBLIC access. Sequence privilege checks use pg_sequence OIDs only.
# Use a literal prefix comparison rather than a percent-pattern inside a
# parameterized psycopg query (where percent denotes parameter syntax).
SCHEMA_FILTER = "n.nspname NOT IN ('pg_catalog','information_schema') AND left(n.nspname,3) <> 'pg_'"
def privileges(conn, role):
    queries = (
        ("schema", "SELECT n.nspname, '', p FROM pg_namespace n "
         "CROSS JOIN unnest(ARRAY['USAGE','CREATE']) p WHERE " + SCHEMA_FILTER +
         " AND has_schema_privilege(%s,n.oid,p)"),
        ("relation", "SELECT n.nspname,c.relname,p FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
         "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p "
         "WHERE " + SCHEMA_FILTER + " AND c.relkind IN ('r','p','v','m','f') "
         "AND has_schema_privilege(%s,n.oid,'USAGE') AND has_table_privilege(%s,c.oid,p)"),
        ("column", "SELECT n.nspname,c.relname||'.'||a.attname,p FROM pg_class c "
         "JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid "
         "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p WHERE " + SCHEMA_FILTER +
         " AND c.relkind IN ('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped "
         "AND has_schema_privilege(%s,n.oid,'USAGE') AND has_column_privilege(%s,c.oid,a.attnum,p)"),
        ("sequence", "SELECT n.nspname,c.relname,p FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid "
         "JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN unnest(ARRAY['USAGE','SELECT','UPDATE']) p "
         "WHERE " + SCHEMA_FILTER + " AND has_schema_privilege(%s,n.oid,'USAGE') "
         "AND has_sequence_privilege(%s,s.seqrelid,p)"),
        ("routine", "SELECT n.nspname,p.oid::regprocedure::text,'EXECUTE' FROM pg_proc p "
         "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE " + SCHEMA_FILTER +
         " AND has_schema_privilege(%s,n.oid,'USAGE') AND has_function_privilege(%s,p.oid,'EXECUTE')"),
    )
    return {(kind, *row) for kind, query in queries
            for row in conn.execute(query, [role] * query.count("%s")).fetchall()}


def apply_bootstrap(dsn, path):
    with psycopg.connect(dsn) as conn:
        conn.execute(path.read_text())


@pytest.fixture(scope="module")
def isolated_cluster():
    dsn = os.environ["DATABASE_URL"]
    info = conninfo_to_dict(dsn)
    if info.get("dbname") != "navigan_test" or not re.fullmatch(
            r"navigan-test-[a-f0-9]{12}", info.get("host", "")):
        pytest.skip("Run only via scripts/ci/verify-backend-container.sh")
    admin_dsns = {name: make_conninfo(dsn, dbname=name) for name in ("navigan", "navigan_dev")}
    created = []
    login_dsns = {}
    migrate = runpy.run_path(str(ROOT / "scripts/migrate.py"))["migrate"]
    migrations = ROOT / "database/migrations"
    legacy_bootstrap = ROOT / "database/bootstrap/roles.sql"
    with psycopg.connect(dsn, autocommit=True) as owner:
        assert owner.execute("SELECT current_database(), current_user").fetchone() == ("navigan_test", "postgres")
        assert not owner.execute("SELECT datname FROM pg_database WHERE datname IN ('navigan','navigan_dev')").fetchall()
        assert not owner.execute("SELECT rolname FROM pg_roles WHERE rolname=ANY(%s)", [list(GROUPS + LOGINS)]).fetchall()
        try:
            for name in admin_dsns:
                owner.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
                created.append(name)
            # DEV is fully bootstrapped exactly as before. PROD is intentionally
            # at 040 to exercise identity split before applying 041.
            with psycopg.connect(admin_dsns["navigan_dev"]) as dev:
                migrate(dev, migrations)
            apply_bootstrap(admin_dsns["navigan_dev"], legacy_bootstrap)
            with tempfile.TemporaryDirectory() as directory:
                for path in sorted(migrations.glob("*.sql")):
                    if path.name[:3] <= "040":
                        shutil.copyfile(path, Path(directory) / path.name)
                with psycopg.connect(admin_dsns["navigan"]) as prod:
                    migrate(prod, directory)
            apply_bootstrap(admin_dsns["navigan"], legacy_bootstrap)
            with psycopg.connect(admin_dsns["navigan_dev"]) as dev:
                before_dev = {role: privileges(dev, role) for role in ("navigan_api","navigan_events")}
                with pytest.raises(psycopg.errors.RaiseException, match="WRONG_DATABASE"):
                    dev.execute(BOOTSTRAP.read_text())
                dev.rollback()
            apply_bootstrap(admin_dsns["navigan"], BOOTSTRAP)
            # Actual stage-040 privilege parity, not simply a source comparison.
            with psycopg.connect(admin_dsns["navigan"]) as prod:
                for new, legacy in zip(GROUPS, ("navigan_api","navigan_events")):
                    assert privileges(prod, new) == privileges(prod, legacy)
                assert prod.execute("SELECT to_regclass('migration_management.staging_verification_jobs')").fetchone()[0] is None
            # Original checksummed 041 installed without modifying its SQL.
            with psycopg.connect(admin_dsns["navigan"]) as prod:
                migrate(prod, migrations)
            apply_bootstrap(admin_dsns["navigan"], legacy_bootstrap)
            apply_bootstrap(admin_dsns["navigan"], BOOTSTRAP)
            apply_bootstrap(admin_dsns["navigan"], BOOTSTRAP)  # idempotent
            for login, group in zip(LOGINS,GROUPS):
                password = secrets.token_urlsafe(32)
                owner.execute(sql.SQL("CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                                      "NOREPLICATION NOBYPASSRLS PASSWORD {} IN ROLE {}").format(
                                          sql.Identifier(login), sql.Literal(password), sql.Identifier(group)))
                login_dsns[login] = make_conninfo(admin_dsns["navigan"], user=login, password=password)
            yield admin_dsns, login_dsns, before_dev
        finally:
            # Exact disposable resources only, after closing fixture connections.
            for name in reversed(created):
                owner.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
            for role in LOGINS + GROUPS:
                owner.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def test_prod_privilege_parity_and_dev_denial(isolated_cluster):
    admin, logins, before_dev = isolated_cluster
    with psycopg.connect(admin["navigan"]) as prod, psycopg.connect(admin["navigan_dev"]) as dev:
        for login, group, legacy in zip(LOGINS,GROUPS,("navigan_api","navigan_events")):
            assert privileges(prod, login) == privileges(prod, legacy)
            assert privileges(dev, legacy) == before_dev[legacy]
            # Schema public may be usable, but no writable schema or accessible
            # app relations, sequences or routines may be present in DEV.
            assert all(item == ("schema","public","","USAGE") for item in privileges(dev,login))
            with psycopg.connect(logins[login]) as restricted:
                assert restricted.execute("SELECT current_user,session_user").fetchone() == (login,login)
                assert restricted.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname<>current_user AND pg_has_role(current_user,oid,'MEMBER')"
                ).fetchall() == [(group,)]
                assert restricted.execute(
                    "SELECT NOT(rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls) "
                    "FROM pg_roles WHERE rolname=current_user").fetchone()[0]
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    restricted.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(legacy)))
                restricted.rollback()
            # PUBLIC CONNECT is intentionally retained. Actual reads are denied.
            with psycopg.connect(make_conninfo(logins[login], dbname="navigan_dev")) as denied:
                for statement in ("SELECT 1 FROM customer_management.customers LIMIT 0",
                                  "SELECT 1 FROM platform.event_outbox LIMIT 0",
                                  "SELECT migration_management.read_staging_verification('x','y')"):
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        denied.execute(statement)
                    denied.rollback()
        for seq in ("target_validator_audit_id_seq","staging_preflight_audit_id_seq","staging_writer_audit_id_seq"):
            assert not prod.execute("SELECT has_sequence_privilege(%s,to_regclass(%s),'USAGE,SELECT,UPDATE')",
                                    [LOGINS[0],"migration_management."+seq]).fetchone()[0]
        assert prod.execute("SELECT has_function_privilege(%s,'migration_management.enqueue_staging_verification(text,text,text,bigint,text)','EXECUTE')",
                            [LOGINS[0]]).fetchone()[0]
        assert not prod.execute("SELECT has_function_privilege(%s,'migration_management.enqueue_staging_verification(text,text,text,bigint,text)','EXECUTE')",
                                [LOGINS[1]]).fetchone()[0]
        for login in LOGINS:
            for signature in (
                "scoped_validator_claim()","staging_preflight_claim()",
                "staging_writer_claim()","staging_verification_claim()",
                "enroll_target_validator(text,bigint,name,text,text[])",
                "enroll_staging_preflight(text,bigint,name,text,text[],text[])",
                "attest_staging_writer(text,bigint,text,name,text,text[],text)",
            ):
                assert prod.execute("SELECT to_regprocedure(%s) IS NOT NULL AND NOT has_function_privilege(%s,to_regprocedure(%s),'EXECUTE')",
                                    ["migration_management."+signature,login,"migration_management."+signature]).fetchone()[0]
            assert not prod.execute("SELECT has_database_privilege(%s,current_database(),'CREATE')",
                                    [login]).fetchone()[0]


def test_worker_group_guards_and_existing_acl(isolated_cluster):
    admin, _, _ = isolated_cluster
    with psycopg.connect(admin["navigan"]) as prod, psycopg.connect(admin["navigan_dev"]) as dev:
        for name in ("scoped_validator_identity","staging_preflight_registrations_internal","staging_writer_identity"):
            for role in GROUPS:
                assert role in prod.execute("SELECT pg_get_viewdef(to_regclass(%s))",
                                            ["migration_management."+name]).fetchone()[0]
                assert role not in dev.execute("SELECT pg_get_viewdef(to_regclass(%s))",
                                               ["migration_management."+name]).fetchone()[0]
        for name in ("enroll_target_validator","enroll_staging_preflight","attest_staging_writer"):
            sql_text = "SELECT p.prosrc,p.proacl::text,p.prosecdef,p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='migration_management' AND p.proname=%s"
            new, acl, secdef, config = prod.execute(sql_text,[name]).fetchone()
            old, old_acl, old_secdef, old_config = dev.execute(sql_text,[name]).fetchone()
            assert all(role in new and role not in old for role in GROUPS)
            assert (acl,secdef,config) == (old_acl,old_secdef,old_config)


def test_existing_application_regression_with_prod_logins(isolated_cluster,monkeypatch):
    admin, logins, _ = isolated_cluster
    monkeypatch.setenv("DATABASE_URL",admin["navigan"])
    def connect(secret_env="DB_SECRET_ARN"):
        login = {"DB_SECRET_ARN":LOGINS[0],"EVENTS_DB_SECRET_ARN":LOGINS[1]}[secret_env]
        return psycopg.connect(logins[login], row_factory=dict_row)
    monkeypatch.setattr(database,"connect",connect)
    runtime.test_customer_lifecycle_and_tenant_authorization(connect)
    for provider, dist in (("AWS","EKS"),("AZURE","AKS")):
        runtime.test_environment_lifecycle(connect,provider,dist)
    runtime.test_migration_planning_and_idempotency(connect)
    runtime.test_access_and_cluster_read_paths(connect)
    runtime.test_workspace_collection_claim_privileges_without_persisting(connect)
    runtime.test_distinct_event_publisher_login(connect,monkeypatch)


def test_bootstrap_refuses_unreviewed_view_and_function_drift(isolated_cluster):
    admin, _, _ = isolated_cluster
    with psycopg.connect(admin["navigan"]) as prod:
        # Changes exist only inside an intentionally rolled-back transaction.
        name = "migration_management.scoped_validator_identity"
        definition = prod.execute("SELECT pg_get_viewdef(to_regclass(%s))",[name]).fetchone()[0]
        prod.execute("CREATE OR REPLACE VIEW " + name + " AS " + definition.rstrip().rstrip(";") + " LIMIT 0")
        with pytest.raises(psycopg.errors.RaiseException, match="VIEW_DRIFT"):
            prod.execute(BOOTSTRAP.read_text())
        prod.rollback()
        signature = "migration_management.enroll_target_validator(text,bigint,name,text,text[])"
        definition = prod.execute("SELECT pg_get_functiondef(to_regprocedure(%s))",[signature]).fetchone()[0]
        assert "$function$" in definition
        prod.execute(definition.replace("$function$","$function$\n-- unreviewed drift\n",1))
        with pytest.raises(psycopg.errors.RaiseException, match="FUNCTION_DRIFT"):
            prod.execute(BOOTSTRAP.read_text())
        prod.rollback()
