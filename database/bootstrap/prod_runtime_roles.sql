-- Dedicated PROD runtime group bootstrap. Apply separately, only after review.
-- Execute transactionally as the migration owner in navigan, after migration 040.
-- Run again after migration 041 to add its two API functions. Migrations are immutable.
-- No LOGIN/password creation, existing shared-role changes, PUBLIC ACL changes,
-- or application bindings. Do not run in DEV.
DO $$ BEGIN
 IF current_database() <> 'navigan' THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_WRONG_DATABASE';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_database WHERE datname=current_database()
                AND pg_has_role(current_user,datdba,'USAGE')) THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_OWNER_REQUIRED';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM platform.schema_migrations WHERE name='037_scoped_target_validation_workers.sql'
                AND checksum='313e15dfb7a6a33f8198c20b9625bde1ddeb99282b44dea7f4283793ef50270f') THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_MIGRATION_REQUIRED: 037_scoped_target_validation_workers.sql';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM platform.schema_migrations WHERE name='039_scoped_staging_preflight.sql'
                AND checksum='4024073b25c379c286ab839086dea9785fe4181881d2e2af5ba3f990af1d38f2') THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_MIGRATION_REQUIRED: 039_scoped_staging_preflight.sql';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM platform.schema_migrations WHERE name='040_scoped_staging_execution.sql'
                AND checksum='148f589c64c8aeaa5898596bc42351cd8207deb06339be86d494076f8c14e262') THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_MIGRATION_REQUIRED: 040_scoped_staging_execution.sql';
 END IF;
 IF EXISTS (SELECT 1 FROM platform.schema_migrations WHERE name='041_staging_runtime_verification.sql'
            AND checksum<>'6574d0463163f116cdb1953189644783b300dd3fbd85f28cf390f2119951c726') THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_MIGRATION_DRIFT: 041_staging_runtime_verification.sql';
 END IF;
 IF (to_regclass('migration_management.staging_verification_jobs') IS NOT NULL)
    <> EXISTS (SELECT 1 FROM platform.schema_migrations WHERE name='041_staging_runtime_verification.sql') THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_041_INCONSISTENT';
 END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_prod_api') THEN
  CREATE ROLE navigan_prod_api NOLOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
 END IF;
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_prod_events') THEN
  CREATE ROLE navigan_prod_events NOLOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
 END IF;
 IF EXISTS (SELECT FROM pg_roles WHERE rolname IN ('navigan_prod_api','navigan_prod_events')
            AND (rolcanlogin OR NOT rolinherit OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
    OR EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
               WHERE r.rolname IN ('navigan_prod_api','navigan_prod_events')) THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_UNSAFE_GROUP';
 END IF;
END $$;

-- Exact application grants from database/bootstrap/roles.sql, no membership in
-- navigan_api/navigan_events. Explicit migration sequences preserve audit boundaries.
GRANT USAGE ON SCHEMA customer_management, platform TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON customer_management.customers TO navigan_prod_api;
GRANT SELECT ON customer_management.cloud_providers TO navigan_prod_api;
GRANT UPDATE(active) ON customer_management.cloud_providers TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE,DELETE ON customer_management.customer_contacts, customer_management.customer_cloud_providers TO navigan_prod_api;
GRANT SELECT,INSERT ON customer_management.customer_status_history, customer_management.customer_reviews,customer_management.customer_audit_log TO navigan_prod_api;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA customer_management TO navigan_prod_api;
GRANT SELECT,INSERT ON platform.idempotency TO navigan_prod_api;
GRANT INSERT ON platform.event_outbox TO navigan_prod_api;
GRANT USAGE ON SCHEMA platform TO navigan_prod_events;
GRANT SELECT ON platform.event_outbox TO navigan_prod_events;
GRANT UPDATE(published_at,attempts,last_error) ON platform.event_outbox TO navigan_prod_events;
GRANT USAGE ON SCHEMA environment_management TO navigan_prod_api;
GRANT SELECT ON environment_management.environment_types TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON environment_management.environments TO navigan_prod_api;
DO $$ BEGIN
 IF to_regclass('environment_management.cloud_connections') IS NOT NULL THEN
  GRANT SELECT,INSERT,UPDATE ON environment_management.cloud_connections TO navigan_prod_api;
  GRANT SELECT,INSERT ON environment_management.cloud_connection_history TO navigan_prod_api;
  GRANT SELECT ON environment_management.cloud_offboarding_activity TO navigan_prod_api;
 END IF;
END $$;
GRANT SELECT,INSERT ON environment_management.environment_versions, environment_management.environment_status_history, environment_management.environment_reviews, environment_management.environment_audit_log TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON environment_management.bootstrap_remediation_requests TO navigan_prod_api;
GRANT SELECT,INSERT ON environment_management.bootstrap_remediation_history TO navigan_prod_api;
DO $$ BEGIN
 IF to_regclass('environment_management.bootstrap_plan_renewals') IS NOT NULL THEN
  GRANT SELECT,INSERT ON environment_management.bootstrap_plan_renewals TO navigan_prod_api;
 END IF;
END $$;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA environment_management TO navigan_prod_api;
GRANT USAGE ON SCHEMA cluster_management TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.clusters TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.cluster_node_group_requests TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.upgrade_plans, cluster_management.utility_upgrade_plans TO navigan_prod_api;
GRANT SELECT,INSERT ON cluster_management.cluster_versions, cluster_management.cluster_status_history,cluster_management.cluster_audit_log TO navigan_prod_api;
GRANT SELECT ON cluster_management.cluster_identity_integrations, cluster_management.cluster_access_reconciliations, cluster_management.webkubectl_sessions, cluster_management.cluster_namespace_inventories, cluster_management.cluster_namespaces, cluster_management.cluster_connectors, cluster_management.cluster_tool_tunnels TO navigan_prod_api;
GRANT INSERT,UPDATE,DELETE ON cluster_management.cluster_namespace_inventories, cluster_management.cluster_namespaces, cluster_management.cluster_connectors, cluster_management.cluster_tool_tunnels TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON cluster_management.cluster_platform_component_inventories, cluster_management.cluster_platform_components, cluster_management.github_app_connections, cluster_management.github_app_authorization_states, cluster_management.cluster_system_repositories, cluster_management.cluster_runtime_inventories, cluster_management.cluster_tool_sessions TO navigan_prod_api;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA cluster_management TO navigan_prod_api;
GRANT USAGE ON SCHEMA migration_management TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON migration_management.migrations, migration_management.migration_connectors, migration_management.source_clusters, migration_management.source_cluster_enrollments, migration_management.source_cluster_connectors TO navigan_prod_api;
GRANT SELECT,INSERT ON migration_management.migration_versions, migration_management.migration_source_catalogues, migration_management.migration_source_inventories, migration_management.migration_assessments, migration_management.migration_target_assessments, migration_management.migration_status_history, migration_management.migration_audit_log, migration_management.source_cluster_audit_log TO navigan_prod_api;
GRANT USAGE ON SEQUENCE migration_management.migration_status_history_history_id_seq, migration_management.migration_audit_log_audit_id_seq, migration_management.source_cluster_audit_log_audit_id_seq, migration_management.migration_target_assessments_id_seq TO navigan_prod_api;
GRANT USAGE ON SCHEMA access_management TO navigan_prod_api;
GRANT SELECT ON access_management.users,access_management.roles, access_management.privileges,access_management.role_privileges, access_management.user_role_assignments,access_management.user_privilege_assignments, access_management.access_scopes,access_management.user_role_scopes, access_management.user_privilege_scopes, access_management.kubernetes_access_profiles, access_management.kubernetes_access_assignments TO navigan_prod_api;
GRANT INSERT,UPDATE ON access_management.users,access_management.roles, access_management.role_privileges,access_management.user_role_assignments, access_management.user_privilege_assignments,access_management.access_scopes, access_management.user_role_scopes,access_management.user_privilege_scopes TO navigan_prod_api;
GRANT INSERT,UPDATE ON access_management.kubernetes_access_assignments TO navigan_prod_api;
GRANT INSERT,SELECT ON access_management.access_audit_log TO navigan_prod_api;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA access_management TO navigan_prod_api;
GRANT SELECT,INSERT ON migration_management.artifact_workspaces, migration_management.workspace_artifacts TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON migration_management.workspace_collection_jobs TO navigan_prod_api;
GRANT UPDATE ON migration_management.artifact_workspaces, migration_management.workspace_artifacts TO navigan_prod_api;
GRANT SELECT,INSERT,UPDATE ON migration_management.validation_plans, migration_management.validation_jobs TO navigan_prod_api;
GRANT SELECT ON migration_management.validation_job_evidence TO navigan_prod_api;
GRANT INSERT ON migration_management.validation_plan_inputs TO navigan_prod_api;
GRANT SELECT (plan_id) ON migration_management.validation_plan_inputs TO navigan_prod_api;
GRANT SELECT ON migration_management.target_validator_registrations TO navigan_prod_api;
GRANT EXECUTE ON FUNCTION migration_management.lock_registered_validation_dispatch(text,text) TO navigan_prod_api;
GRANT EXECUTE ON FUNCTION migration_management.staging_completed_inputs(text,text,text), migration_management.enqueue_staging_preflight(text,text,text,text), migration_management.read_staging_preflight(text,text,text) TO navigan_prod_api;
GRANT EXECUTE ON FUNCTION migration_management.submit_staging_execution(text,text,text,text,text), migration_management.change_staging_execution(text,text,bigint,text,text,text), migration_management.read_staging_execution(text,text) TO navigan_prod_api;

DO $$ BEGIN
 IF to_regclass('migration_management.staging_verification_jobs') IS NOT NULL THEN
  GRANT EXECUTE ON FUNCTION migration_management.enqueue_staging_verification(text,text,text,bigint,text), migration_management.read_staging_verification(text,text) TO navigan_prod_api;
 END IF;
END $$;

-- Preserve existing worker predicates and add the dedicated PROD groups.
DO $guard$ BEGIN
 IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
     WHERE n.nspname='migration_management' AND p.proname='enroll_target_validator'
       AND encode(sha256(convert_to(p.prosrc,'UTF8')),'hex') IN
           ('94a948c9ad3083034df19e15bba1d13f2c42813e3a82c5d155afe7676305a87c', '35571d95902c6c73a82acd9191bf5f0d21d3281e49ce8eee5a0d1b204503f849')) <> 1 THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_FUNCTION_DRIFT: enroll_target_validator';
 END IF;
