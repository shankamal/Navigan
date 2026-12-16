BEGIN;
-- Observe historic, fully confirmed creates after the write lease has ended.
-- No function in this migration modifies execution plans, receipts or writer access.
CREATE TABLE migration_management.staging_verification_heartbeats (
    target_cluster_id varchar(50) PRIMARY KEY REFERENCES cluster_management.clusters,
    registration_digest char(64) NOT NULL,
    observed_at timestamptz NOT NULL
);
CREATE TABLE migration_management.staging_verification_jobs (
    job_id varchar(40) PRIMARY KEY CHECK(job_id ~ '^VRF-[a-f0-9]{32}$'),
    stage_id varchar(40) NOT NULL REFERENCES migration_management.staging_execution_plans,
    stage_digest char(64) NOT NULL,
    target_cluster_id varchar(50) NOT NULL REFERENCES cluster_management.clusters,
    registration_digest char(64) NOT NULL,
    requested_by varchar(100) NOT NULL,
    status text NOT NULL CHECK(status IN ('QUEUED','RUNNING','PASSED','FAILED')),
    deadline timestamptz NOT NULL,
    lease_token varchar(32),
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(deadline>created_at),
    CHECK((status='RUNNING')=(lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE UNIQUE INDEX staging_verification_one_active
    ON migration_management.staging_verification_jobs(stage_id) WHERE status IN ('QUEUED','RUNNING');
CREATE INDEX staging_verification_lookup ON migration_management.staging_verification_jobs(stage_id,created_at DESC);
CREATE TABLE migration_management.staging_verification_evidence (
    job_id varchar(40) PRIMARY KEY REFERENCES migration_management.staging_verification_jobs,
    report jsonb NOT NULL,
    report_digest char(64) NOT NULL,
    observed_at timestamptz NOT NULL,
    worker_role_arn text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON migration_management.staging_verification_heartbeats,
    migration_management.staging_verification_jobs,migration_management.staging_verification_evidence FROM PUBLIC;

-- This is deliberately not staging_write_context_internal: the historic
-- plan is sealed and the original admission/preflight deadlines are expired.
CREATE VIEW migration_management.staging_verification_eligible AS
SELECT s.stage_id,s.stage_digest,s.migration_id,s.admission_plan_id,s.target_cluster_id,
       r.worker_login,r.worker_role_arn,r.cluster_arn,r.allowed_namespaces,
       r.binding_digest AS registration_digest,r.readiness_expires_at
FROM migration_management.staging_execution_plans s
JOIN migration_management.validation_plans p ON p.plan_id=s.admission_plan_id
    AND p.migration_id=s.migration_id AND p.plan_digest=s.admission_digest
    AND p.approved_plan_digest=p.plan_digest AND p.status='COMPLETED'
JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
JOIN migration_management.migrations m ON m.migration_id=s.migration_id
    AND m.customer_id=p.context->>'customerId' AND m.target_configuration->>'clusterId'=s.target_cluster_id
    AND m.target_platform='EKS'
JOIN migration_management.staging_preflight_registrations_internal r ON r.target_cluster_id=s.target_cluster_id
    AND r.customer_id=m.customer_id
JOIN pg_roles u ON u.rolname=r.worker_login
JOIN migration_management.target_staging_writer_registrations w ON w.target_cluster_id=s.target_cluster_id
    AND w.binding_digest=s.registration_digest AND w.admission_plan_id=p.plan_id
    AND w.admission_digest=p.plan_digest AND w.status='DISABLED'
    AND w.customer_id=m.customer_id AND w.environment_id=r.environment_id
    AND w.environment_approved_version=r.environment_approved_version AND w.cluster_arn=r.cluster_arn
JOIN migration_management.staging_preflight_jobs q ON q.job_id=s.preflight_id AND q.plan_id=p.plan_id
    AND q.target_cluster_id=s.target_cluster_id AND q.plan_digest=s.admission_digest
    AND q.status='COMPLETED' AND q.report_digest=s.preflight_report_digest
    AND q.report_digest=encode(sha256(convert_to(q.report::text,'UTF8')),'hex')
WHERE s.status='VERIFICATION_PENDING' AND s.deadline<=clock_timestamp()
    AND s.lease_token IS NULL AND s.lease_until IS NULL
    AND s.approved_digest=s.stage_digest AND s.approved_by<>s.submitted_by
    AND s.queued_by IS NOT NULL AND s.queued_by<>s.approved_by
    AND p.context->>'targetClusterId'=s.target_cluster_id AND p.target_platform='EKS'
    AND p.prepared_plan#>>'{binding,environmentId}'=r.environment_id
    AND NOT EXISTS(SELECT 1 FROM migration_management.migration_audit_log a
        WHERE a.migration_id=m.migration_id AND a.action='MIGRATION_DELETED')
    AND NOT EXISTS(SELECT 1 FROM migration_management.staging_execution_plans a
        WHERE a.target_cluster_id=s.target_cluster_id AND a.status IN ('SUBMITTED','APPROVED','QUEUED','RUNNING'))
    AND NOT EXISTS(SELECT 1 FROM migration_management.target_staging_writer_registrations a
        WHERE a.worker_login=r.worker_login OR a.worker_role_arn=r.worker_role_arn)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_scoped_staging_writer'),'MEMBER'),false)
    AND NOT COALESCE(pg_has_role(u.oid,to_regrole('navigan_staging_writer_operator'),'MEMBER'),false)
    AND NOT has_function_privilege(u.oid,'migration_management.staging_writer_claim()','EXECUTE')
    AND NOT has_function_privilege(u.oid,'migration_management.staging_writer_inputs(text,text)','EXECUTE')
    AND NOT has_function_privilege(u.oid,'migration_management.staging_writer_intent(text,text,text,text)','EXECUTE')
    AND NOT has_function_privilege(u.oid,'migration_management.staging_writer_receipt(text,text,text,text,text)','EXECUTE')
    AND NOT has_function_privilege(u.oid,'migration_management.staging_writer_complete(text,text,jsonb)','EXECUTE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_plans','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_execution_receipts','INSERT')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_verification_jobs','UPDATE')
    AND NOT has_any_column_privilege(u.oid,'migration_management.staging_verification_evidence','INSERT')
    AND jsonb_array_length(p.prepared_plan->'tasks') BETWEEN 1 AND 2000
    AND (SELECT count(*) FROM migration_management.staging_execution_receipts x WHERE x.stage_id=s.stage_id)
         =jsonb_array_length(p.prepared_plan->'tasks')
    AND (SELECT count(DISTINCT x.object_uid) FROM migration_management.staging_execution_receipts x WHERE x.stage_id=s.stage_id)
         =jsonb_array_length(p.prepared_plan->'tasks')
    AND NOT EXISTS(
        SELECT 1 FROM jsonb_array_elements(p.prepared_plan->'tasks') t
        WHERE NOT EXISTS(SELECT 1 FROM migration_management.staging_execution_receipts x
            WHERE x.stage_id=s.stage_id AND x.task_id=t->>'taskId' AND x.input_digest=t->>'inputDigest'
                AND x.status='CREATED' AND x.confirmed_at>=x.created_at AND x.confirmed_at<s.deadline
                AND x.object_uid ~ '^[A-Za-z0-9._:-]{1,128}$'
                AND x.resource_version ~ '^[0-9]{1,64}$'
                AND x.identity=jsonb_build_object(
                    'apiVersion',(i.task_inputs->x.task_id)->>'apiVersion','kind',(i.task_inputs->x.task_id)->>'kind',
                    'namespace',(i.task_inputs->x.task_id)#>>'{metadata,namespace}',
                    'name',(i.task_inputs->x.task_id)#>>'{metadata,name}')
                AND x.identity->>'namespace'=ANY(r.allowed_namespaces)
                AND x.identity->>'kind' NOT IN ('Secret','Namespace')))
    AND (SELECT count(DISTINCT t->>'taskId') FROM jsonb_array_elements(p.prepared_plan->'tasks') t)
         =jsonb_array_length(p.prepared_plan->'tasks');

CREATE VIEW migration_management.staging_verification_live AS
SELECT j.*,e.worker_login,e.worker_role_arn,e.cluster_arn,e.allowed_namespaces
FROM migration_management.staging_verification_jobs j
JOIN migration_management.staging_verification_eligible e USING(stage_id,target_cluster_id,stage_digest,registration_digest)
WHERE j.status IN ('QUEUED','RUNNING') AND j.deadline>clock_timestamp()
    AND e.readiness_expires_at>=j.deadline;

CREATE FUNCTION migration_management.enqueue_staging_verification(
    p_migration text,p_plan text,p_stage_digest text,p_version bigint,p_actor text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE eligible record; existing text; expiry timestamptz;
BEGIN
    PERFORM 1 FROM migration_management.staging_execution_plans
        WHERE migration_id=p_migration AND admission_plan_id=p_plan AND stage_digest=p_stage_digest
          AND version=p_version FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT e.* INTO eligible FROM migration_management.staging_verification_eligible e
      JOIN migration_management.staging_verification_heartbeats h
        ON h.target_cluster_id=e.target_cluster_id AND h.registration_digest=e.registration_digest
      WHERE e.migration_id=p_migration AND e.admission_plan_id=p_plan AND e.stage_digest=p_stage_digest
        AND h.observed_at>clock_timestamp()-interval '90 seconds';
    IF NOT FOUND THEN RETURN NULL; END IF;
    expiry:=LEAST(eligible.readiness_expires_at,clock_timestamp()+interval '5 minutes');
    IF expiry<=clock_timestamp()+interval '20 seconds' THEN RETURN NULL; END IF;
    UPDATE migration_management.staging_verification_jobs j
      SET status='FAILED',lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
      WHERE j.stage_id=eligible.stage_id AND j.status IN ('QUEUED','RUNNING')
        AND (j.deadline<=clock_timestamp() OR (j.status='RUNNING' AND j.lease_until<=clock_timestamp())
             OR NOT EXISTS(SELECT 1 FROM migration_management.staging_verification_live l WHERE l.job_id=j.job_id));
    SELECT job_id INTO existing FROM migration_management.staging_verification_jobs
      WHERE stage_id=eligible.stage_id AND status IN ('QUEUED','RUNNING');
    IF FOUND THEN RETURN existing; END IF;
    existing:='VRF-'||replace(gen_random_uuid()::text,'-','');
    INSERT INTO migration_management.staging_verification_jobs
      (job_id,stage_id,stage_digest,target_cluster_id,registration_digest,requested_by,status,deadline)
    VALUES(existing,eligible.stage_id,eligible.stage_digest,eligible.target_cluster_id,
      eligible.registration_digest,p_actor,'QUEUED',expiry);
    RETURN existing;
END $$;

CREATE FUNCTION migration_management.staging_verification_claim()
RETURNS TABLE(job_id varchar,lease_token varchar) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations WHERE worker_login=session_user FOR SHARE;
    INSERT INTO migration_management.staging_verification_heartbeats(target_cluster_id,registration_digest,observed_at)
      SELECT target_cluster_id,binding_digest,clock_timestamp()
      FROM migration_management.staging_preflight_registrations_internal WHERE worker_login=session_user
      ON CONFLICT(target_cluster_id) DO UPDATE SET registration_digest=EXCLUDED.registration_digest,observed_at=EXCLUDED.observed_at;
    UPDATE migration_management.staging_verification_jobs j
      SET status='FAILED',lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
      FROM migration_management.target_staging_preflight_registrations r
      WHERE r.worker_login=session_user AND r.target_cluster_id=j.target_cluster_id AND j.status IN ('QUEUED','RUNNING')
        AND (j.deadline<=clock_timestamp() OR (j.status='RUNNING' AND j.lease_until<=clock_timestamp()));
    RETURN QUERY WITH candidate AS (
      SELECT j.job_id FROM migration_management.staging_verification_jobs j
        JOIN migration_management.staging_verification_live l USING(job_id)
        WHERE l.worker_login=session_user AND j.status='QUEUED'
        ORDER BY j.created_at,j.job_id FOR UPDATE OF j SKIP LOCKED LIMIT 1
    )
    UPDATE migration_management.staging_verification_jobs j SET status='RUNNING',
      lease_token=replace(gen_random_uuid()::text,'-',''),lease_until=LEAST(j.deadline,clock_timestamp()+interval '2 minutes'),
      updated_at=clock_timestamp()
      FROM candidate c WHERE j.job_id=c.job_id RETURNING j.job_id,j.lease_token;
END $$;

CREATE FUNCTION migration_management.staging_verification_inputs(p_job text,p_token text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations WHERE worker_login=session_user FOR SHARE;
    UPDATE migration_management.staging_verification_jobs j
      SET lease_until=LEAST(j.deadline,clock_timestamp()+interval '2 minutes'),updated_at=clock_timestamp()
      FROM migration_management.staging_verification_live l
      WHERE l.job_id=j.job_id AND l.worker_login=session_user AND j.job_id=p_job
        AND j.lease_token=p_token AND j.status='RUNNING' AND j.lease_until>clock_timestamp();
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN (SELECT jsonb_build_object(
      'plan',to_jsonb(p),'task_inputs',i.task_inputs,'stage_id',s.stage_id,
      'stage_digest',s.stage_digest,'original_deadline',s.deadline,'deadline',l.deadline,
      'registration',jsonb_build_object('target_cluster_id',l.target_cluster_id,'cluster_arn',l.cluster_arn,
        'worker_role_arn',l.worker_role_arn,'allowed_namespaces',l.allowed_namespaces,'binding_digest',l.registration_digest),
      'receipts',(SELECT jsonb_agg(jsonb_build_object('task_id',x.task_id,'input_digest',x.input_digest,
        'identity',x.identity,'object_uid',x.object_uid,'confirmed_at',x.confirmed_at,'status',x.status) ORDER BY x.task_id)
         FROM migration_management.staging_execution_receipts x WHERE x.stage_id=s.stage_id))
      FROM migration_management.staging_verification_live l
      JOIN migration_management.staging_execution_plans s USING(stage_id)
      JOIN migration_management.validation_plans p ON p.plan_id=s.admission_plan_id
      JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
      WHERE l.job_id=p_job AND l.lease_token=p_token AND l.worker_login=session_user
        AND l.status='RUNNING' AND l.lease_until>clock_timestamp());
END $$;

CREATE FUNCTION migration_management.staging_verification_complete(p_job text,p_token text,p_report jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE bound record; claims jsonb; healthy boolean;
BEGIN
    IF jsonb_typeof(p_report) IS DISTINCT FROM 'object' OR pg_column_size(p_report)>524288
       OR (p_report-ARRAY['status','observedAt','resources','controllerManagedClaims','healthScope',
                          'applicationFunctionalHealth','dataMigration','trafficCutover'])<>'{}'::jsonb
       OR p_report->>'healthScope' IS DISTINCT FROM 'CONTROLLER_READINESS_AND_PVC_BINDING'
       OR p_report->>'applicationFunctionalHealth' IS DISTINCT FROM 'NOT_TESTED'
       OR p_report->>'dataMigration' IS DISTINCT FROM 'NOT_PERFORMED'
       OR p_report->>'trafficCutover' IS DISTINCT FROM 'NOT_PERFORMED'
       OR jsonb_typeof(p_report->'resources') IS DISTINCT FROM 'array'
       OR jsonb_typeof(p_report->'controllerManagedClaims') IS DISTINCT FROM 'array'
       OR NOT COALESCE((p_report->>'observedAt')::timestamptz BETWEEN clock_timestamp()-interval '1 minute' AND clock_timestamp(),false)
    THEN RETURN false; END IF;
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations WHERE worker_login=session_user FOR SHARE;
    SELECT l.* INTO bound FROM migration_management.staging_verification_jobs j
      JOIN migration_management.staging_verification_live l USING(job_id)
      WHERE j.job_id=p_job AND j.lease_token=p_token AND l.worker_login=session_user
        AND j.status='RUNNING' AND j.lease_until>clock_timestamp() FOR UPDATE OF j;
    IF NOT FOUND THEN RETURN false; END IF;
    SELECT p.context#>'{sourcePreparation,targetPreview,report,controllerManagedClaims}' INTO claims
      FROM migration_management.staging_execution_plans s
      JOIN migration_management.validation_plans p ON p.plan_id=s.admission_plan_id WHERE s.stage_id=bound.stage_id;
    IF jsonb_typeof(claims) IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_report->'resources')<>(SELECT count(*) FROM migration_management.staging_execution_receipts WHERE stage_id=bound.stage_id)
       OR jsonb_array_length(p_report->'controllerManagedClaims')<>jsonb_array_length(claims)
       OR EXISTS(SELECT 1 FROM jsonb_array_elements(p_report->'resources') x
            WHERE NOT COALESCE(x->>'status' IN ('READY','CONFIGURED','PENDING','INCONCLUSIVE','MISSING','ACCESS_DENIED','IDENTITY_MISMATCH'),false)
              OR NOT EXISTS(SELECT 1 FROM migration_management.staging_execution_receipts r
                WHERE r.stage_id=bound.stage_id AND r.identity=x-'status'))
       OR EXISTS(SELECT 1 FROM migration_management.staging_execution_receipts r WHERE r.stage_id=bound.stage_id
            AND (SELECT count(*) FROM jsonb_array_elements(p_report->'resources') x WHERE x-'status'=r.identity)<>1)
       OR EXISTS(SELECT 1 FROM jsonb_array_elements(p_report->'controllerManagedClaims') x
            WHERE NOT COALESCE(x->>'status' IN ('READY','PENDING','INCONCLUSIVE'),false)
              OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(claims) c WHERE x-'status'=c))
       OR EXISTS(SELECT 1 FROM jsonb_array_elements(claims) c
            WHERE (SELECT count(*) FROM jsonb_array_elements(p_report->'controllerManagedClaims') x WHERE x-'status'=c)<>1)
    THEN RETURN false; END IF;
    healthy:= NOT EXISTS(SELECT 1 FROM jsonb_array_elements(p_report->'resources') x WHERE
        CASE WHEN x->>'kind' IN ('Deployment','DaemonSet','StatefulSet','Job','PersistentVolumeClaim')
          THEN x->>'status'<>'READY' ELSE x->>'status'<>'CONFIGURED' END)
      AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(p_report->'controllerManagedClaims') x WHERE x->>'status'<>'READY');
    IF p_report->>'status' IS DISTINCT FROM (CASE WHEN healthy THEN 'HEALTHY' ELSE 'VERIFICATION_PENDING' END)
       OR NOT EXISTS(SELECT 1 FROM migration_management.staging_verification_live l WHERE l.job_id=p_job
         AND l.worker_login=session_user AND l.lease_token=p_token AND l.lease_until>clock_timestamp())
    THEN RETURN false; END IF;
    INSERT INTO migration_management.staging_verification_evidence(job_id,report,report_digest,observed_at,worker_role_arn)
      VALUES(p_job,p_report,encode(sha256(convert_to(p_report::text,'UTF8')),'hex'),
        (p_report->>'observedAt')::timestamptz,bound.worker_role_arn);
    UPDATE migration_management.staging_verification_jobs SET status=CASE WHEN healthy THEN 'PASSED' ELSE 'FAILED' END,
      lease_token=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE job_id=p_job;
    RETURN true;
END $$;

CREATE FUNCTION migration_management.staging_verification_fail(p_job text,p_token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    UPDATE migration_management.staging_verification_jobs j SET status='FAILED',lease_token=NULL,lease_until=NULL,
      updated_at=clock_timestamp() FROM migration_management.target_staging_preflight_registrations r
      WHERE j.job_id=p_job AND j.lease_token=p_token AND j.status='RUNNING'
        AND j.target_cluster_id=r.target_cluster_id AND j.registration_digest=r.binding_digest AND r.worker_login=session_user;
    RETURN FOUND;
END $$;

CREATE FUNCTION migration_management.read_staging_verification(p_migration text,p_plan text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT jsonb_build_object('eligible',EXISTS(SELECT 1 FROM migration_management.staging_verification_eligible a
           JOIN migration_management.staging_verification_heartbeats h
             ON h.target_cluster_id=a.target_cluster_id AND h.registration_digest=a.registration_digest
           WHERE a.stage_id=s.stage_id AND h.observed_at>clock_timestamp()-interval '90 seconds'
             AND a.readiness_expires_at>clock_timestamp()+interval '20 seconds'),
        'latest',CASE WHEN j.job_id IS NULL THEN NULL ELSE jsonb_build_object(
           'jobId',j.job_id,'status',CASE WHEN j.status IN ('QUEUED','RUNNING')
              AND (j.deadline<=clock_timestamp() OR (j.status='RUNNING' AND j.lease_until<=clock_timestamp())
                   OR NOT EXISTS(SELECT 1 FROM migration_management.staging_verification_live l WHERE l.job_id=j.job_id))
              THEN 'FAILED' ELSE j.status END,
           'requestedAt',j.created_at,'expiresAt',j.deadline,'observedAt',e.observed_at,
           'reportDigest',e.report_digest,'report',e.report) END)
    FROM migration_management.staging_execution_plans s
    LEFT JOIN LATERAL (SELECT * FROM migration_management.staging_verification_jobs WHERE stage_id=s.stage_id
         ORDER BY created_at DESC,job_id DESC LIMIT 1) j ON true
    LEFT JOIN migration_management.staging_verification_evidence e ON e.job_id=j.job_id
    WHERE s.migration_id=p_migration AND s.admission_plan_id=p_plan
$$;

REVOKE ALL ON migration_management.staging_verification_eligible,migration_management.staging_verification_live FROM PUBLIC;
REVOKE ALL ON FUNCTION migration_management.enqueue_staging_verification(text,text,text,bigint,text),
    migration_management.read_staging_verification(text,text),migration_management.staging_verification_claim(),
    migration_management.staging_verification_inputs(text,text),migration_management.staging_verification_complete(text,text,jsonb),
    migration_management.staging_verification_fail(text,text) FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_api') THEN
        GRANT EXECUTE ON FUNCTION migration_management.enqueue_staging_verification(text,text,text,bigint,text),
          migration_management.read_staging_verification(text,text) TO navigan_api;
    END IF;
    IF EXISTS(SELECT FROM pg_roles WHERE rolname='navigan_scoped_staging_preflight') THEN
        GRANT EXECUTE ON FUNCTION migration_management.staging_verification_claim(),
          migration_management.staging_verification_inputs(text,text),
          migration_management.staging_verification_complete(text,text,jsonb),
          migration_management.staging_verification_fail(text,text) TO navigan_scoped_staging_preflight;
    END IF;
END $$;
COMMIT;
