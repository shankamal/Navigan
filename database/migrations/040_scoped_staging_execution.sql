BEGIN;
-- Actual workload staging is a separate approval and identity. Never change
-- the admission dry-run worker or allow the read-only preflight worker to write.
CREATE TABLE migration_management.target_staging_writer_registrations (
    target_cluster_id varchar(50) PRIMARY KEY REFERENCES cluster_management.clusters,
    customer_id varchar(50) NOT NULL,
    environment_id varchar(50) NOT NULL,
    environment_approved_version bigint NOT NULL,
    admission_plan_id varchar(40) NOT NULL REFERENCES migration_management.validation_plans,
    admission_digest char(64) NOT NULL,
    revision bigint NOT NULL CHECK(revision>0),
    worker_login name NOT NULL UNIQUE,
    worker_role_arn text NOT NULL UNIQUE,
    cluster_arn text NOT NULL,
    allowed_namespaces text[] NOT NULL,
    binding_digest char(64) NOT NULL CHECK(binding_digest ~ '^[a-f0-9]{64}$'),
    status text NOT NULL CHECK(status IN ('ENABLED','DISABLED')),
    readiness_expires_at timestamptz NOT NULL,
    evidence_reference text NOT NULL,
    attested_by name NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE migration_management.staging_execution_plans (
    stage_id varchar(40) PRIMARY KEY CHECK(stage_id ~ '^STG-[a-f0-9]{32}$'),
    migration_id varchar(50) NOT NULL REFERENCES migration_management.migrations,
    admission_plan_id varchar(40) NOT NULL UNIQUE REFERENCES migration_management.validation_plans,
    admission_digest char(64) NOT NULL,
    preflight_id varchar(40) NOT NULL REFERENCES migration_management.staging_preflight_jobs,
    preflight_report_digest char(64) NOT NULL,
    target_cluster_id varchar(50) NOT NULL REFERENCES cluster_management.clusters,
    registration_digest char(64) NOT NULL,
    target_evidence_reference text NOT NULL,
    stage_digest char(64) NOT NULL CHECK(stage_digest ~ '^[a-f0-9]{64}$'),
    status text NOT NULL CHECK(status IN ('SUBMITTED','APPROVED','QUEUED','RUNNING','STAGED','VERIFICATION_PENDING','FAILED','CLEANUP_REQUIRED','CANCELLED')),
    version bigint NOT NULL DEFAULT 1 CHECK(version>0),
    submitted_by varchar(100) NOT NULL,
    approved_by varchar(100),
    approved_digest char(64),
    queued_by varchar(100),
    deadline timestamptz NOT NULL,
    lease_token varchar(32),
    lease_until timestamptz,
    runtime_report jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(deadline>created_at),
    CHECK((status='RUNNING')=(lease_token IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK(approved_by IS NULL OR (approved_by<>submitted_by AND approved_digest=stage_digest)),
    CHECK(status NOT IN ('APPROVED','QUEUED','RUNNING','STAGED','VERIFICATION_PENDING','CLEANUP_REQUIRED')
          OR (approved_by IS NOT NULL AND approved_digest=stage_digest))
);
-- One active or previously mutated staging operation per migration. No blind
-- replay after partial create or completed staging, even with a new admission.
CREATE UNIQUE INDEX staging_execution_one_migration ON migration_management.staging_execution_plans(migration_id)
    WHERE status NOT IN ('FAILED','CANCELLED');
CREATE TABLE migration_management.staging_execution_receipts (
    stage_id varchar(40) NOT NULL REFERENCES migration_management.staging_execution_plans,
    task_id varchar(128) NOT NULL,
    input_digest char(64) NOT NULL,
    identity jsonb NOT NULL,
    status text NOT NULL CHECK(status IN ('INTENT','CREATED')),
    object_uid text,
    resource_version text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    confirmed_at timestamptz,
    PRIMARY KEY(stage_id,task_id),
    CHECK((status='CREATED')=(object_uid IS NOT NULL AND resource_version IS NOT NULL AND confirmed_at IS NOT NULL))
);
CREATE TABLE migration_management.staging_writer_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target_cluster_id varchar(50) NOT NULL REFERENCES cluster_management.clusters,
    revision bigint NOT NULL,
    actor name NOT NULL,
    action text NOT NULL CHECK(action IN ('ATTESTED','DISABLED')),
    evidence_reference text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON migration_management.target_staging_writer_registrations,
    migration_management.staging_execution_plans,migration_management.staging_execution_receipts,
    migration_management.staging_writer_audit FROM PUBLIC;

-- The original preflight context is mandatory until the first write intent.
-- After that, expected object inventory changes cannot invalidate our own
-- create-only run. This view retains the original assessment, current source,
-- workspace pins, exact target/connector identity and original expiry. Per-item
-- exact GET and the Kubernetes admission API remain mandatory throughout.
CREATE VIEW migration_management.staging_write_context_internal AS
SELECT p.plan_id, m.version AS migration_version, m.planning_draft,
       m.target_configuration, a.target_snapshot,
       jsonb_build_object(
           'cluster_id', k.cluster_id, 'cluster_name', k.cluster_name,
           'customer_id', k.customer_id, 'environment_id', k.environment_id,
           'environment_approved_version', k.environment_approved_version,
           'platform', k.platform, 'connectorId', r.connector_id
       ) AS target_identity,
       COALESCE(s.delivery_configuration -> 'deploymentDiscovery', '{}'::jsonb) AS source_discovery,
       w.manifest -> 'artifacts' AS manifest_artifacts, w.bucket_name,
       w.workspace_id
FROM migration_management.validation_plans p
JOIN migration_management.migrations m ON m.migration_id = p.migration_id
JOIN migration_management.source_clusters s
  ON s.source_cluster_id = m.source_configuration ->> 'sourceClusterId'
  AND s.customer_id = m.customer_id
JOIN migration_management.artifact_workspaces w
  ON w.workspace_id = p.context ->> 'workspaceId'
  AND w.migration_id = m.migration_id AND w.customer_id = m.customer_id
  AND w.source_cluster_id = s.source_cluster_id
JOIN LATERAL (
    SELECT inventory_digest, inventory_version
    FROM migration_management.migration_source_inventories
    WHERE migration_id = m.migration_id ORDER BY inventory_version DESC LIMIT 1
) i ON i.inventory_digest = w.inventory_digest
   AND i.inventory_digest = p.context ->> 'sourceInventoryDigest'
   AND (COALESCE(w.manifest ->> 'storageLayoutVersion', '1') <> '2'
        OR i.inventory_version = w.inventory_version)
JOIN LATERAL (
    SELECT assessment_version, inventory_digest
    FROM migration_management.migration_assessments
    WHERE migration_id = m.migration_id ORDER BY assessment_version DESC LIMIT 1
) assessment ON assessment.inventory_digest = i.inventory_digest
JOIN LATERAL (
    SELECT target_cluster_id, assessment_version, target_snapshot, worker_evidence_hash
    FROM migration_management.migration_target_assessments
    WHERE migration_id = m.migration_id ORDER BY created_at DESC, id DESC LIMIT 1
) a ON a.assessment_version = assessment.assessment_version
   AND a.assessment_version::text = p.context ->> 'assessmentVersion'
JOIN cluster_management.clusters k ON k.cluster_id = a.target_cluster_id
    AND k.cluster_id = m.target_configuration ->> 'clusterId'
    AND k.customer_id = m.customer_id AND k.platform = 'EKS' AND k.status = 'ACTIVE'
JOIN cluster_management.cluster_runtime_inventories r ON r.cluster_id = k.cluster_id
JOIN cluster_management.cluster_connectors c
  ON c.connector_id = r.connector_id AND c.cluster_id = k.cluster_id AND c.status = 'ACTIVE'
WHERE p.status = 'COMPLETED' AND p.target_platform = 'EKS'
  AND p.plan_digest=p.approved_plan_digest
  AND m.version::text=p.context->>'migrationVersion'
  AND (p.prepared_plan->>'validUntil')::timestamptz>clock_timestamp()
  AND (a.target_snapshot->>'expiresAt')::timestamptz>clock_timestamp()
  AND m.status IN ('ASSESSMENT_READY', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', 'REJECTED')
  AND NOT EXISTS (
      SELECT 1 FROM migration_management.migration_audit_log deleted
      WHERE deleted.migration_id = m.migration_id AND deleted.action = 'MIGRATION_DELETED'
  )
  AND NOT EXISTS (
      SELECT 1 FROM migration_management.workspace_collection_jobs j
      WHERE j.workspace_id = w.workspace_id AND j.status IN ('QUEUED', 'RUNNING')
  )
  AND COALESCE(k.workflow ->> 'ownershipStatus', '') <> 'ARCHIVED'
  AND r.connector_id = a.target_snapshot ->> 'connectorId'
  AND r.expires_at > clock_timestamp()
  AND k.cluster_name=a.target_snapshot->>'clusterName'
  AND k.status=a.target_snapshot->>'clusterStatus';

CREATE VIEW migration_management.staging_writer_identity AS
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

-- Terminalize only the exact stage; retain uncertain intents for controlled
-- reconciliation, never mark them failed-and-retryable.
CREATE FUNCTION migration_management.retire_staging_execution(p_stage text)
RETURNS void LANGUAGE sql SET search_path=pg_catalog,pg_temp AS $$
    UPDATE migration_management.staging_execution_plans s
    SET status=CASE
        WHEN EXISTS(SELECT 1 FROM migration_management.staging_execution_receipts r WHERE r.stage_id=s.stage_id)
        THEN CASE WHEN (SELECT count(*) FROM migration_management.staging_execution_receipts r WHERE r.stage_id=s.stage_id AND r.status='CREATED')
            = (SELECT jsonb_array_length(p.prepared_plan->'tasks') FROM migration_management.validation_plans p WHERE p.plan_id=s.admission_plan_id)
            THEN 'VERIFICATION_PENDING' ELSE 'CLEANUP_REQUIRED' END
        ELSE 'FAILED' END,
        lease_token=NULL,lease_until=NULL,version=version+1,updated_at=clock_timestamp()
    WHERE s.stage_id=p_stage AND s.status IN ('SUBMITTED','APPROVED','QUEUED','RUNNING')
$$;

-- Enroll/attest one separate identity against one exact completed admission.
-- Operator evidence explicitly covers Secret configuration, node pull rights,
-- ingress/jobs/writer isolation and the approved empty/external data strategy.
-- Operator obtains the exact sealed identity list, never manifest contents.
CREATE FUNCTION migration_management.staging_writer_guard_scope(p_plan text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT jsonb_build_object('planId',e.plan_id,'planDigest',e.plan_digest,
        'targetId',e.target_cluster_id,'validUntil',e.valid_until,
        'identities',(SELECT jsonb_agg(jsonb_build_object('apiVersion',d.value->>'apiVersion',
            'kind',d.value->>'kind','namespace',d.value#>>'{metadata,namespace}',
            'name',d.value#>>'{metadata,name}') ORDER BY d.key)
            FROM jsonb_each(i.task_inputs) d))
    FROM migration_management.staging_preflight_eligible e
    JOIN migration_management.validation_plan_inputs i USING(plan_id)
    WHERE e.plan_id=p_plan
$$;

CREATE FUNCTION migration_management.attest_staging_writer(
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
           AND COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_writer'),'MEMBER'),false))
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

CREATE FUNCTION migration_management.disable_staging_writer(p_target text,p_revision bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE old_stage record;
BEGIN
    UPDATE migration_management.target_staging_writer_registrations SET status='DISABLED',updated_at=clock_timestamp()
       WHERE target_cluster_id=p_target AND revision=p_revision AND status='ENABLED';
    IF NOT FOUND THEN RETURN false; END IF;
    FOR old_stage IN SELECT stage_id FROM migration_management.staging_execution_plans
       WHERE target_cluster_id=p_target AND status IN ('SUBMITTED','APPROVED','QUEUED','RUNNING') LOOP
        PERFORM migration_management.retire_staging_execution(old_stage.stage_id);
    END LOOP;
    INSERT INTO migration_management.staging_writer_audit(target_cluster_id,revision,actor,action)
       VALUES(p_target,p_revision,session_user,'DISABLED');
    RETURN true;
END $$;

-- Initial eligibility is exact, current completed preflight and distinct
-- writer attestation for the same admission seal. The API also validates the
-- full redacted report structure and immutable task inputs before submission.
CREATE VIEW migration_management.staging_writer_ready AS
SELECT p.migration_id,l.plan_id,l.plan_digest,l.job_id AS preflight_id,l.report_digest,
       l.target_cluster_id,r.binding_digest AS registration_digest,r.worker_login,r.worker_role_arn,
       r.cluster_arn,r.allowed_namespaces,r.evidence_reference,
       LEAST(l.deadline,r.readiness_expires_at) AS valid_until
FROM migration_management.staging_preflight_live_jobs l
JOIN migration_management.validation_plans p USING(plan_id)
JOIN migration_management.staging_writer_identity r
    ON r.target_cluster_id=l.target_cluster_id AND r.admission_plan_id=l.plan_id AND r.admission_digest=l.plan_digest
WHERE l.status='COMPLETED' AND l.report_digest=encode(sha256(convert_to(l.report::text,'UTF8')),'hex')
    AND l.report->>'status'='PREFLIGHT_OBSERVED_WITH_BLOCKERS' AND l.report->'admissionCurrent'='true'::jsonb
    AND l.report->'executionReady'='false'::jsonb
    AND jsonb_typeof(l.report->'targetResources')='array'
    AND jsonb_array_length(l.report->'targetResources')=jsonb_array_length(p.prepared_plan->'tasks')
    AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(l.report->'targetResources') x
                   WHERE x->>'action' IS DISTINCT FROM 'CREATE_CANDIDATE')
    AND jsonb_typeof(l.report->'controllerManagedClaims')='array'
    AND jsonb_typeof(l.report->'images')='array'
    AND jsonb_typeof(l.report->'namespaces')='array'
    AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(l.report->'controllerManagedClaims') x
                   WHERE x->>'status' IS DISTINCT FROM 'ABSENT')
    AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(l.report->'images') x
                   WHERE x->>'status' IS DISTINCT FROM 'DIGEST_OBSERVED')
    AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(l.report->'namespaces') x
                   WHERE x->'active' IS DISTINCT FROM 'true'::jsonb)
    AND NOT EXISTS(SELECT 1 FROM migration_management.staging_preflight_jobs newer
                   WHERE newer.plan_id=l.plan_id AND (newer.created_at,newer.job_id)>(l.created_at,l.job_id));

CREATE FUNCTION migration_management.submit_staging_execution(
    p_migration text,p_plan text,p_digest text,p_preflight text,p_actor text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE ready record; stage text; sealed text; prior record;
BEGIN
    PERFORM 1 FROM migration_management.migrations WHERE migration_id=p_migration FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    PERFORM 1 FROM migration_management.target_staging_writer_registrations r
       JOIN migration_management.validation_plans p ON p.plan_id=p_plan AND r.target_cluster_id=p.context->>'targetClusterId'
       FOR SHARE OF r;
    SELECT * INTO ready FROM migration_management.staging_writer_ready
       WHERE migration_id=p_migration AND plan_id=p_plan AND plan_digest=p_digest AND preflight_id=p_preflight;
    IF NOT FOUND OR ready.valid_until<=clock_timestamp()+interval '20 seconds' THEN RETURN NULL; END IF;
    FOR prior IN SELECT stage_id FROM migration_management.staging_execution_plans
         WHERE migration_id=p_migration AND status IN ('SUBMITTED','APPROVED','QUEUED','RUNNING')
           AND (deadline<=clock_timestamp() OR (status='RUNNING' AND lease_until<=clock_timestamp())) LOOP
        PERFORM migration_management.retire_staging_execution(prior.stage_id);
    END LOOP;
    IF EXISTS(SELECT 1 FROM migration_management.staging_execution_plans WHERE admission_plan_id=p_plan
         OR (migration_id=p_migration AND status NOT IN ('FAILED','CANCELLED'))) THEN RETURN NULL; END IF;
    stage := 'STG-'||replace(gen_random_uuid()::text,'-','');
    sealed := encode(sha256(convert_to(jsonb_build_array('CREATE_ONLY',stage,p_migration,p_plan,p_digest,p_preflight,
         ready.report_digest,ready.target_cluster_id,ready.registration_digest,ready.valid_until,p_actor)::text,'UTF8')),'hex');
    INSERT INTO migration_management.staging_execution_plans(stage_id,migration_id,admission_plan_id,
        admission_digest,preflight_id,preflight_report_digest,target_cluster_id,registration_digest,stage_digest,
        status,submitted_by,deadline,target_evidence_reference)
    VALUES(stage,p_migration,p_plan,p_digest,p_preflight,ready.report_digest,ready.target_cluster_id,
        ready.registration_digest,sealed,'SUBMITTED',p_actor,ready.valid_until,ready.evidence_reference);
    RETURN stage;
END $$;

CREATE FUNCTION migration_management.change_staging_execution(
    p_migration text,p_plan text,p_version bigint,p_digest text,p_actor text,p_action text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE current_stage record;
BEGIN
    PERFORM 1 FROM migration_management.target_staging_writer_registrations r
       JOIN migration_management.validation_plans p ON p.plan_id=p_plan AND r.target_cluster_id=p.context->>'targetClusterId'
       FOR SHARE OF r;
    SELECT s.* INTO current_stage FROM migration_management.staging_execution_plans s
       WHERE migration_id=p_migration AND admission_plan_id=p_plan AND version=p_version
         AND stage_digest=p_digest FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF p_action='cancel' AND current_stage.status IN ('SUBMITTED','APPROVED','QUEUED') THEN
        UPDATE migration_management.staging_execution_plans SET status='CANCELLED',version=version+1,
           updated_at=clock_timestamp() WHERE stage_id=current_stage.stage_id;
        RETURN true;
    END IF;
    IF current_stage.deadline<=clock_timestamp()+interval '20 seconds' OR NOT EXISTS(
       SELECT 1 FROM migration_management.staging_writer_ready r WHERE r.plan_id=p_plan AND r.plan_digest=current_stage.admission_digest
          AND r.preflight_id=current_stage.preflight_id AND r.report_digest=current_stage.preflight_report_digest
          AND r.registration_digest=current_stage.registration_digest AND r.valid_until>=current_stage.deadline)
       THEN RETURN false; END IF;
    IF p_action='approve' AND current_stage.status='SUBMITTED' AND p_actor<>current_stage.submitted_by THEN
        UPDATE migration_management.staging_execution_plans SET status='APPROVED',approved_by=p_actor,
          approved_digest=stage_digest,version=version+1,updated_at=clock_timestamp() WHERE stage_id=current_stage.stage_id;
        RETURN true;
    ELSIF p_action='execute' AND current_stage.status='APPROVED' AND p_actor<>current_stage.approved_by THEN
        UPDATE migration_management.staging_execution_plans SET status='QUEUED',queued_by=p_actor,
          version=version+1,updated_at=clock_timestamp() WHERE stage_id=current_stage.stage_id;
        RETURN true;
    END IF;
    RETURN false;
END $$;

-- Current source, target registration, original admission and evidence pin,
-- original deadline, plus initial preflight gate until the first intent.
CREATE VIEW migration_management.staging_writer_live AS
SELECT s.*,r.worker_login,r.worker_role_arn,r.cluster_arn,r.allowed_namespaces,r.evidence_reference,
       q.admission_job_id,a.worker_role_arn AS admission_role_arn,j.created_at AS admission_started_at
FROM migration_management.staging_execution_plans s
JOIN migration_management.staging_writer_identity r ON r.target_cluster_id=s.target_cluster_id
    AND r.binding_digest=s.registration_digest AND r.admission_plan_id=s.admission_plan_id AND r.admission_digest=s.admission_digest
JOIN migration_management.validation_plans p ON p.plan_id=s.admission_plan_id AND p.plan_digest=s.admission_digest
JOIN migration_management.staging_write_context_internal v ON v.plan_id=p.plan_id
JOIN migration_management.staging_preflight_jobs q ON q.job_id=s.preflight_id AND q.plan_id=p.plan_id
    AND q.plan_digest=s.admission_digest AND q.status='COMPLETED' AND q.report_digest=s.preflight_report_digest
    AND q.report_digest=encode(sha256(convert_to(q.report::text,'UTF8')),'hex')
JOIN migration_management.staging_preflight_registrations_internal b ON b.target_cluster_id=s.target_cluster_id
    AND b.binding_digest=q.registration_digest
JOIN migration_management.validation_jobs j ON j.job_id=q.admission_job_id AND j.plan_id=p.plan_id
    AND j.plan_digest=s.admission_digest AND j.status='COMPLETED' AND j.deadline>=s.deadline
JOIN migration_management.target_validator_registrations a ON a.target_cluster_id=s.target_cluster_id
    AND a.binding_digest=p.context->>'executorRegistrationDigest' AND a.status='ENABLED'
    AND a.readiness_expires_at>clock_timestamp()
WHERE s.status IN ('QUEUED','RUNNING') AND s.approved_digest=s.stage_digest
    AND s.approved_by<>s.submitted_by AND s.queued_by<>s.approved_by
    AND s.deadline>clock_timestamp() AND r.readiness_expires_at>=s.deadline AND q.deadline>=s.deadline
    AND (EXISTS(SELECT 1 FROM migration_management.staging_execution_receipts x WHERE x.stage_id=s.stage_id)
         OR EXISTS(SELECT 1 FROM migration_management.staging_writer_ready e
            WHERE e.plan_id=s.admission_plan_id AND e.preflight_id=s.preflight_id
              AND e.registration_digest=s.registration_digest AND e.valid_until>=s.deadline));

CREATE FUNCTION migration_management.staging_writer_claim()
RETURNS TABLE(stage_id varchar,lease_token varchar) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expired record;
BEGIN
    PERFORM 1 FROM migration_management.target_staging_writer_registrations WHERE worker_login=session_user FOR SHARE;
    FOR expired IN SELECT s.stage_id FROM migration_management.staging_execution_plans s
      JOIN migration_management.target_staging_writer_registrations r ON r.target_cluster_id=s.target_cluster_id
       AND r.binding_digest=s.registration_digest AND r.worker_login=session_user
      WHERE s.status IN ('QUEUED','RUNNING')
        AND (s.deadline<=clock_timestamp() OR (s.status='RUNNING' AND s.lease_until<=clock_timestamp()))
      FOR UPDATE OF s SKIP LOCKED LOOP
        PERFORM migration_management.retire_staging_execution(expired.stage_id);
    END LOOP;
    RETURN QUERY
    WITH candidate AS (
        SELECT s.stage_id FROM migration_management.staging_execution_plans s
        JOIN migration_management.staging_writer_live l USING(stage_id)
        WHERE l.worker_login=session_user AND s.status='QUEUED' AND s.deadline>clock_timestamp()+interval '15 seconds'
        ORDER BY s.created_at,s.stage_id FOR UPDATE OF s SKIP LOCKED LIMIT 1
    )
    UPDATE migration_management.staging_execution_plans s SET status='RUNNING',version=version+1,
      lease_token=replace(gen_random_uuid()::text,'-',''),lease_until=LEAST(s.deadline,clock_timestamp()+interval '2 minutes'),
      updated_at=clock_timestamp() FROM candidate c WHERE s.stage_id=c.stage_id RETURNING s.stage_id,s.lease_token;
END $$;

CREATE FUNCTION migration_management.staging_writer_inputs(p_stage text,p_token text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_writer_registrations WHERE worker_login=session_user FOR SHARE;
    UPDATE migration_management.staging_execution_plans s SET lease_until=LEAST(s.deadline,clock_timestamp()+interval '2 minutes'),
        updated_at=clock_timestamp()
      FROM migration_management.staging_writer_live l WHERE l.stage_id=s.stage_id AND l.worker_login=session_user
        AND s.stage_id=p_stage AND s.lease_token=p_token AND s.status='RUNNING' AND s.lease_until>clock_timestamp();
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN (SELECT jsonb_build_object(
        'plan',to_jsonb(p),'task_inputs',i.task_inputs,
        'migration',jsonb_build_object('migration_id',m.migration_id,'customer_id',m.customer_id,
          'version',m.version,'source_configuration',m.source_configuration,'target_configuration',m.target_configuration,
          'target_platform',m.target_platform,'planning_draft',m.planning_draft),
        'worker_context',to_jsonb(v),
        'registration',jsonb_build_object('target_cluster_id',l.target_cluster_id,'worker_role_arn',l.worker_role_arn,
          'cluster_arn',l.cluster_arn,'allowed_namespaces',l.allowed_namespaces,'binding_digest',l.registration_digest),
        'artifact_records',COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'artifact_id',a.artifact_id,'status',a.status,'object_key',a.object_key,
            'object_version',a.object_version,'sha256',a.sha256,'size_bytes',a.size_bytes) ORDER BY a.artifact_id)
             FROM migration_management.workspace_artifacts a WHERE a.workspace_id=v.workspace_id),'[]'::jsonb),
        'admission_job_id',l.admission_job_id,'admission_role_arn',l.admission_role_arn,
        'admission_started_at',l.admission_started_at,
        'evidence',COALESCE((SELECT jsonb_agg(jsonb_build_object('evidence',e.evidence,'report',e.report)
              ORDER BY e.task_id) FROM migration_management.validation_job_evidence e
              WHERE e.job_id=l.admission_job_id),'[]'::jsonb),
        'stage_id',l.stage_id,'stage_digest',l.stage_digest,'approved_digest',l.approved_digest,
        'submitted_by',l.submitted_by,'approved_by',l.approved_by,'preflight_id',l.preflight_id,
        'preflight_report',q.report,'deadline',l.deadline)
      FROM migration_management.staging_writer_live l
      JOIN migration_management.validation_plans p ON p.plan_id=l.admission_plan_id
      JOIN migration_management.migrations m ON m.migration_id=p.migration_id
      JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
      JOIN migration_management.staging_write_context_internal v ON v.plan_id=p.plan_id
      JOIN migration_management.staging_preflight_jobs q ON q.job_id=l.preflight_id
      WHERE l.stage_id=p_stage AND l.lease_token=p_token AND l.worker_login=session_user
        AND l.status='RUNNING' AND l.lease_until>clock_timestamp());
END $$;

-- Durable intent before every POST; the worker cannot manufacture task ids
-- or input digests, replay a prior attempt or adopt an existing object.
CREATE FUNCTION migration_management.staging_writer_intent(p_stage text,p_token text,p_task text,p_input text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_writer_registrations WHERE worker_login=session_user FOR SHARE;
    PERFORM 1 FROM migration_management.staging_execution_plans s JOIN migration_management.staging_writer_live l USING(stage_id)
      WHERE s.stage_id=p_stage AND s.lease_token=p_token AND l.worker_login=session_user
        AND s.status='RUNNING' AND s.lease_until>clock_timestamp() FOR UPDATE OF s;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO migration_management.staging_execution_receipts(stage_id,task_id,input_digest,identity,status)
    SELECT l.stage_id,p_task,p_input,jsonb_build_object('apiVersion',d.value->>'apiVersion','kind',d.value->>'kind',
        'namespace',d.value#>>'{metadata,namespace}','name',d.value#>>'{metadata,name}'),'INTENT'
    FROM migration_management.staging_writer_live l
    JOIN migration_management.validation_plans p ON p.plan_id=l.admission_plan_id
    JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
    CROSS JOIN LATERAL jsonb_each(i.task_inputs) d
    CROSS JOIN LATERAL jsonb_array_elements(p.prepared_plan->'tasks') t
    WHERE l.stage_id=p_stage AND l.lease_token=p_token AND l.worker_login=session_user
      AND l.status='RUNNING' AND l.lease_until>clock_timestamp()
      AND l.deadline>clock_timestamp()+interval '10 seconds'
      AND d.key=p_task AND t->>'taskId'=p_task AND t->>'inputDigest'=p_input
      AND t->>'capability'='KUBERNETES_ADMISSION' AND t->>'validationMode'='TARGET_CONTEXT'
      AND d.value#>>'{metadata,namespace}'=ANY(l.allowed_namespaces)
      AND d.value->>'kind' NOT IN ('Namespace','Secret')
    ON CONFLICT(stage_id,task_id) DO NOTHING;
    RETURN FOUND;
END $$;

CREATE FUNCTION migration_management.staging_writer_receipt(p_stage text,p_token text,p_task text,p_uid text,p_rv text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF p_uid IS NULL OR p_uid !~ '^[A-Za-z0-9._:-]{1,128}$'
       OR p_rv IS NULL OR p_rv !~ '^[0-9]{1,64}$' THEN RETURN false; END IF;
    PERFORM 1 FROM migration_management.target_staging_writer_registrations WHERE worker_login=session_user FOR SHARE;
    PERFORM 1 FROM migration_management.staging_execution_plans s JOIN migration_management.staging_writer_live l USING(stage_id)
      WHERE s.stage_id=p_stage AND s.lease_token=p_token AND l.worker_login=session_user
        AND s.status='RUNNING' AND s.lease_until>clock_timestamp() FOR UPDATE OF s;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE migration_management.staging_execution_receipts SET status='CREATED',object_uid=p_uid,
       resource_version=p_rv,confirmed_at=clock_timestamp()
       WHERE stage_id=p_stage AND task_id=p_task AND status='INTENT';
    RETURN FOUND;
END $$;

CREATE FUNCTION migration_management.staging_writer_complete(p_stage text,p_token text,p_report jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE expected integer; expected_claims jsonb;
BEGIN
    IF jsonb_typeof(p_report) IS DISTINCT FROM 'object' OR pg_column_size(p_report)>524288
       OR NOT COALESCE(p_report->>'status' IN ('HEALTHY','VERIFICATION_PENDING'),false)
       OR (p_report - ARRAY['status','observedAt','resources','controllerManagedClaims','healthScope',
                            'applicationFunctionalHealth','dataMigration','trafficCutover'])<>'{}'::jsonb
       OR p_report->>'healthScope' IS DISTINCT FROM 'CONTROLLER_READINESS_AND_PVC_BINDING'
       OR p_report->>'applicationFunctionalHealth' IS DISTINCT FROM 'NOT_TESTED'
       OR p_report->>'dataMigration' IS DISTINCT FROM 'NOT_PERFORMED'
       OR p_report->>'trafficCutover' IS DISTINCT FROM 'NOT_PERFORMED'
       OR jsonb_typeof(p_report->'resources') IS DISTINCT FROM 'array'
       OR jsonb_typeof(p_report->'controllerManagedClaims') IS DISTINCT FROM 'array'
       OR NOT COALESCE((p_report->>'observedAt')::timestamptz BETWEEN clock_timestamp()-interval '1 minute' AND clock_timestamp(),false)
       THEN RETURN false; END IF;
    PERFORM 1 FROM migration_management.target_staging_writer_registrations WHERE worker_login=session_user FOR SHARE;
    SELECT jsonb_array_length(p.prepared_plan->'tasks'),
           p.context#>'{sourcePreparation,targetPreview,report,controllerManagedClaims}' INTO expected,expected_claims
      FROM migration_management.staging_execution_plans s JOIN migration_management.staging_writer_live l USING(stage_id)
      JOIN migration_management.validation_plans p ON p.plan_id=s.admission_plan_id
      WHERE s.stage_id=p_stage AND s.lease_token=p_token AND l.worker_login=session_user
        AND s.status='RUNNING' AND s.lease_until>clock_timestamp() FOR UPDATE OF s;
    IF NOT FOUND OR expected<>(SELECT count(*) FROM migration_management.staging_execution_receipts
           WHERE stage_id=p_stage AND status='CREATED')
       OR jsonb_array_length(p_report->'resources')<>expected
       OR jsonb_typeof(expected_claims) IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_report->'controllerManagedClaims')<>jsonb_array_length(expected_claims)
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_report->'resources') x
            WHERE NOT COALESCE(x->>'status' IN ('READY','CONFIGURED','PENDING','INCONCLUSIVE'),false)
               OR NOT EXISTS (SELECT 1 FROM migration_management.staging_execution_receipts r
                    WHERE r.stage_id=p_stage AND r.identity=x-'status'))
       OR EXISTS (SELECT 1 FROM migration_management.staging_execution_receipts r WHERE r.stage_id=p_stage
            AND (SELECT count(*) FROM jsonb_array_elements(p_report->'resources') x
                 WHERE x-'status'=r.identity)<>1)
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_report->'controllerManagedClaims') x
            WHERE NOT COALESCE(x->>'status' IN ('READY','PENDING','INCONCLUSIVE'),false)
               OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(expected_claims) c WHERE x-'status'=c))
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected_claims) c
            WHERE (SELECT count(*) FROM jsonb_array_elements(p_report->'controllerManagedClaims') x
                   WHERE x-'status'=c)<>1)
       OR (p_report->>'status'='HEALTHY' AND (
            EXISTS(SELECT 1 FROM jsonb_array_elements(p_report->'resources') x WHERE
                CASE WHEN x->>'kind' IN ('Deployment','DaemonSet','StatefulSet','Job','PersistentVolumeClaim')
                THEN x->>'status'<>'READY' ELSE x->>'status'<>'CONFIGURED' END)
            OR EXISTS(SELECT 1 FROM jsonb_array_elements(p_report->'controllerManagedClaims') x WHERE x->>'status'<>'READY')))
       THEN RETURN false; END IF;
    UPDATE migration_management.staging_execution_plans SET
        status=CASE WHEN p_report->>'status'='HEALTHY' THEN 'STAGED' ELSE 'VERIFICATION_PENDING' END,
        runtime_report=p_report,lease_token=NULL,lease_until=NULL,version=version+1,updated_at=clock_timestamp()
        WHERE stage_id=p_stage;
    RETURN FOUND;