END $guard$;
CREATE OR REPLACE FUNCTION migration_management.enroll_target_validator(
    p_target text, p_expected_revision bigint, p_worker name, p_role text, p_namespaces text[]
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target record;
    next_revision bigint;
    target_arn text;
    allowed text[];
    identity_digest text;
    binding text;
BEGIN
    -- Lock a canonical cluster row so initial enrollment and revision changes serialize.
    SELECT c.*, e.snapshot#>>'{configuration,account,accountId}' AS account_id,
              e.snapshot#>>'{configuration,location,region}' AS aws_region
    INTO target
    FROM cluster_management.clusters c
    JOIN environment_management.environment_versions e
      ON (e.environment_id,e.version) = (c.environment_id,c.environment_approved_version)
    WHERE c.cluster_id=p_target AND c.platform='EKS' AND c.status='ACTIVE'
      AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'
    FOR UPDATE OF c;
    IF NOT FOUND OR target.account_id IS NULL OR target.aws_region IS NULL
       OR target.account_id !~ '^[0-9]{12}$' OR target.aws_region !~ '^[a-z0-9-]+$'
       OR target.cluster_name !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'
       OR p_role IS NULL OR length(p_role)>544 OR p_role !~ '^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+$'
       OR split_part(p_role, ':', 5) <> target.account_id THEN
        RAISE EXCEPTION 'VALIDATOR_TARGET_OR_ROLE_INVALID' USING ERRCODE='22023';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname=p_worker AND rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
          AND COALESCE(pg_has_role(oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_validator'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_prod_events'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    ) THEN
        RAISE EXCEPTION 'VALIDATOR_WORKER_LOGIN_INVALID' USING ERRCODE='22023';
    END IF;
    IF p_namespaces IS NULL OR cardinality(p_namespaces) NOT BETWEEN 1 AND 100
       OR EXISTS (SELECT 1 FROM unnest(p_namespaces) ns
                  WHERE ns IS NULL OR ns !~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$'
                    OR ns IN ('kube-system','kube-public','kube-node-lease'))
       OR cardinality(p_namespaces) <> (SELECT count(DISTINCT ns) FROM unnest(p_namespaces) ns) THEN
        RAISE EXCEPTION 'VALIDATOR_NAMESPACE_SCOPE_INVALID' USING ERRCODE='22023';
    END IF;
    SELECT COALESCE(r.revision,0)+1 INTO next_revision
    FROM (SELECT p_target AS id) k
    LEFT JOIN migration_management.target_validator_registrations r ON r.target_cluster_id=k.id;
    IF p_expected_revision IS DISTINCT FROM next_revision-1 THEN
        RAISE EXCEPTION 'VALIDATOR_REGISTRATION_CHANGED' USING ERRCODE='40001';
    END IF;
    SELECT array_agg(ns ORDER BY ns COLLATE "C") INTO allowed FROM unnest(p_namespaces) ns;
    target_arn := 'arn:aws:eks:'||target.aws_region||':'||target.account_id||':cluster/'||target.cluster_name;
    identity_digest := encode(sha256(convert_to(p_role,'UTF8')),'hex');
    binding := encode(sha256(convert_to(jsonb_build_array(
        p_target,target.customer_id,target.environment_id,target.environment_approved_version,
        'EKS',next_revision,p_worker,p_role,target_arn,allowed
    )::text,'UTF8')),'hex');
    INSERT INTO migration_management.target_validator_registrations (
        target_cluster_id,customer_id,environment_id,environment_approved_version,adapter,revision,
        executor_identity_digest,allowed_namespaces,status,worker_login,cluster_arn,worker_role_arn,binding_digest
    ) VALUES (p_target,target.customer_id,target.environment_id,target.environment_approved_version,'EKS',
              next_revision,identity_digest,allowed,'PENDING',p_worker,target_arn,p_role,binding)
    ON CONFLICT (target_cluster_id) DO UPDATE SET
        customer_id=excluded.customer_id,environment_id=excluded.environment_id,
        environment_approved_version=excluded.environment_approved_version,adapter=excluded.adapter,
        revision=excluded.revision,executor_identity_digest=excluded.executor_identity_digest,
        allowed_namespaces=excluded.allowed_namespaces,status='PENDING',worker_login=excluded.worker_login,
        cluster_arn=excluded.cluster_arn,worker_role_arn=excluded.worker_role_arn,
        binding_digest=excluded.binding_digest,approved_at=NULL,readiness_expires_at=NULL,heartbeat_expires_at=NULL;
    INSERT INTO migration_management.target_validator_audit(target_cluster_id,revision,actor,action)
        VALUES(p_target,next_revision,session_user,'ENROLLED');
    PERFORM migration_management.retire_registered_validation_jobs(p_target);
    RETURN next_revision;
END $$;

CREATE TEMP VIEW navigan_prod_guard_old AS
SELECT r.*
FROM migration_management.target_validator_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
    AND c.platform=r.adapter
WHERE r.worker_login=session_user AND c.status='ACTIVE' AND r.adapter='EKS'
    AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'
    AND r.status IN ('PENDING','ENABLED') AND r.approved_at<=clock_timestamp()
    AND r.readiness_expires_at>clock_timestamp()
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_validator_operator'),'MEMBER'),false);
CREATE TEMP VIEW navigan_prod_guard_new AS
SELECT r.*
FROM migration_management.target_validator_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
    AND c.platform=r.adapter
WHERE r.worker_login=session_user AND c.status='ACTIVE' AND r.adapter='EKS'
    AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'
    AND r.status IN ('PENDING','ENABLED') AND r.approved_at<=clock_timestamp()
    AND r.readiness_expires_at>clock_timestamp()
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_prod_events'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_validator_operator'),'MEMBER'),false);
DO $guard$ BEGIN
 IF pg_get_viewdef('migration_management.scoped_validator_identity'::regclass) NOT IN
    (pg_get_viewdef('pg_temp.navigan_prod_guard_old'::regclass),
     pg_get_viewdef('pg_temp.navigan_prod_guard_new'::regclass)) THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_VIEW_DRIFT: scoped_validator_identity';
 END IF;
