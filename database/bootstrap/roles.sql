-- Run as database administrator AFTER migrations. NOLOGIN group roles contain no passwords.
-- Create LOGIN users separately, store credentials in Secrets Manager, and GRANT the relevant group.
DO $$ BEGIN
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_api') THEN CREATE ROLE navigan_api NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_events') THEN CREATE ROLE navigan_events NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_validator') THEN CREATE ROLE navigan_validator NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_validator_operator') THEN CREATE ROLE navigan_validator_operator NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_scoped_validator') THEN CREATE ROLE navigan_scoped_validator NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_scoped_staging_preflight') THEN CREATE ROLE navigan_scoped_staging_preflight NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_staging_preflight_operator') THEN CREATE ROLE navigan_staging_preflight_operator NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_scoped_staging_writer') THEN CREATE ROLE navigan_scoped_staging_writer NOLOGIN; END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_staging_writer_operator') THEN CREATE ROLE navigan_staging_writer_operator NOLOGIN; END IF;
END $$;
GRANT USAGE ON SCHEMA customer_management, platform TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON customer_management.customers TO navigan_api;
GRANT SELECT ON customer_management.cloud_providers TO navigan_api;
-- FOR SHARE provider locks require UPDATE privilege on a column; application does not change it.
GRANT UPDATE(active) ON customer_management.cloud_providers TO navigan_api;
GRANT SELECT,INSERT,UPDATE,DELETE ON customer_management.customer_contacts,
 customer_management.customer_cloud_providers TO navigan_api;
GRANT SELECT,INSERT ON customer_management.customer_status_history,
 customer_management.customer_reviews,customer_management.customer_audit_log TO navigan_api;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA customer_management TO navigan_api;
GRANT SELECT,INSERT ON platform.idempotency TO navigan_api;
GRANT INSERT ON platform.event_outbox TO navigan_api;
GRANT USAGE ON SCHEMA platform TO navigan_events;
GRANT SELECT ON platform.event_outbox TO navigan_events;
GRANT UPDATE(published_at,attempts,last_error) ON platform.event_outbox TO navigan_events;
-- Environment Management uses the same restricted application login and existing secret.
GRANT USAGE ON SCHEMA environment_management TO navigan_api;
GRANT SELECT ON environment_management.environment_types TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON environment_management.environments TO navigan_api;
DO $$ BEGIN
 IF to_regclass('environment_management.cloud_connections') IS NOT NULL THEN
  GRANT SELECT,INSERT,UPDATE ON environment_management.cloud_connections TO navigan_api;
  GRANT SELECT,INSERT ON environment_management.cloud_connection_history TO navigan_api;
  GRANT SELECT ON environment_management.cloud_offboarding_activity TO navigan_api;
 END IF;
END $$;
GRANT SELECT,INSERT ON environment_management.environment_versions,
 environment_management.environment_status_history, environment_management.environment_reviews,
 environment_management.environment_audit_log TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON environment_management.bootstrap_remediation_requests TO navigan_api;
GRANT SELECT,INSERT ON environment_management.bootstrap_remediation_history TO navigan_api;
-- Migration 046 grants these privileges to existing runtime roles. Reapply
-- them when bootstrapping a fresh database whose NOLOGIN roles are created
-- after migrations. No worker receives ledger access; immutable tables have
-- only SELECT/INSERT and the execution run has only three mutable columns.
DO $$ BEGIN
 IF to_regclass('environment_management.bootstrap_execution_runs') IS NOT NULL THEN
  GRANT SELECT,INSERT ON environment_management.bootstrap_execution_lineages,
   environment_management.bootstrap_execution_runs,
   environment_management.bootstrap_execution_certificates,
   environment_management.bootstrap_execution_approvals,
   environment_management.bootstrap_execution_grants,
   environment_management.bootstrap_execution_attempts,
   environment_management.bootstrap_execution_builds,
   environment_management.bootstrap_execution_results,
   environment_management.bootstrap_execution_events,
   environment_management.bootstrap_execution_inputs,
   environment_management.bootstrap_execution_authorizations TO navigan_api;
  GRANT UPDATE (status,version,updated_at) ON environment_management.bootstrap_execution_runs TO navigan_api;
  IF to_regclass('environment_management.bootstrap_expired_plan_recoveries') IS NOT NULL THEN
   GRANT SELECT,INSERT ON environment_management.bootstrap_expired_plan_recoveries TO navigan_api;
   GRANT UPDATE (plan_generation) ON environment_management.bootstrap_execution_runs TO navigan_api;
  END IF;
  IF to_regclass('environment_management.bootstrap_plan_renewals') IS NOT NULL THEN
   GRANT SELECT,INSERT ON environment_management.bootstrap_plan_renewals TO navigan_api;
  END IF;
  IF to_regclass('environment_management.bootstrap_legacy_retirements') IS NOT NULL THEN
   REVOKE ALL ON environment_management.bootstrap_legacy_retirements FROM navigan_api;
   GRANT SELECT ON environment_management.bootstrap_legacy_retirements TO navigan_api;
  END IF;
 END IF;
