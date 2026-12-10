BEGIN;

ALTER TABLE migration_management.target_validator_registrations
    ADD COLUMN worker_login name UNIQUE,
    ADD COLUMN cluster_arn text,
    ADD COLUMN worker_role_arn text,
    ADD COLUMN binding_digest text CHECK (binding_digest ~ '^[a-f0-9]{64}$'),
    ADD CONSTRAINT target_validator_worker_binding CHECK (
        (worker_login IS NULL AND cluster_arn IS NULL AND worker_role_arn IS NULL AND binding_digest IS NULL)
        OR (worker_login IS NOT NULL AND cluster_arn IS NOT NULL AND worker_role_arn IS NOT NULL AND binding_digest IS NOT NULL)
    );

CREATE TABLE migration_management.target_validator_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target_cluster_id varchar(50) NOT NULL REFERENCES cluster_management.clusters,
    revision bigint NOT NULL,
    actor name NOT NULL,
    action text NOT NULL CHECK (action IN ('ENROLLED', 'ATTESTED', 'READY', 'DISABLED')),
    evidence_reference text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON migration_management.target_validator_audit FROM PUBLIC;

-- A registration revocation or replacement terminates its outstanding jobs.
CREATE FUNCTION migration_management.retire_registered_validation_jobs(p_target text)
RETURNS void LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    WITH retired AS (
        UPDATE migration_management.validation_jobs j
           SET status='FAILED',lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
          FROM migration_management.validation_plans p
         WHERE j.plan_id=p.plan_id AND p.status='QUEUED' AND j.status IN ('QUEUED','RUNNING')
           AND p.context->>'targetClusterId'=p_target
           AND p.context->>'executorRegistrationDigest' IS NOT NULL
           AND j.plan_digest=p.plan_digest AND j.plan_digest=p.approved_plan_digest
        RETURNING j.plan_id
    )
    UPDATE migration_management.validation_plans p SET status='FAILED',version=version+1,updated_at=clock_timestamp()
      FROM retired r WHERE p.plan_id=r.plan_id
$$;
REVOKE ALL ON FUNCTION migration_management.retire_registered_validation_jobs(text) FROM PUBLIC;