END $guard$;
DROP VIEW pg_temp.navigan_prod_guard_old,pg_temp.navigan_prod_guard_new;
CREATE OR REPLACE VIEW migration_management.scoped_validator_identity AS
SELECT r.*
FROM migration_management.target_validator_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
    AND c.platform=r.adapter
WHERE r.worker_login=session_user AND c.status='ACTIVE' AND r.adapter='EKS'
    AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'
    AND r.status IN ('PENDING','ENABLED') AND r.approved_at<=clock_timestamp()
    AND r.readiness_expires_at>clock_timestamp()
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_prod_events'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(session_user,to_regrole('navigan_validator_operator'),'MEMBER'),false);

DO $guard$ BEGIN
 IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
     WHERE n.nspname='migration_management' AND p.proname='enroll_staging_preflight'
       AND encode(sha256(convert_to(p.prosrc,'UTF8')),'hex') IN
           ('811619cb41b771568b2d4bc50f33a5696291c3bd76d16fdd06cdc0f742a28f07', '3361f10856895d2a5a956b9d6a96ab1bb20523c14e8bd70f4737b31cf06de709')) <> 1 THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_FUNCTION_DRIFT: enroll_staging_preflight';
 END IF;
END $guard$;
CREATE OR REPLACE FUNCTION migration_management.enroll_staging_preflight(
    p_target text, p_expected_revision bigint, p_worker name, p_role text, p_namespaces text[], p_repositories text[]
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target record;
    next_revision bigint;
    target_arn text;
    allowed text[];
    repositories text[];
    binding text;
BEGIN
    -- Lock a canonical cluster row so initial enrollment and revision changes serialize.
    SELECT c.*, e.snapshot#>>'{configuration,account,accountId}' AS account_id,
              e.snapshot#>>'{configuration,location,region}' AS aws_region
    INTO target
    FROM cluster_management.clusters c
    JOIN environment_management.environment_versions e
      ON (e.environment_id,e.version) = (c.environment_id,c.environment_approved_version)
    WHERE c.cluster_id=p_target AND c.platform='EKS' AND c.status='ACTIVE'
      AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'
    FOR UPDATE OF c;
    IF NOT FOUND OR target.account_id IS NULL OR target.aws_region IS NULL
       OR target.account_id !~ '^[0-9]{12}$' OR target.aws_region !~ '^[a-z0-9-]+$'
       OR target.cluster_name !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'
       OR p_role IS NULL OR length(p_role)>544 OR p_role !~ '^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+$'
       OR split_part(p_role, ':', 5) <> target.account_id THEN
        RAISE EXCEPTION 'STAGING_TARGET_OR_ROLE_INVALID' USING ERRCODE='22023';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname=p_worker AND rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
          AND COALESCE(pg_has_role(oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_validator'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_prod_events'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
          AND NOT COALESCE(pg_has_role(oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    ) THEN
        RAISE EXCEPTION 'STAGING_WORKER_LOGIN_INVALID' USING ERRCODE='22023';
    END IF;
    IF p_namespaces IS NULL OR cardinality(p_namespaces) NOT BETWEEN 1 AND 100
       OR EXISTS (SELECT 1 FROM unnest(p_namespaces) ns
                  WHERE ns IS NULL OR ns !~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$'
                    OR ns IN ('kube-system','kube-public','kube-node-lease'))
       OR cardinality(p_namespaces) <> (SELECT count(DISTINCT ns) FROM unnest(p_namespaces) ns) THEN
        RAISE EXCEPTION 'STAGING_NAMESPACE_SCOPE_INVALID' USING ERRCODE='22023';
    END IF;
    IF EXISTS (SELECT 1 FROM migration_management.target_validator_registrations
               WHERE worker_login=p_worker OR worker_role_arn=p_role)
       OR p_repositories IS NULL OR cardinality(p_repositories) NOT BETWEEN 1 AND 100
       OR cardinality(p_repositories) <> (SELECT count(DISTINCT repo) FROM unnest(p_repositories) repo)
       OR EXISTS (SELECT 1 FROM unnest(p_repositories) repo
          WHERE repo IS NULL OR length(repo)>1024
          OR left(repo,length(target.account_id||'.dkr.ecr.'||target.aws_region||'.amazonaws.com/'))
              <> target.account_id||'.dkr.ecr.'||target.aws_region||'.amazonaws.com/'
          OR split_part(repo,'/',2)='' OR repo !~ '^[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/[a-z0-9]+([._/-][a-z0-9]+)*$') THEN
        RAISE EXCEPTION 'STAGING_REGISTRY_OR_IDENTITY_INVALID' USING ERRCODE='22023';
    END IF;
    SELECT array_agg(repo ORDER BY repo COLLATE "C") INTO repositories FROM unnest(p_repositories) repo;
    SELECT COALESCE(r.revision,0)+1 INTO next_revision
    FROM (SELECT p_target AS id) k
    LEFT JOIN migration_management.target_staging_preflight_registrations r ON r.target_cluster_id=k.id;
    IF p_expected_revision IS DISTINCT FROM next_revision-1 THEN
        RAISE EXCEPTION 'STAGING_REGISTRATION_CHANGED' USING ERRCODE='40001';
    END IF;
    SELECT array_agg(ns ORDER BY ns COLLATE "C") INTO allowed FROM unnest(p_namespaces) ns;
    target_arn := 'arn:aws:eks:'||target.aws_region||':'||target.account_id||':cluster/'||target.cluster_name;
    binding := encode(sha256(convert_to(jsonb_build_array(
        p_target,target.customer_id,target.environment_id,target.environment_approved_version,
        'EKS_PREFLIGHT',next_revision,p_worker,p_role,target_arn,allowed,repositories
    )::text,'UTF8')),'hex');
    INSERT INTO migration_management.target_staging_preflight_registrations (
        target_cluster_id,customer_id,environment_id,environment_approved_version,revision,
        worker_login,worker_role_arn,cluster_arn,allowed_namespaces,allowed_repositories,binding_digest,status
    ) VALUES (p_target,target.customer_id,target.environment_id,target.environment_approved_version,next_revision,
              p_worker,p_role,target_arn,allowed,repositories,binding,'PENDING')
    ON CONFLICT (target_cluster_id) DO UPDATE SET
        customer_id=excluded.customer_id,environment_id=excluded.environment_id,
        environment_approved_version=excluded.environment_approved_version,revision=excluded.revision,
        worker_login=excluded.worker_login,worker_role_arn=excluded.worker_role_arn,
        cluster_arn=excluded.cluster_arn,allowed_namespaces=excluded.allowed_namespaces,
        allowed_repositories=excluded.allowed_repositories,binding_digest=excluded.binding_digest,
        status='PENDING',readiness_expires_at=NULL,evidence_reference=NULL;
    INSERT INTO migration_management.staging_preflight_audit(target_cluster_id,revision,actor,action)
        VALUES(p_target,next_revision,session_user,'ENROLLED');
    UPDATE migration_management.staging_preflight_jobs SET status='FAILED',lease_token=NULL,lease_until=NULL,
        updated_at=clock_timestamp() WHERE target_cluster_id=p_target AND status IN ('QUEUED','RUNNING');
    RETURN next_revision;
END $$;

CREATE TEMP VIEW navigan_prod_guard_old AS
SELECT r.*
FROM migration_management.target_staging_preflight_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e
    ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
JOIN pg_roles u ON u.rolname=r.worker_login
WHERE c.platform='EKS' AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.cluster_arn='arn:aws:eks:'||(e.snapshot#>>'{configuration,location,region}')||':'||
        (e.snapshot#>>'{configuration,account,accountId}')||':cluster/'||c.cluster_name
    AND r.status='ENABLED' AND r.readiness_expires_at>clock_timestamp()
    AND u.rolcanlogin AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
    AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_plan_inputs','SELECT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_jobs','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_job_evidence','INSERT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_preflight_jobs','UPDATE')
    AND NOT EXISTS (SELECT 1 FROM migration_management.target_validator_registrations a
                    WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn);
CREATE TEMP VIEW navigan_prod_guard_new AS
SELECT r.*
FROM migration_management.target_staging_preflight_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e
    ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
JOIN pg_roles u ON u.rolname=r.worker_login
WHERE c.platform='EKS' AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.cluster_arn='arn:aws:eks:'||(e.snapshot#>>'{configuration,location,region}')||':'||
        (e.snapshot#>>'{configuration,account,accountId}')||':cluster/'||c.cluster_name
    AND r.status='ENABLED' AND r.readiness_expires_at>clock_timestamp()
    AND u.rolcanlogin AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
    AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_events'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_plan_inputs','SELECT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_jobs','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_job_evidence','INSERT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_preflight_jobs','UPDATE')
    AND NOT EXISTS (SELECT 1 FROM migration_management.target_validator_registrations a
                    WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn);
DO $guard$ BEGIN
 IF pg_get_viewdef('migration_management.staging_preflight_registrations_internal'::regclass) NOT IN
    (pg_get_viewdef('pg_temp.navigan_prod_guard_old'::regclass),
     pg_get_viewdef('pg_temp.navigan_prod_guard_new'::regclass)) THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_VIEW_DRIFT: staging_preflight_registrations_internal';
 END IF;
END $guard$;
DROP VIEW pg_temp.navigan_prod_guard_old,pg_temp.navigan_prod_guard_new;
CREATE OR REPLACE VIEW migration_management.staging_preflight_registrations_internal AS
SELECT r.*
FROM migration_management.target_staging_preflight_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e
    ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
JOIN pg_roles u ON u.rolname=r.worker_login
WHERE c.platform='EKS' AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.cluster_arn='arn:aws:eks:'||(e.snapshot#>>'{configuration,location,region}')||':'||
        (e.snapshot#>>'{configuration,account,accountId}')||':cluster/'||c.cluster_name
    AND r.status='ENABLED' AND r.readiness_expires_at>clock_timestamp()
    AND u.rolcanlogin AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
    AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_events'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_plan_inputs','SELECT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_jobs','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_job_evidence','INSERT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_preflight_jobs','UPDATE')
    AND NOT EXISTS (SELECT 1 FROM migration_management.target_validator_registrations a
                    WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn);

CREATE TEMP VIEW navigan_prod_guard_old AS
SELECT r.*
FROM migration_management.target_staging_writer_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e
    ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
JOIN pg_roles u ON u.rolname=r.worker_login
WHERE r.status='ENABLED' AND r.readiness_expires_at>clock_timestamp()
    AND c.platform='EKS' AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.cluster_arn='arn:aws:eks:'||(e.snapshot#>>'{configuration,location,region}')||':'||
        (e.snapshot#>>'{configuration,account,accountId}')||':cluster/'||c.cluster_name
    AND u.rolcanlogin AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
    AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_writer'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_writer_operator'),'MEMBER'),false)
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_plan_inputs','SELECT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_plans','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_receipts','INSERT')
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_validator_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn)
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_staging_preflight_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn);
CREATE TEMP VIEW navigan_prod_guard_new AS
SELECT r.*
FROM migration_management.target_staging_writer_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e
    ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
JOIN pg_roles u ON u.rolname=r.worker_login
WHERE r.status='ENABLED' AND r.readiness_expires_at>clock_timestamp()
    AND c.platform='EKS' AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.cluster_arn='arn:aws:eks:'||(e.snapshot#>>'{configuration,location,region}')||':'||
        (e.snapshot#>>'{configuration,account,accountId}')||':cluster/'||c.cluster_name
    AND u.rolcanlogin AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
    AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_writer'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_events'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_writer_operator'),'MEMBER'),false)
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_plan_inputs','SELECT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_plans','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_receipts','INSERT')
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_validator_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn)
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_staging_preflight_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn);
DO $guard$ BEGIN
 IF pg_get_viewdef('migration_management.staging_writer_identity'::regclass) NOT IN
    (pg_get_viewdef('pg_temp.navigan_prod_guard_old'::regclass),
     pg_get_viewdef('pg_temp.navigan_prod_guard_new'::regclass)) THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_VIEW_DRIFT: staging_writer_identity';
 END IF;
END $guard$;
DROP VIEW pg_temp.navigan_prod_guard_old,pg_temp.navigan_prod_guard_new;
CREATE OR REPLACE VIEW migration_management.staging_writer_identity AS
SELECT r.*
FROM migration_management.target_staging_writer_registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e
    ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
JOIN pg_roles u ON u.rolname=r.worker_login
WHERE r.status='ENABLED' AND r.readiness_expires_at>clock_timestamp()
    AND c.platform='EKS' AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.cluster_arn='arn:aws:eks:'||(e.snapshot#>>'{configuration,location,region}')||':'||
        (e.snapshot#>>'{configuration,account,accountId}')||':cluster/'||c.cluster_name
    AND u.rolcanlogin AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
    AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_writer'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_events'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_validator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_validator_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_preflight'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_preflight_operator'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_writer_operator'),'MEMBER'),false)
    AND NOT has_any_column_privilege(u.oid,'migration_management.validation_plan_inputs','SELECT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_plans','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_receipts','INSERT')
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_validator_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn)
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_staging_preflight_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn);

DO $guard$ BEGIN
 IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
     WHERE n.nspname='migration_management' AND p.proname='attest_staging_writer'
       AND encode(sha256(convert_to(p.prosrc,'UTF8')),'hex') IN
           ('1ca269959edef03f02b094b9c5fa2f38040882a8624a9a94fbfbca21991d54df', 'fa9e91e90444ecdc0266c35bd7b8e0ca0135df64acbe5da5ebc748d42b98f376')) <> 1 THEN
  RAISE EXCEPTION 'PROD_RUNTIME_BOOTSTRAP_FUNCTION_DRIFT: attest_staging_writer';
 END IF;
END $guard$;
CREATE OR REPLACE FUNCTION migration_management.attest_staging_writer(
    p_target text,p_expected_revision bigint,p_plan text,p_worker name,p_role text,
    p_checks text[],p_reference text
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    target record;
    ready record;
    next_revision bigint;
    allowed text[];
    binding text;
    target_arn text;
    old_stage record;
BEGIN
    IF p_reference IS NULL OR p_reference !~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{2,199}$'
       OR cardinality(p_checks) IS DISTINCT FROM 6
       OR NOT (p_checks @> ARRAY['PRIVATE_ROUTING','CREATE_ONLY_EXACT_SCOPE','TARGET_SECRETS_CONFIGURED',
             'TARGET_NODE_PULL_AUTHORIZED','STAGING_TRAFFIC_ISOLATED','TARGET_DATA_DISPOSITION_APPROVED']) THEN
        RAISE EXCEPTION 'STAGING_WRITER_ATTESTATION_INCOMPLETE' USING ERRCODE='22023';
    END IF;
    SELECT c.*,e.snapshot#>>'{configuration,account,accountId}' AS account_id,
           e.snapshot#>>'{configuration,location,region}' AS aws_region INTO target
    FROM cluster_management.clusters c JOIN environment_management.environment_versions e
      ON (e.environment_id,e.version)=(c.environment_id,c.environment_approved_version)
    WHERE c.cluster_id=p_target AND c.platform='EKS' AND c.status='ACTIVE'
      AND COALESCE(c.workflow->>'ownershipStatus','')<>'ARCHIVED' FOR UPDATE OF c;
    IF NOT FOUND OR target.account_id IS NULL OR target.account_id !~ '^[0-9]{12}$'
       OR target.aws_region IS NULL OR target.aws_region !~ '^[a-z0-9-]+$'
       OR target.cluster_name !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'
       OR p_role IS NULL OR length(p_role)>544 OR p_role !~ '^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+$'
       OR split_part(p_role,':',5)<>target.account_id THEN
        RAISE EXCEPTION 'STAGING_WRITER_TARGET_INVALID' USING ERRCODE='22023';
    END IF;
    SELECT e.*,i.task_inputs INTO ready FROM migration_management.staging_preflight_eligible e
      JOIN migration_management.validation_plan_inputs i USING(plan_id)
      WHERE e.target_cluster_id=p_target AND e.plan_id=p_plan;
    IF NOT FOUND THEN RAISE EXCEPTION 'STAGING_WRITER_ADMISSION_REQUIRED' USING ERRCODE='22023'; END IF;
    SELECT array_agg(DISTINCT t.value#>>'{metadata,namespace}' ORDER BY t.value#>>'{metadata,namespace}')
      INTO allowed FROM jsonb_each(ready.task_inputs) t;
    IF allowed IS NULL OR cardinality(allowed) NOT BETWEEN 1 AND 100
       OR EXISTS(SELECT 1 FROM unnest(allowed) ns WHERE ns IS NULL OR ns !~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$'
            OR ns IN ('kube-system','kube-public','kube-node-lease')) THEN
        RAISE EXCEPTION 'STAGING_WRITER_NAMESPACE_INVALID' USING ERRCODE='22023';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_roles u WHERE u.rolname=p_worker AND u.rolcanlogin
           AND NOT (u.rolsuper OR u.rolbypassrls OR u.rolcreaterole OR u.rolcreatedb OR u.rolreplication)
           AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_writer'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_api'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_prod_events'),'MEMBER'),false))
       OR EXISTS(SELECT 1 FROM migration_management.target_validator_registrations a WHERE a.worker_login=p_worker OR a.worker_role_arn=p_role)
       OR EXISTS(SELECT 1 FROM migration_management.target_staging_preflight_registrations a WHERE a.worker_login=p_worker OR a.worker_role_arn=p_role) THEN
        RAISE EXCEPTION 'STAGING_WRITER_IDENTITY_INVALID' USING ERRCODE='22023';
    END IF;
    SELECT COALESCE(r.revision,0)+1 INTO next_revision FROM (SELECT p_target AS id) t
       LEFT JOIN migration_management.target_staging_writer_registrations r ON r.target_cluster_id=t.id;
    IF p_expected_revision IS DISTINCT FROM next_revision-1 THEN
        RAISE EXCEPTION 'STAGING_WRITER_REGISTRATION_CHANGED' USING ERRCODE='40001';
    END IF;
    target_arn := 'arn:aws:eks:'||target.aws_region||':'||target.account_id||':cluster/'||target.cluster_name;
    binding := encode(sha256(convert_to(jsonb_build_array(p_target,target.customer_id,target.environment_id,
        target.environment_approved_version,p_plan,ready.plan_digest,next_revision,p_worker,p_role,target_arn,
        allowed,p_reference)::text,'UTF8')),'hex');
    INSERT INTO migration_management.target_staging_writer_registrations
      (target_cluster_id,customer_id,environment_id,environment_approved_version,admission_plan_id,admission_digest,
       revision,worker_login,worker_role_arn,cluster_arn,allowed_namespaces,binding_digest,status,
       readiness_expires_at,evidence_reference,attested_by)
    VALUES(p_target,target.customer_id,target.environment_id,target.environment_approved_version,p_plan,ready.plan_digest,
      next_revision,p_worker,p_role,target_arn,allowed,binding,'ENABLED',ready.valid_until,p_reference,session_user)
    ON CONFLICT(target_cluster_id) DO UPDATE SET customer_id=excluded.customer_id,environment_id=excluded.environment_id,
      environment_approved_version=excluded.environment_approved_version,admission_plan_id=excluded.admission_plan_id,
      admission_digest=excluded.admission_digest,revision=excluded.revision,worker_login=excluded.worker_login,
      worker_role_arn=excluded.worker_role_arn,cluster_arn=excluded.cluster_arn,allowed_namespaces=excluded.allowed_namespaces,
      binding_digest=excluded.binding_digest,status='ENABLED',readiness_expires_at=excluded.readiness_expires_at,
      evidence_reference=excluded.evidence_reference,attested_by=excluded.attested_by,updated_at=clock_timestamp();
    IF NOT EXISTS(SELECT 1 FROM migration_management.staging_writer_identity WHERE target_cluster_id=p_target) THEN
        RAISE EXCEPTION 'STAGING_WRITER_PRIVILEGES_INVALID' USING ERRCODE='22023';
    END IF;
    FOR old_stage IN SELECT stage_id FROM migration_management.staging_execution_plans
       WHERE target_cluster_id=p_target AND status IN ('SUBMITTED','APPROVED','QUEUED','RUNNING') LOOP
        PERFORM migration_management.retire_staging_execution(old_stage.stage_id);
    END LOOP;
    INSERT INTO migration_management.staging_writer_audit(target_cluster_id,revision,actor,action,evidence_reference)
       VALUES(p_target,next_revision,session_user,'ATTESTED',p_reference);
    RETURN next_revision;
END $$;

