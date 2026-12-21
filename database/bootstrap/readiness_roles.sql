-- After 042 and ordinary scoped role provisioning. No login, secret or scope is created here.
DO $$ BEGIN
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_readiness_inspector') THEN
    CREATE ROLE navigan_readiness_inspector NOLOGIN;
 END IF;
 IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_readiness_inspector'
            AND (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)) THEN
    RAISE EXCEPTION 'INVALID_INSPECTOR_GROUP';
 END IF;
END $$;
GRANT USAGE ON SCHEMA migration_management TO navigan_readiness_inspector;
GRANT EXECUTE ON FUNCTION migration_management.start_readiness_cycle(),
    migration_management.pending_readiness_checks(),migration_management.finish_readiness_check(uuid,boolean)
    TO navigan_readiness_inspector;
GRANT EXECUTE ON FUNCTION migration_management.worker_readiness_request(text,text),
    migration_management.record_worker_probe(uuid,boolean)
    TO navigan_scoped_validator,navigan_scoped_staging_preflight;