END $$;

CREATE FUNCTION migration_management.staging_writer_fail(p_stage text,p_token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_writer_registrations r
      JOIN migration_management.staging_execution_plans s ON s.target_cluster_id=r.target_cluster_id
        AND s.registration_digest=r.binding_digest
      WHERE r.worker_login=session_user AND s.stage_id=p_stage AND s.lease_token=p_token AND s.status='RUNNING'
      FOR UPDATE OF s;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM migration_management.retire_staging_execution(p_stage);
    RETURN true;
END $$;

-- API reads only bounded status, no leases, manifest or Secret values.
CREATE FUNCTION migration_management.read_staging_execution(p_migration text,p_plan text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT jsonb_build_object('stageId',s.stage_id,'admissionPlanId',s.admission_plan_id,'stageDigest',s.stage_digest,
        'preflightId',s.preflight_id,'version',s.version,'status',CASE
           WHEN s.status IN ('SUBMITTED','APPROVED','QUEUED') AND s.deadline<=clock_timestamp() THEN 'STALE'
           WHEN s.status='RUNNING' AND (s.deadline<=clock_timestamp() OR s.lease_until<=clock_timestamp()) THEN 'RECONCILIATION_REQUIRED'
           ELSE s.status END,
        'submittedBy',s.submitted_by,'approvedBy',s.approved_by,'expiresAt',s.deadline,
        'targetEvidenceReference',s.target_evidence_reference,
        'expectedResources',jsonb_array_length(p.prepared_plan->'tasks'),
        'receipts',COALESCE((SELECT jsonb_agg(jsonb_build_object('taskId',r.task_id,'resource',r.identity,
            'status',r.status,'uid',r.object_uid,'resourceVersion',r.resource_version) ORDER BY r.task_id)
            FROM migration_management.staging_execution_receipts r WHERE r.stage_id=s.stage_id),'[]'::jsonb),
        'runtimeReport',s.runtime_report)
    FROM migration_management.staging_execution_plans s
    JOIN migration_management.validation_plans p ON p.plan_id=s.admission_plan_id
    WHERE s.migration_id=p_migration AND s.admission_plan_id=p_plan
$$;

REVOKE ALL ON migration_management.staging_write_context_internal,migration_management.staging_writer_identity,
    migration_management.staging_writer_ready,migration_management.staging_writer_live FROM PUBLIC;
REVOKE ALL ON FUNCTION migration_management.retire_staging_execution(text),
    migration_management.staging_writer_guard_scope(text),
    migration_management.attest_staging_writer(text,bigint,text,name,text,text[],text),
    migration_management.disable_staging_writer(text,bigint),
    migration_management.submit_staging_execution(text,text,text,text,text),
    migration_management.change_staging_execution(text,text,bigint,text,text,text),
    migration_management.read_staging_execution(text,text),
    migration_management.staging_writer_claim(),migration_management.staging_writer_inputs(text,text),
    migration_management.staging_writer_intent(text,text,text,text),
    migration_management.staging_writer_receipt(text,text,text,text,text),
    migration_management.staging_writer_complete(text,text,jsonb),migration_management.staging_writer_fail(text,text)
    FROM PUBLIC;
DO $$ BEGIN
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
END $$;
COMMIT;
