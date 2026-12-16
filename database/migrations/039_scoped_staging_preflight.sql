BEGIN;

-- Separate read-only staging identity. Migration 038 and the dry-run worker
-- remain unchanged. Login creation and target-side IAM/RBAC are operator gates.
CREATE TABLE migration_management.target_staging_preflight_registrations (
    target_cluster_id varchar(50) PRIMARY KEY REFERENCES cluster_management.clusters,
    customer_id varchar(50) NOT NULL,
    environment_id varchar(50) NOT NULL,
    environment_approved_version bigint NOT NULL,
    revision bigint NOT NULL CHECK(revision>0),
    worker_login name NOT NULL UNIQUE,
    worker_role_arn text NOT NULL UNIQUE,
    cluster_arn text NOT NULL,
    allowed_namespaces text[] NOT NULL,
    allowed_repositories text[] NOT NULL,
    binding_digest char(64) NOT NULL CHECK(binding_digest ~ '^[a-f0-9]{64}$'),
    status text NOT NULL CHECK(status IN ('PENDING','ENABLED','DISABLED')),
    readiness_expires_at timestamptz,
    evidence_reference text,
    CHECK(status<>'ENABLED' OR (readiness_expires_at IS NOT NULL AND evidence_reference IS NOT NULL))
);
CREATE TABLE migration_management.staging_preflight_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target_cluster_id varchar(50) NOT NULL REFERENCES cluster_management.clusters,
    revision bigint NOT NULL,
    actor name NOT NULL,
    action text NOT NULL CHECK(action IN ('ENROLLED','ATTESTED','DISABLED')),
    evidence_reference text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE migration_management.staging_preflight_jobs (
    job_id varchar(40) PRIMARY KEY CHECK(job_id ~ '^PRE-[a-f0-9]{32}$'),
    plan_id varchar(40) NOT NULL REFERENCES migration_management.validation_plans,
    admission_job_id varchar(40) NOT NULL REFERENCES migration_management.validation_jobs,
    plan_digest char(64) NOT NULL CHECK(plan_digest ~ '^[a-f0-9]{64}$'),
    target_cluster_id varchar(50) NOT NULL REFERENCES cluster_management.clusters,
    registration_digest char(64) NOT NULL CHECK(registration_digest ~ '^[a-f0-9]{64}$'),
    status text NOT NULL CHECK(status IN ('QUEUED','RUNNING','COMPLETED','FAILED')),
    requested_by varchar(100) NOT NULL,
    deadline timestamptz NOT NULL,
    lease_token varchar(32),
    lease_until timestamptz,
    report jsonb,
    report_digest char(64),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(deadline>created_at),
    CHECK((status='RUNNING')=(lease_token IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK((status='COMPLETED')=(report IS NOT NULL AND report_digest IS NOT NULL))
);
CREATE UNIQUE INDEX staging_preflight_one_active
    ON migration_management.staging_preflight_jobs(plan_id) WHERE status IN ('QUEUED','RUNNING');
CREATE INDEX staging_preflight_lookup ON migration_management.staging_preflight_jobs(plan_id,created_at DESC);
REVOKE ALL ON migration_management.target_staging_preflight_registrations,
    migration_management.staging_preflight_audit,migration_management.staging_preflight_jobs FROM PUBLIC;

-- Same target and inventory predicates as migration 038, for completed plans.
CREATE VIEW migration_management.staging_preflight_context_internal AS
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
  AND (
      (r.source_revision::text = a.target_snapshot ->> 'sourceRevision'
       AND r.observed_at = (a.target_snapshot ->> 'observedAt')::timestamptz
       AND r.expires_at = (a.target_snapshot ->> 'expiresAt')::timestamptz)
      OR (p.context->>'executorRegistrationDigest' IS NOT NULL
          AND a.worker_evidence_hash IS NOT NULL
          AND r.source_revision > (a.target_snapshot->>'sourceRevision')::numeric
          AND r.observed_at > (a.target_snapshot->>'observedAt')::timestamptz
          AND r.observed_at <= clock_timestamp()
          AND (a.target_snapshot->>'expiresAt')::timestamptz > clock_timestamp()
          AND k.cluster_name=a.target_snapshot->>'clusterName'
          AND k.status=a.target_snapshot->>'clusterStatus'
          AND r.status=a.target_snapshot->>'inventoryStatus'
          AND a.worker_evidence_hash=migration_management.worker_inventory_hash(r.resources,r.metrics))
  );


CREATE FUNCTION migration_management.enroll_staging_preflight(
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

CREATE FUNCTION migration_management.attest_staging_preflight(
    p_target text,p_revision bigint,p_checks text[],p_reference text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF p_reference IS NULL OR p_reference !~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{2,199}$'
       OR cardinality(p_checks) IS DISTINCT FROM 3
       OR NOT (p_checks @> ARRAY['PRIVATE_ROUTING','GET_ONLY_NAMESPACE_RBAC','EXACT_REGISTRY_SCOPE']) THEN
        RAISE EXCEPTION 'STAGING_ATTESTATION_INCOMPLETE' USING ERRCODE='22023';
    END IF;
    UPDATE migration_management.target_staging_preflight_registrations
       SET status='ENABLED',readiness_expires_at=clock_timestamp()+interval '24 hours',evidence_reference=p_reference
     WHERE target_cluster_id=p_target AND revision=p_revision AND status IN ('PENDING','ENABLED');
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO migration_management.staging_preflight_audit(target_cluster_id,revision,actor,action,evidence_reference)
      VALUES(p_target,p_revision,session_user,'ATTESTED',p_reference);
    RETURN true;
END $$;

CREATE FUNCTION migration_management.disable_staging_preflight(p_target text,p_revision bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    UPDATE migration_management.target_staging_preflight_registrations
       SET status='DISABLED',readiness_expires_at=NULL
     WHERE target_cluster_id=p_target AND revision=p_revision AND status<>'DISABLED';
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE migration_management.staging_preflight_jobs
      SET status='FAILED',lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
      WHERE target_cluster_id=p_target AND status IN ('QUEUED','RUNNING');
    INSERT INTO migration_management.staging_preflight_audit(target_cluster_id,revision,actor,action)
      VALUES(p_target,p_revision,session_user,'DISABLED');
    RETURN true;
END $$;

-- Check separation continuously; a later change to admission identity or
-- database group membership also disables the staging boundary.
CREATE VIEW migration_management.staging_preflight_registrations_internal AS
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

CREATE VIEW migration_management.staging_preflight_eligible AS
SELECT p.plan_id,p.plan_digest,p.migration_id,j.job_id AS admission_job_id,
       a.worker_role_arn AS admission_role_arn,j.created_at AS admission_started_at,
       r.target_cluster_id,r.binding_digest,r.worker_login,
       LEAST(j.deadline,(v.target_snapshot->>'expiresAt')::timestamptz,
             (p.prepared_plan->>'validUntil')::timestamptz,r.readiness_expires_at) AS valid_until
FROM migration_management.validation_plans p
JOIN migration_management.validation_jobs j ON j.plan_id=p.plan_id AND j.plan_digest=p.plan_digest
    AND j.status='COMPLETED' AND j.deadline>clock_timestamp()
JOIN migration_management.staging_preflight_context_internal v ON v.plan_id=p.plan_id
JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
JOIN migration_management.staging_preflight_registrations_internal r
    ON r.target_cluster_id=p.context->>'targetClusterId' AND r.customer_id=p.context->>'customerId'
JOIN migration_management.target_validator_registrations a ON a.target_cluster_id=r.target_cluster_id
    AND a.customer_id=r.customer_id AND a.environment_id=r.environment_id
    AND a.environment_approved_version=r.environment_approved_version
    AND a.binding_digest=p.context->>'executorRegistrationDigest'
    AND a.binding_digest=p.prepared_plan->>'executorRegistrationDigest'
    AND a.status='ENABLED' AND a.readiness_expires_at>clock_timestamp()
WHERE p.approved_plan_digest=p.plan_digest AND p.status='COMPLETED'
    AND jsonb_typeof(i.task_inputs)='object' AND i.task_inputs<>'{}'::jsonb
    AND NOT EXISTS (SELECT 1 FROM jsonb_each(i.task_inputs) t
          WHERE NOT COALESCE(t.value#>>'{metadata,namespace}'=ANY(r.allowed_namespaces),false));

CREATE VIEW migration_management.staging_preflight_live_jobs AS
SELECT q.*,e.admission_role_arn,e.admission_started_at,e.worker_login
FROM migration_management.staging_preflight_jobs q
JOIN migration_management.staging_preflight_eligible e USING(plan_id,plan_digest,admission_job_id,target_cluster_id)
WHERE q.registration_digest=e.binding_digest AND q.deadline>clock_timestamp()
    AND e.valid_until>=q.deadline;

-- The existing API retrieves only the exact completed seal after authorizing
-- migration/customer access. Do not grant unrestricted task-input table reads.
CREATE FUNCTION migration_management.staging_completed_inputs(p_migration text,p_plan text,p_digest text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT i.task_inputs FROM migration_management.validation_plan_inputs i
    JOIN migration_management.validation_plans p USING(plan_id)
    WHERE p.migration_id=p_migration AND p.plan_id=p_plan AND p.plan_digest=p_digest
      AND p.status='COMPLETED' AND p.approved_plan_digest=p.plan_digest
$$;

CREATE FUNCTION migration_management.enqueue_staging_preflight(
    p_migration text,p_plan text,p_digest text,p_actor text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    ready record;
    queued_id text;
    expiry timestamptz;
BEGIN
    -- Serialize requests per sealed plan, including reclaim of expired work.
    PERFORM 1 FROM migration_management.validation_plans
     WHERE plan_id=p_plan AND migration_id=p_migration AND plan_digest=p_digest FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations r
      JOIN migration_management.validation_plans p ON p.context->>'targetClusterId'=r.target_cluster_id
     WHERE p.plan_id=p_plan FOR SHARE OF r;
    SELECT * INTO ready FROM migration_management.staging_preflight_eligible
     WHERE plan_id=p_plan AND migration_id=p_migration AND plan_digest=p_digest;
    IF NOT FOUND THEN RETURN NULL; END IF;
    expiry := LEAST(ready.valid_until,clock_timestamp()+interval '5 minutes');
    IF expiry<=clock_timestamp()+interval '20 seconds' THEN RETURN NULL; END IF;
    UPDATE migration_management.staging_preflight_jobs q SET status='FAILED',lease_token=NULL,lease_until=NULL,
        updated_at=clock_timestamp()
     WHERE q.plan_id=p_plan AND q.status IN ('QUEUED','RUNNING')
       AND (q.deadline<=clock_timestamp() OR (q.status='RUNNING' AND q.lease_until<=clock_timestamp())
            OR NOT EXISTS(SELECT 1 FROM migration_management.staging_preflight_live_jobs l WHERE l.job_id=q.job_id));
    SELECT job_id INTO queued_id FROM migration_management.staging_preflight_jobs
      WHERE plan_id=p_plan AND status IN ('QUEUED','RUNNING');
    IF FOUND THEN RETURN queued_id; END IF;
    queued_id := 'PRE-'||replace(gen_random_uuid()::text,'-','');
    INSERT INTO migration_management.staging_preflight_jobs
       (job_id,plan_id,admission_job_id,plan_digest,target_cluster_id,registration_digest,status,requested_by,deadline)
    VALUES(queued_id,p_plan,ready.admission_job_id,p_digest,ready.target_cluster_id,ready.binding_digest,'QUEUED',p_actor,expiry);
    RETURN queued_id;
END $$;

CREATE FUNCTION migration_management.staging_preflight_claim()
RETURNS TABLE(job_id varchar,lease_token varchar) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations
      WHERE worker_login=session_user FOR SHARE;
    UPDATE migration_management.staging_preflight_jobs q SET status='FAILED',lease_token=NULL,lease_until=NULL,
      updated_at=clock_timestamp()
      FROM migration_management.target_staging_preflight_registrations r
      WHERE r.worker_login=session_user AND r.target_cluster_id=q.target_cluster_id
        AND r.binding_digest=q.registration_digest AND q.status IN ('QUEUED','RUNNING')
        AND (q.deadline<=clock_timestamp() OR (q.status='RUNNING' AND q.lease_until<=clock_timestamp()));
    RETURN QUERY
    WITH candidate AS (
        SELECT q.job_id FROM migration_management.staging_preflight_jobs q
          JOIN migration_management.staging_preflight_live_jobs l USING(job_id)
         WHERE l.worker_login=session_user AND q.status='QUEUED'
         ORDER BY q.created_at,q.job_id FOR UPDATE OF q SKIP LOCKED LIMIT 1
    )
    UPDATE migration_management.staging_preflight_jobs q SET status='RUNNING',
       lease_token=replace(gen_random_uuid()::text,'-',''),lease_until=LEAST(q.deadline,clock_timestamp()+interval '2 minutes'),
       updated_at=clock_timestamp() FROM candidate c WHERE q.job_id=c.job_id
    RETURNING q.job_id,q.lease_token;
END $$;

CREATE FUNCTION migration_management.staging_preflight_inputs(p_job text,p_token text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations
      WHERE worker_login=session_user FOR SHARE;
    UPDATE migration_management.staging_preflight_jobs q
      SET lease_until=LEAST(q.deadline,clock_timestamp()+interval '2 minutes'),updated_at=clock_timestamp()
      FROM migration_management.staging_preflight_live_jobs l
     WHERE l.job_id=q.job_id AND l.worker_login=session_user AND q.job_id=p_job
       AND q.lease_token=p_token AND q.status='RUNNING' AND q.lease_until>clock_timestamp();
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN (
      SELECT jsonb_build_object(
        'plan',to_jsonb(p),'task_inputs',i.task_inputs,
        'migration',jsonb_build_object('migration_id',m.migration_id,'customer_id',m.customer_id,
          'version',m.version,'source_configuration',m.source_configuration,'target_configuration',m.target_configuration,
          'target_platform',m.target_platform,'planning_draft',m.planning_draft),
        'worker_context',to_jsonb(v),
        'registration',jsonb_build_object('target_cluster_id',r.target_cluster_id,
           'cluster_arn',r.cluster_arn,'worker_role_arn',r.worker_role_arn,
           'allowed_namespaces',r.allowed_namespaces,'allowed_repositories',r.allowed_repositories,
           'binding_digest',r.binding_digest),
        'artifact_records',COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'artifact_id',a.artifact_id,'status',a.status,'object_key',a.object_key,
            'object_version',a.object_version,'sha256',a.sha256,'size_bytes',a.size_bytes) ORDER BY a.artifact_id)
             FROM migration_management.workspace_artifacts a WHERE a.workspace_id=v.workspace_id),'[]'::jsonb),
        'admission_job_id',l.admission_job_id,'admission_role_arn',l.admission_role_arn,
        'admission_started_at',l.admission_started_at,
        'evidence',COALESCE((SELECT jsonb_agg(jsonb_build_object('evidence',e.evidence,'report',e.report)
              ORDER BY e.task_id) FROM migration_management.validation_job_evidence e
              WHERE e.job_id=l.admission_job_id),'[]'::jsonb),
        'deadline',l.deadline)
      FROM migration_management.staging_preflight_live_jobs l
      JOIN migration_management.validation_plans p USING(plan_id)
      JOIN migration_management.migrations m ON m.migration_id=p.migration_id
      JOIN migration_management.validation_plan_inputs i USING(plan_id)
      JOIN migration_management.staging_preflight_context_internal v USING(plan_id)
      JOIN migration_management.staging_preflight_registrations_internal r USING(target_cluster_id)
      WHERE l.job_id=p_job AND l.lease_token=p_token AND l.worker_login=session_user
        AND l.status='RUNNING' AND l.lease_until>clock_timestamp()
    );
END $$;

CREATE FUNCTION migration_management.staging_preflight_complete(p_job text,p_token text,p_report jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations
      WHERE worker_login=session_user FOR SHARE;
    IF jsonb_typeof(p_report) IS DISTINCT FROM 'object' OR pg_column_size(p_report)>1048576
       OR p_report->'executionReady' IS DISTINCT FROM 'false'::jsonb
       OR p_report->'admissionCurrent' IS DISTINCT FROM 'true'::jsonb
       OR p_report->>'status' IS DISTINCT FROM 'PREFLIGHT_OBSERVED_WITH_BLOCKERS'
       OR NOT COALESCE((p_report->>'observedAt')::timestamptz BETWEEN clock_timestamp()-interval '5 minutes'
           AND clock_timestamp(),false) THEN
        RAISE EXCEPTION 'STAGING_PREFLIGHT_REPORT_INVALID' USING ERRCODE='22023';
    END IF;
    UPDATE migration_management.staging_preflight_jobs q SET status='COMPLETED',
        lease_token=NULL,lease_until=NULL,report=p_report,
        report_digest=encode(sha256(convert_to(p_report::text,'UTF8')),'hex'),updated_at=clock_timestamp()
      FROM migration_management.staging_preflight_live_jobs l
     WHERE q.job_id=l.job_id AND l.worker_login=session_user AND q.job_id=p_job
       AND q.lease_token=p_token AND q.status='RUNNING' AND q.lease_until>clock_timestamp();
    RETURN FOUND;
END $$;

CREATE FUNCTION migration_management.staging_preflight_fail(p_job text,p_token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    UPDATE migration_management.staging_preflight_jobs q SET status='FAILED',
       lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
      FROM migration_management.target_staging_preflight_registrations r
     WHERE r.worker_login=session_user AND r.target_cluster_id=q.target_cluster_id
       AND r.binding_digest=q.registration_digest AND q.job_id=p_job AND q.lease_token=p_token
       AND q.status='RUNNING';
    RETURN FOUND;
END $$;

-- Only the API can read results, after customer/migration authorization. Old
-- observations remain historical, never eligible for new approval.
CREATE FUNCTION migration_management.read_staging_preflight(p_migration text,p_plan text,p_digest text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT jsonb_build_object('jobId',q.job_id,'status',CASE
        WHEN q.status='FAILED' THEN 'FAILED'
        WHEN l.job_id IS NULL OR (q.status='RUNNING' AND q.lease_until<=clock_timestamp()) THEN 'STALE'
        ELSE q.status END,
        'expiresAt',q.deadline,'report',CASE WHEN l.job_id IS NOT NULL AND q.status='COMPLETED'
          AND q.report_digest=encode(sha256(convert_to(q.report::text,'UTF8')),'hex') THEN q.report ELSE NULL END)
    FROM migration_management.staging_preflight_jobs q
    JOIN migration_management.validation_plans p USING(plan_id)
    LEFT JOIN migration_management.staging_preflight_live_jobs l USING(job_id)
    WHERE p.migration_id=p_migration AND p.plan_id=p_plan AND p.plan_digest=p_digest AND q.plan_digest=p_digest
    ORDER BY q.created_at DESC,q.job_id DESC LIMIT 1
$$;

REVOKE ALL ON migration_management.staging_preflight_context_internal,
    migration_management.staging_preflight_registrations_internal,migration_management.staging_preflight_eligible,
    migration_management.staging_preflight_live_jobs FROM PUBLIC;
REVOKE ALL ON FUNCTION
    migration_management.enroll_staging_preflight(text,bigint,name,text,text[],text[]),
    migration_management.attest_staging_preflight(text,bigint,text[],text),
    migration_management.disable_staging_preflight(text,bigint),
    migration_management.staging_completed_inputs(text,text,text),
    migration_management.enqueue_staging_preflight(text,text,text,text),
    migration_management.staging_preflight_claim(),
    migration_management.staging_preflight_inputs(text,text),
    migration_management.staging_preflight_complete(text,text,jsonb),
    migration_management.staging_preflight_fail(text,text),
    migration_management.read_staging_preflight(text,text,text) FROM PUBLIC;
DO $$ BEGIN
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
END $$;
COMMIT;