END $$;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA environment_management TO navigan_api;
-- Cluster Management keeps request, Terraform execution and audit state in its own schema.
GRANT USAGE ON SCHEMA cluster_management TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.clusters TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.cluster_node_group_requests TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.upgrade_plans, cluster_management.utility_upgrade_plans TO navigan_api;
GRANT SELECT,INSERT ON cluster_management.cluster_versions,
 cluster_management.cluster_status_history,cluster_management.cluster_audit_log TO navigan_api;
GRANT SELECT ON cluster_management.cluster_identity_integrations,
 cluster_management.cluster_access_reconciliations,
 cluster_management.webkubectl_sessions,
 cluster_management.cluster_namespace_inventories,
 cluster_management.cluster_namespaces,
 cluster_management.cluster_connectors,
 cluster_management.cluster_tool_tunnels TO navigan_api;
GRANT INSERT,UPDATE,DELETE ON cluster_management.cluster_namespace_inventories,
 cluster_management.cluster_namespaces,
 cluster_management.cluster_connectors,
 cluster_management.cluster_tool_tunnels TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON
 cluster_management.cluster_platform_component_inventories,
 cluster_management.cluster_platform_components,
 cluster_management.github_app_connections,
 cluster_management.github_app_authorization_states,
 cluster_management.cluster_system_repositories,
 cluster_management.cluster_runtime_inventories,
 cluster_management.cluster_tool_sessions TO navigan_api;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA cluster_management TO navigan_api;
-- Migration Management is assessment-only in the first release.
GRANT USAGE ON SCHEMA migration_management TO navigan_api;
GRANT SELECT,INSERT,UPDATE ON
 migration_management.migrations,
 migration_management.migration_connectors,
 migration_management.source_clusters,
 migration_management.source_cluster_enrollments,
 migration_management.source_cluster_connectors TO navigan_api;
GRANT SELECT,INSERT ON
 migration_management.migration_versions,
 migration_management.migration_source_catalogues,
 migration_management.migration_source_inventories,
 migration_management.migration_assessments,
 migration_management.migration_target_assessments,
 migration_management.migration_status_history,
 migration_management.migration_audit_log,
 migration_management.source_cluster_audit_log TO navigan_api;
-- Only the existing API-managed history/audit/assessment sequences.
-- Operator/worker audit sequences introduced by migrations 037, 039 and 040
-- are written through scoped SECURITY DEFINER functions, not by the API.
GRANT USAGE ON SEQUENCE
 migration_management.migration_status_history_history_id_seq,
 migration_management.migration_audit_log_audit_id_seq,
 migration_management.source_cluster_audit_log_audit_id_seq,
 migration_management.migration_target_assessments_id_seq TO navigan_api;
-- Re-bootstrap must also correct a prior broad grant without changing older
-- schemas where the scoped worker migrations have not installed these objects.
DO $$ BEGIN
 IF to_regclass('migration_management.target_validator_audit_id_seq') IS NOT NULL THEN
  REVOKE ALL ON SEQUENCE migration_management.target_validator_audit_id_seq FROM navigan_api;
 END IF;
 IF to_regclass('migration_management.staging_preflight_audit_id_seq') IS NOT NULL THEN
  REVOKE ALL ON SEQUENCE migration_management.staging_preflight_audit_id_seq FROM navigan_api;
 END IF;
 IF to_regclass('migration_management.staging_writer_audit_id_seq') IS NOT NULL THEN
  REVOKE ALL ON SEQUENCE migration_management.staging_writer_audit_id_seq FROM navigan_api;
 END IF;
