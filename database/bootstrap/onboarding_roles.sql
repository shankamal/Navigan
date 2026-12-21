DO $$ BEGIN
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_readiness_installer') THEN
    CREATE ROLE navigan_readiness_installer NOLOGIN;
 END IF;
 IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_readiness_installer'
     AND (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)) THEN
    RAISE EXCEPTION 'INVALID_INSTALLER_GROUP';
 END IF;
END $$;
GRANT USAGE ON SCHEMA migration_management TO navigan_readiness_installer;
GRANT EXECUTE ON FUNCTION migration_management.onboarding_scan(),
    migration_management.onboarding_plan(text,boolean),migration_management.onboarding_register(text,text,text,text)
    TO navigan_readiness_installer;