CREATE FUNCTION migration_management.enroll_target_validator(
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

CREATE FUNCTION migration_management.attest_target_validator(
    p_target text, p_revision bigint, p_checks text[], p_reference text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_reference IS NULL OR p_reference !~ '^[A-Za-z0-9][A-Za-z0-9._:/-]{2,199}$'
       OR cardinality(p_checks) IS DISTINCT FROM 3
       OR NOT (p_checks @> ARRAY['PRIVATE_ROUTING','DRY_RUN_GUARD','NAMESPACE_RBAC']) THEN
        RAISE EXCEPTION 'VALIDATOR_ATTESTATION_INCOMPLETE' USING ERRCODE='22023';
    END IF;
    UPDATE migration_management.target_validator_registrations
       SET approved_at=clock_timestamp(), readiness_expires_at=clock_timestamp()+interval '24 hours',
           heartbeat_expires_at=NULL,status='PENDING'
     WHERE target_cluster_id=p_target AND revision=p_revision AND worker_login IS NOT NULL
       AND status IN ('PENDING','ENABLED');
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO migration_management.target_validator_audit(target_cluster_id,revision,actor,action,evidence_reference)
        VALUES(p_target,p_revision,session_user,'ATTESTED',p_reference);
    RETURN true;
END $$;

CREATE FUNCTION migration_management.disable_target_validator(p_target text, p_revision bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE migration_management.target_validator_registrations
       SET status='DISABLED',approved_at=NULL,readiness_expires_at=NULL,heartbeat_expires_at=NULL
     WHERE target_cluster_id=p_target AND revision=p_revision AND status <> 'DISABLED';
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO migration_management.target_validator_audit(target_cluster_id,revision,actor,action)
        VALUES(p_target,p_revision,session_user,'DISABLED');
    PERFORM migration_management.retire_registered_validation_jobs(p_target);
    RETURN true;
END $$;

-- This view is private to its owning definer functions. It cannot be queried by workers.
CREATE VIEW migration_management.scoped_validator_identity AS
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

CREATE FUNCTION migration_management.scoped_validator_registration()
RETURNS TABLE(target_cluster_id varchar, revision bigint, binding_digest text, cluster_arn text,
              worker_role_arn text, allowed_namespaces text[])
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT r.target_cluster_id,r.revision,r.binding_digest,r.cluster_arn,r.worker_role_arn,r.allowed_namespaces
    FROM migration_management.scoped_validator_identity r
$$;

CREATE FUNCTION migration_management.scoped_validator_heartbeat(p_revision bigint, p_binding text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    current_registration record;
BEGIN
    SELECT r.target_cluster_id,r.status INTO current_registration
    FROM migration_management.target_validator_registrations r
    JOIN migration_management.scoped_validator_identity i USING (target_cluster_id)
    WHERE r.revision=p_revision AND r.binding_digest=p_binding
    FOR UPDATE OF r;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE migration_management.target_validator_registrations
       SET status='ENABLED',
           heartbeat_expires_at=LEAST(readiness_expires_at,clock_timestamp()+interval '2 minutes')
     WHERE target_cluster_id=current_registration.target_cluster_id AND revision=p_revision
       AND status IN ('PENDING','ENABLED') AND readiness_expires_at>clock_timestamp();
    IF NOT FOUND THEN RETURN false; END IF;
    IF current_registration.status='PENDING' THEN
        INSERT INTO migration_management.target_validator_audit(target_cluster_id,revision,actor,action)
            VALUES(current_registration.target_cluster_id,p_revision,session_user,'READY');
    END IF;
    RETURN true;
END $$;

-- Old worker images keep their existing queries and can see only legacy plans.
ALTER VIEW migration_management.validation_worker_context RENAME TO validation_worker_context_internal;
CREATE VIEW migration_management.validation_worker_context AS
SELECT v.* FROM migration_management.validation_worker_context_internal v
JOIN migration_management.validation_plans p USING (plan_id)
WHERE p.context->>'executorRegistrationDigest' IS NULL;

ALTER TABLE migration_management.validation_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE migration_management.validation_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE migration_management.validation_plan_inputs ENABLE ROW LEVEL SECURITY;
ALTER TABLE migration_management.validation_job_evidence ENABLE ROW LEVEL SECURITY;

CREATE POLICY validation_plans_role_scope ON migration_management.validation_plans
USING (NOT COALESCE(pg_has_role(current_user,to_regrole('navigan_validator'),'MEMBER'),false)
       OR context->>'executorRegistrationDigest' IS NULL);
CREATE POLICY validation_jobs_role_scope ON migration_management.validation_jobs
USING (NOT COALESCE(pg_has_role(current_user,to_regrole('navigan_validator'),'MEMBER'),false)
       OR EXISTS (SELECT 1 FROM migration_management.validation_plans p
                  WHERE p.plan_id=validation_jobs.plan_id AND p.context->>'executorRegistrationDigest' IS NULL));
CREATE POLICY validation_inputs_role_scope ON migration_management.validation_plan_inputs
USING (NOT COALESCE(pg_has_role(current_user,to_regrole('navigan_validator'),'MEMBER'),false)
       OR EXISTS (SELECT 1 FROM migration_management.validation_plans p
                  WHERE p.plan_id=validation_plan_inputs.plan_id AND p.context->>'executorRegistrationDigest' IS NULL));
CREATE POLICY validation_evidence_role_scope ON migration_management.validation_job_evidence
USING (NOT COALESCE(pg_has_role(current_user,to_regrole('navigan_validator'),'MEMBER'),false)
       OR EXISTS (SELECT 1 FROM migration_management.validation_jobs j WHERE j.job_id=validation_job_evidence.job_id));

CREATE VIEW migration_management.scoped_validator_jobs AS
SELECT j.*
FROM migration_management.validation_jobs j
JOIN migration_management.validation_plans p ON p.plan_id=j.plan_id
JOIN migration_management.scoped_validator_identity r ON r.target_cluster_id=p.context->>'targetClusterId'
    AND r.binding_digest=p.context->>'executorRegistrationDigest'
    AND r.binding_digest=p.prepared_plan->>'executorRegistrationDigest'
    AND r.customer_id=p.context->>'customerId' AND r.adapter=p.target_platform
JOIN migration_management.validation_worker_context_internal v ON v.plan_id=p.plan_id
JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
WHERE r.status='ENABLED' AND r.heartbeat_expires_at>clock_timestamp()
    AND p.status='QUEUED' AND p.plan_digest=j.plan_digest AND p.approved_plan_digest=j.plan_digest
    AND j.deadline>clock_timestamp();

CREATE FUNCTION migration_management.scoped_validator_claim()
RETURNS SETOF migration_management.validation_jobs LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_validator_registrations
      WHERE worker_login=session_user FOR SHARE;
    RETURN QUERY
    WITH candidate AS (
        SELECT j.job_id FROM migration_management.validation_jobs j
        JOIN migration_management.scoped_validator_jobs scoped USING (job_id)
        WHERE j.status='QUEUED' ORDER BY j.created_at,j.job_id
        FOR UPDATE OF j SKIP LOCKED LIMIT 1
    )
    UPDATE migration_management.validation_jobs j
       SET status='RUNNING',lease_token=replace(gen_random_uuid()::text,'-',''),
           lease_until=LEAST(j.deadline,clock_timestamp()+interval '2 minutes'),
           updated_at=clock_timestamp()
      FROM candidate c WHERE j.job_id=c.job_id RETURNING j.*;
END $$;

CREATE FUNCTION migration_management.scoped_validator_inputs(p_job text,p_token text,p_renew boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    live_plan text;
BEGIN
    PERFORM 1 FROM migration_management.target_validator_registrations
      WHERE worker_login=session_user FOR SHARE;
    IF p_renew THEN
        UPDATE migration_management.validation_jobs j
           SET lease_until=LEAST(j.deadline,clock_timestamp()+interval '2 minutes'),updated_at=clock_timestamp()
          FROM migration_management.scoped_validator_jobs scoped
         WHERE scoped.job_id=j.job_id AND j.job_id=p_job AND j.lease_token=p_token
           AND j.status='RUNNING' AND j.lease_until>clock_timestamp()
        RETURNING j.plan_id INTO live_plan;
    ELSE
        SELECT plan_id INTO live_plan FROM migration_management.scoped_validator_jobs
          WHERE job_id=p_job AND lease_token=p_token AND status='RUNNING' AND lease_until>clock_timestamp();
    END IF;
    IF live_plan IS NULL THEN RETURN NULL; END IF;
    RETURN (
        SELECT jsonb_build_object(
          'context',p.context,'prepared_plan',p.prepared_plan,'task_inputs',i.task_inputs,
          'worker_context',to_jsonb(v),
          'artifact_records',COALESCE((SELECT jsonb_agg(jsonb_build_object(
              'artifact_id',a.artifact_id,'status',a.status,'object_key',a.object_key,
              'object_version',a.object_version,'sha256',a.sha256,'size_bytes',a.size_bytes))
              FROM migration_management.workspace_artifacts a WHERE a.workspace_id=v.workspace_id),'[]'::jsonb)
        )
        FROM migration_management.scoped_validator_jobs j
        JOIN migration_management.validation_plans p ON p.plan_id=j.plan_id
        JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
        JOIN migration_management.validation_worker_context_internal v ON v.plan_id=p.plan_id
        WHERE j.job_id=p_job AND j.lease_token=p_token AND j.plan_id=live_plan
          AND j.status='RUNNING' AND j.lease_until>clock_timestamp()
    );
END $$;

CREATE FUNCTION migration_management.scoped_validator_complete(p_job text,p_token text,p_results jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    approved record;
    item_count integer;
BEGIN
    PERFORM 1 FROM migration_management.target_validator_registrations
      WHERE worker_login=session_user FOR SHARE;
    SELECT p.plan_id,p.plan_digest,p.prepared_plan,p.context,j.deadline,i.task_inputs
      INTO approved
      FROM migration_management.scoped_validator_jobs scoped
      JOIN migration_management.validation_jobs j ON j.job_id=scoped.job_id
      JOIN migration_management.validation_plans p ON p.plan_id=j.plan_id
      JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
     WHERE j.job_id=p_job AND j.lease_token=p_token AND j.status='RUNNING'
       AND j.lease_until>clock_timestamp()
     FOR UPDATE OF p,j;
    IF NOT FOUND THEN RETURN false; END IF;
    IF jsonb_typeof(p_results) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'VALIDATOR_RESULTS_INVALID' USING ERRCODE='22023';
    END IF;
    item_count := jsonb_array_length(p_results);
    IF item_count NOT BETWEEN 1 AND 2000 OR item_count <> jsonb_array_length(approved.prepared_plan->'tasks')
       OR (SELECT count(DISTINCT x->'evidence'->>'taskId') FROM jsonb_array_elements(p_results) x) <> item_count
       OR EXISTS (
           SELECT 1 FROM jsonb_array_elements(p_results) x
           WHERE jsonb_typeof(x->'evidence') IS DISTINCT FROM 'object'
             OR jsonb_typeof(x->'report') IS DISTINCT FROM 'object'
             OR x->'evidence'->>'runId' IS DISTINCT FROM p_job
             OR x->'evidence'->>'planId' IS DISTINCT FROM approved.plan_id
             OR x->'evidence'->>'planDigest' IS DISTINCT FROM approved.plan_digest
             OR x->'evidence'->>'targetClusterId' IS DISTINCT FROM approved.context->>'targetClusterId'
             OR x->'evidence'->>'targetIdentityDigest' IS DISTINCT FROM approved.prepared_plan#>>'{binding,targetIdentityDigest}'
             OR x->'evidence'->>'validationMode' IS DISTINCT FROM 'TARGET_CONTEXT'
             OR x->'report'->>'mode' IS DISTINCT FROM 'TARGET_CONTEXT'
             OR x->'report'->>'check' IS DISTINCT FROM 'DRY_RUN_CREATE'
             OR NOT COALESCE((x->'evidence'->>'observedAt')::timestamptz <= clock_timestamp()
                    AND (x->'evidence'->>'expiresAt')::timestamptz > clock_timestamp()
                    AND (x->'evidence'->>'expiresAt')::timestamptz <= approved.deadline,false)
             OR pg_column_size(x)>8192
             OR x->'report'->'resource' IS DISTINCT FROM jsonb_build_object(
                 'apiVersion', approved.task_inputs->(x->'evidence'->>'taskId')->>'apiVersion',
                 'kind', approved.task_inputs->(x->'evidence'->>'taskId')->>'kind',
                 'namespace', approved.task_inputs->(x->'evidence'->>'taskId')#>>'{metadata,namespace}',
                 'name', approved.task_inputs->(x->'evidence'->>'taskId')#>>'{metadata,name}'
             )
             OR x->'report'->>'outcome' IS DISTINCT FROM x->'evidence'->>'outcome'
             OR COALESCE(x->'evidence'->>'outcome','') NOT IN ('PASSED','REMEDIATION_REQUIRED')
             OR NOT EXISTS (
                 SELECT 1 FROM jsonb_array_elements(approved.prepared_plan->'tasks') t
                 WHERE t->>'taskId'=x->'evidence'->>'taskId'
                   AND t->>'inputDigest'=x->'evidence'->>'inputDigest'
                   AND t->>'inputDigest'=x->'report'->>'inputDigest'
                   AND t->>'capability'='KUBERNETES_ADMISSION'
                   AND x->'evidence'->>'capability'='KUBERNETES_ADMISSION'
             )
             OR NOT EXISTS (
                 SELECT 1 FROM migration_management.scoped_validator_identity r
                 WHERE x->'evidence'->>'executorId' =
                    'EXEC-' || left(encode(sha256(convert_to(to_json(r.worker_role_arn)::text,'UTF8')),'hex'),32)
             )
       ) THEN
        RAISE EXCEPTION 'VALIDATOR_RESULTS_INVALID' USING ERRCODE='22023';
    END IF;
    INSERT INTO migration_management.validation_job_evidence (job_id,task_id,evidence,report)
        SELECT p_job,x->'evidence'->>'taskId',x->'evidence',x->'report'
          FROM jsonb_array_elements(p_results) x;
    UPDATE migration_management.validation_jobs j SET status='COMPLETED',lease_token=NULL,lease_until=NULL,
          updated_at=clock_timestamp()
     WHERE j.job_id=p_job AND j.lease_until>clock_timestamp() AND j.deadline>clock_timestamp()
       AND EXISTS (SELECT 1 FROM migration_management.scoped_validator_jobs scoped WHERE scoped.job_id=p_job);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATOR_LEASE_EXPIRED' USING ERRCODE='40001';
    END IF;
    UPDATE migration_management.validation_plans SET status='COMPLETED',version=version+1,updated_at=clock_timestamp()
     WHERE plan_id=approved.plan_id;
    RETURN true;
END $$;

-- An unready worker may close only its own failed lease or its own expired work.
CREATE FUNCTION migration_management.scoped_validator_fail(p_job text DEFAULT NULL,p_token text DEFAULT NULL)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    WITH failed AS (
        UPDATE migration_management.validation_jobs j
           SET status='FAILED',lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
          FROM migration_management.validation_plans p,migration_management.target_validator_registrations r
         WHERE r.worker_login=session_user AND r.target_cluster_id=p.context->>'targetClusterId'
           AND r.customer_id=p.context->>'customerId' AND r.adapter=p.target_platform
           AND j.plan_id=p.plan_id AND p.status='QUEUED' AND p.context->>'executorRegistrationDigest' IS NOT NULL
           AND p.plan_digest=j.plan_digest AND p.approved_plan_digest=j.plan_digest
           AND (
              (p_job IS NOT NULL AND j.job_id=p_job AND j.lease_token=p_token AND j.status='RUNNING')
              OR (p_job IS NULL AND ((j.status='QUEUED' AND j.deadline<=clock_timestamp())
                                  OR (j.status='RUNNING' AND j.lease_until<=clock_timestamp())))
           )
        RETURNING j.plan_id
    )
    UPDATE migration_management.validation_plans p SET status='FAILED',version=version+1,updated_at=clock_timestamp()
      FROM failed f WHERE p.plan_id=f.plan_id
$$;

-- Hold the registration through the Migration API's existing enqueue transaction.
CREATE FUNCTION migration_management.lock_registered_validation_dispatch(p_plan text,p_binding text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM 1
      FROM migration_management.target_validator_registrations r
      JOIN migration_management.validation_plans p ON p.context->>'targetClusterId'=r.target_cluster_id
         AND p.context->>'customerId'=r.customer_id AND p.target_platform=r.adapter
      JOIN cluster_management.clusters c ON c.cluster_id=r.target_cluster_id AND c.customer_id=r.customer_id
         AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
         AND c.platform=r.adapter AND c.status='ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'
      JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
     WHERE p.plan_id=p_plan AND p.status='APPROVED' AND p.plan_digest=p.approved_plan_digest
       AND r.status='ENABLED' AND r.worker_login IS NOT NULL AND r.binding_digest=p_binding
       AND p.context->>'executorRegistrationDigest'=p_binding
       AND p.prepared_plan->>'executorRegistrationDigest'=p_binding
       AND r.approved_at<=clock_timestamp() AND r.readiness_expires_at>clock_timestamp()
       AND r.heartbeat_expires_at>clock_timestamp()
     FOR SHARE OF r;
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION migration_management.lock_registered_validation_dispatch(text,text) FROM PUBLIC;

REVOKE ALL ON migration_management.validation_worker_context_internal,
    migration_management.scoped_validator_identity,migration_management.scoped_validator_jobs FROM PUBLIC;
REVOKE ALL ON FUNCTION migration_management.enroll_target_validator(text,bigint,name,text,text[]),
    migration_management.attest_target_validator(text,bigint,text[],text),
    migration_management.disable_target_validator(text,bigint),
    migration_management.scoped_validator_registration(),
    migration_management.scoped_validator_heartbeat(bigint,text),
    migration_management.scoped_validator_claim(),
    migration_management.scoped_validator_inputs(text,text,boolean),
    migration_management.scoped_validator_complete(text,text,jsonb),
    migration_management.scoped_validator_fail(text,text) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_api') THEN
        GRANT EXECUTE ON FUNCTION migration_management.lock_registered_validation_dispatch(text,text) TO navigan_api;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_validator') THEN
        REVOKE SELECT ON migration_management.validation_worker_context_internal FROM navigan_validator;
        GRANT SELECT ON migration_management.validation_worker_context TO navigan_validator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_validator_operator') THEN
        GRANT USAGE ON SCHEMA migration_management TO navigan_validator_operator;
        GRANT EXECUTE ON FUNCTION migration_management.enroll_target_validator(text,bigint,name,text,text[]),
            migration_management.attest_target_validator(text,bigint,text[],text),
            migration_management.disable_target_validator(text,bigint) TO navigan_validator_operator;
        GRANT SELECT ON migration_management.target_validator_audit TO navigan_validator_operator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_scoped_validator') THEN
        GRANT USAGE ON SCHEMA migration_management TO navigan_scoped_validator;
        GRANT EXECUTE ON FUNCTION migration_management.scoped_validator_registration(),
            migration_management.scoped_validator_heartbeat(bigint,text),migration_management.scoped_validator_claim(),
            migration_management.scoped_validator_inputs(text,text,boolean),
            migration_management.scoped_validator_complete(text,text,jsonb),
            migration_management.scoped_validator_fail(text,text) TO navigan_scoped_validator;
    END IF;
END $$;

COMMIT;