END $$;

-- Dynamic access management is the authorization source of truth.
GRANT USAGE ON SCHEMA access_management TO navigan_api;
GRANT SELECT ON access_management.users,access_management.roles,
 access_management.privileges,access_management.role_privileges,
 access_management.user_role_assignments,access_management.user_privilege_assignments,
 access_management.access_scopes,access_management.user_role_scopes,
 access_management.user_privilege_scopes,
 access_management.kubernetes_access_profiles,
 access_management.kubernetes_access_assignments TO navigan_api;
GRANT INSERT,UPDATE ON access_management.users,access_management.roles,
 access_management.role_privileges,access_management.user_role_assignments,
 access_management.user_privilege_assignments,access_management.access_scopes,
 access_management.user_role_scopes,access_management.user_privilege_scopes TO navigan_api;
GRANT INSERT,UPDATE ON access_management.kubernetes_access_assignments TO navigan_api;
GRANT INSERT,SELECT ON access_management.access_audit_log TO navigan_api;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA access_management TO navigan_api;

-- Migration artifact workspace foundation (migration 027).
GRANT SELECT,INSERT ON migration_management.artifact_workspaces,
  migration_management.workspace_artifacts TO navigan_api;

-- Phase 2 collection API and worker. Runtime login is inherited from the API function.
GRANT SELECT,INSERT,UPDATE ON migration_management.workspace_collection_jobs TO navigan_api;
GRANT UPDATE ON migration_management.artifact_workspaces,
 migration_management.workspace_artifacts TO navigan_api;

-- Runtime validation foundation. No target Kubernetes permissions granted.
GRANT SELECT,INSERT,UPDATE ON migration_management.validation_plans,
 migration_management.validation_jobs TO navigan_api;
GRANT SELECT ON migration_management.validation_job_evidence TO navigan_api;
GRANT INSERT ON migration_management.validation_plan_inputs TO navigan_api;
GRANT SELECT (plan_id) ON migration_management.validation_plan_inputs TO navigan_api;
GRANT SELECT ON migration_management.target_validator_registrations TO navigan_api;

GRANT USAGE ON SCHEMA migration_management TO navigan_validator;
GRANT SELECT ON migration_management.validation_worker_context,
 migration_management.validation_plan_inputs, migration_management.validation_plans,
 migration_management.validation_jobs TO navigan_validator;
GRANT SELECT (workspace_id,artifact_id,status,object_key,object_version,sha256,size_bytes)
 ON migration_management.workspace_artifacts TO navigan_validator;
GRANT UPDATE (status,version,updated_at) ON migration_management.validation_plans TO navigan_validator;
GRANT UPDATE (status,lease_token,lease_until,updated_at) ON migration_management.validation_jobs TO navigan_validator;
GRANT INSERT ON migration_management.validation_job_evidence TO navigan_validator;
GRANT SELECT (task_id) ON migration_management.validation_job_evidence TO navigan_validator;

-- Create the group roles above before migration 037. The migration installs
-- these grants when present. Reapply them here for post-migration bootstrap.
DO $$ BEGIN
 IF to_regclass('migration_management.validation_worker_context_internal') IS NOT NULL THEN
  REVOKE SELECT ON migration_management.validation_worker_context_internal FROM navigan_validator;
  GRANT USAGE ON SCHEMA migration_management TO navigan_validator_operator,navigan_scoped_validator;
  GRANT SELECT ON migration_management.target_validator_audit TO navigan_validator_operator;
  GRANT EXECUTE ON FUNCTION migration_management.enroll_target_validator(text,bigint,name,text,text[]),
   migration_management.attest_target_validator(text,bigint,text[],text),
   migration_management.disable_target_validator(text,bigint) TO navigan_validator_operator;
  GRANT EXECUTE ON FUNCTION migration_management.scoped_validator_registration(),
   migration_management.scoped_validator_heartbeat(bigint,text),migration_management.scoped_validator_claim(),
   migration_management.scoped_validator_inputs(text,text,boolean),
   migration_management.scoped_validator_complete(text,text,jsonb),
   migration_management.scoped_validator_fail(text,text) TO navigan_scoped_validator;
  GRANT EXECUTE ON FUNCTION migration_management.lock_registered_validation_dispatch(text,text) TO navigan_api;
 END IF;
END $$;

-- Separate staging preflight identity; no direct table grants to the worker.
DO $$ BEGIN
 IF to_regclass('migration_management.staging_preflight_jobs') IS NOT NULL THEN
IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_api') THEN
        GRANT EXECUTE ON FUNCTION migration_management.staging_completed_inputs(text,text,text),
            migration_management.enqueue_staging_preflight(text,text,text,text),
            migration_management.read_staging_preflight(text,text,text) TO navigan_api;
    END IF;
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_scoped_staging_preflight') THEN
        GRANT USAGE ON SCHEMA migration_management TO navigan_scoped_staging_preflight;
        GRANT EXECUTE ON FUNCTION migration_management.staging_preflight_claim(),
            migration_management.staging_preflight_inputs(text,text),
            migration_management.staging_preflight_complete(text,text,jsonb),
            migration_management.staging_preflight_fail(text,text) TO navigan_scoped_staging_preflight;
    END IF;
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_staging_preflight_operator') THEN
        GRANT USAGE ON SCHEMA migration_management TO navigan_staging_preflight_operator;
        GRANT SELECT ON migration_management.staging_preflight_audit TO navigan_staging_preflight_operator;
        GRANT EXECUTE ON FUNCTION migration_management.enroll_staging_preflight(text,bigint,name,text,text[],text[]),
           migration_management.attest_staging_preflight(text,bigint,text[],text),
           migration_management.disable_staging_preflight(text,bigint) TO navigan_staging_preflight_operator;
    END IF;
 END IF;
END $$;

-- Separate create-only staging writer groups and scoped functions.
DO $$ BEGIN
 IF to_regclass('migration_management.staging_execution_plans') IS NOT NULL THEN

    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_api') THEN
        GRANT EXECUTE ON FUNCTION migration_management.submit_staging_execution(text,text,text,text,text),
          migration_management.change_staging_execution(text,text,bigint,text,text,text),
          migration_management.read_staging_execution(text,text) TO navigan_api;
    END IF;
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_scoped_staging_writer') THEN
        GRANT USAGE ON SCHEMA migration_management TO navigan_scoped_staging_writer;
        GRANT EXECUTE ON FUNCTION migration_management.staging_writer_claim(),migration_management.staging_writer_inputs(text,text),
          migration_management.staging_writer_intent(text,text,text,text),migration_management.staging_writer_receipt(text,text,text,text,text),
          migration_management.staging_writer_complete(text,text,jsonb),migration_management.staging_writer_fail(text,text)
          TO navigan_scoped_staging_writer;
    END IF;
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_staging_writer_operator') THEN
        GRANT USAGE ON SCHEMA migration_management TO navigan_staging_writer_operator;
        GRANT SELECT ON migration_management.staging_writer_audit TO navigan_staging_writer_operator;
        GRANT EXECUTE ON FUNCTION migration_management.attest_staging_writer(text,bigint,text,name,text,text[],text),
          migration_management.disable_staging_writer(text,bigint),
          migration_management.staging_writer_guard_scope(text) TO navigan_staging_writer_operator;
    END IF;
 END IF;
END $$;

-- Historic staging observation uses the existing read-only worker role.
DO $$ BEGIN
 IF to_regclass('migration_management.staging_verification_jobs') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION migration_management.enqueue_staging_verification(text,text,text,bigint,text),
        migration_management.read_staging_verification(text,text) TO navigan_api;
    GRANT EXECUTE ON FUNCTION migration_management.staging_verification_claim(),
        migration_management.staging_verification_inputs(text,text),
        migration_management.staging_verification_complete(text,text,jsonb),
        migration_management.staging_verification_fail(text,text) TO navigan_scoped_staging_preflight;
 END IF;
END $$;
