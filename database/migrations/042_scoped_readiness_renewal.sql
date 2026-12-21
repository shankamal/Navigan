BEGIN;
-- A deployment opts a dedicated inspector login into a customer/account/region.
-- This table has no grants to the application, inspector or worker identities.
CREATE TABLE migration_management.readiness_domains (
    inspector name NOT NULL,
    customer_id varchar(50) NOT NULL,
    account_id text NOT NULL CHECK(account_id ~ '^[0-9]{12}$'),
    region text NOT NULL CHECK(region ~ '^[a-z0-9-]+$'),
    PRIMARY KEY (customer_id, account_id, region)
);

CREATE TABLE migration_management.readiness_attempts (
    challenge uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    target varchar(50) NOT NULL,
    kind text NOT NULL CHECK(kind IN ('admission','preflight')),
    revision bigint NOT NULL,
    binding text NOT NULL,
    previous_expiry timestamptz NOT NULL,
    inspector name NOT NULL,
    worker name NOT NULL,
    started timestamptz NOT NULL DEFAULT clock_timestamp(),
    proved timestamptz,
    failure_reported boolean NOT NULL DEFAULT false,
    outcome text NOT NULL DEFAULT 'PROBING' CHECK(outcome IN
        ('PROBING','PROBE_FAILED','INSPECTION_FAILED','TIMEOUT','ATTESTED','VERIFIED','HEARTBEAT_MISSING')),
    attested timestamptz,
    renewed_expiry timestamptz,
    verified timestamptz
);
CREATE INDEX readiness_history ON migration_management.readiness_attempts(target,kind,started DESC);
CREATE UNIQUE INDEX readiness_inflight ON migration_management.readiness_attempts(target,kind)
    WHERE outcome IN ('PROBING','ATTESTED');

-- This private view can see previously approved but expired bindings. It never
-- changes dispatch eligibility or makes an unenrolled/PENDING worker eligible.
CREATE VIEW migration_management.renewable_bindings AS
WITH registrations AS (
    SELECT 'admission' AS kind, r.target_cluster_id AS target,r.customer_id,r.environment_id,
      r.environment_approved_version,r.revision,r.binding_digest::text AS binding,
      r.worker_login AS worker,r.worker_role_arn AS role_arn,r.cluster_arn,
      r.allowed_namespaces AS namespaces,ARRAY[]::text[] AS repositories,
      r.readiness_expires_at AS expiry,
      r.heartbeat_expires_at>clock_timestamp() AS live,
      jsonb_build_array(r.target_cluster_id,r.customer_id,r.environment_id,r.environment_approved_version,
        'EKS',r.revision,r.worker_login,r.worker_role_arn,r.cluster_arn,r.allowed_namespaces) AS identity_fields
    FROM migration_management.target_validator_registrations r
    WHERE r.status='ENABLED' AND r.approved_at<=clock_timestamp() AND r.adapter='EKS'
      AND r.executor_identity_digest=encode(sha256(convert_to(r.worker_role_arn,'UTF8')),'hex')
    UNION ALL
    SELECT 'preflight',r.target_cluster_id,r.customer_id,r.environment_id,r.environment_approved_version,
      r.revision,r.binding_digest::text,r.worker_login,r.worker_role_arn,r.cluster_arn,
      r.allowed_namespaces,r.allowed_repositories,r.readiness_expires_at,
      h.observed_at>clock_timestamp()-interval '90 seconds',
      jsonb_build_array(r.target_cluster_id,r.customer_id,r.environment_id,r.environment_approved_version,
        'EKS_PREFLIGHT',r.revision,r.worker_login,r.worker_role_arn,r.cluster_arn,r.allowed_namespaces,r.allowed_repositories)
    FROM migration_management.target_staging_preflight_registrations r
    LEFT JOIN migration_management.staging_verification_heartbeats h
      ON h.target_cluster_id=r.target_cluster_id AND h.registration_digest=r.binding_digest
    WHERE r.status='ENABLED' AND r.evidence_reference IS NOT NULL
)
SELECT r.*,d.inspector FROM registrations r
JOIN cluster_management.clusters c ON c.cluster_id=r.target AND c.customer_id=r.customer_id
    AND c.environment_id=r.environment_id AND c.environment_approved_version=r.environment_approved_version
JOIN environment_management.environment_versions e ON e.environment_id=c.environment_id
    AND e.version=c.environment_approved_version
JOIN migration_management.readiness_domains d ON d.customer_id=r.customer_id
    AND d.account_id=e.snapshot#>>'{configuration,account,accountId}'
    AND d.region=e.snapshot#>>'{configuration,location,region}'
JOIN pg_roles w ON w.rolname=r.worker
JOIN pg_roles i ON i.rolname=d.inspector
WHERE c.platform='EKS' AND c.status='ACTIVE' AND coalesce(c.workflow->>'ownershipStatus','')<>'ARCHIVED'
    AND r.expiry IS NOT NULL AND r.binding=encode(sha256(convert_to(r.identity_fields::text,'UTF8')),'hex')
    AND r.cluster_arn='arn:aws:eks:'||d.region||':'||d.account_id||':cluster/'||c.cluster_name
    AND split_part(r.role_arn,':',5)=d.account_id
    AND w.oid<>i.oid AND w.rolcanlogin AND i.rolcanlogin
    AND NOT (w.rolsuper OR w.rolbypassrls OR w.rolcreaterole OR w.rolcreatedb OR w.rolreplication
             OR i.rolsuper OR i.rolbypassrls OR i.rolcreaterole OR i.rolcreatedb OR i.rolreplication)
    AND pg_has_role(w.oid,to_regrole(CASE r.kind WHEN 'admission' THEN 'navigan_scoped_validator'
          ELSE 'navigan_scoped_staging_preflight' END),'MEMBER')
    AND pg_has_role(i.oid,to_regrole('navigan_readiness_inspector'),'MEMBER')
    AND NOT pg_has_role(w.oid,to_regrole('navigan_readiness_inspector'),'MEMBER')
    AND NOT EXISTS (SELECT 1 FROM pg_roles g WHERE
       (g.rolname IN ('navigan_api','navigan_prod_api','navigan_prod_events','navigan_events','navigan_validator',
          'navigan_validator_operator','navigan_staging_preflight_operator','navigan_scoped_staging_writer',
          'navigan_staging_writer_operator') AND (pg_has_role(i.oid,g.oid,'MEMBER') OR pg_has_role(w.oid,g.oid,'MEMBER')))
       OR (g.rolname IN ('navigan_scoped_validator','navigan_scoped_staging_preflight')
             AND (pg_has_role(i.oid,g.oid,'MEMBER') OR
             (g.rolname<>CASE r.kind WHEN 'admission' THEN 'navigan_scoped_validator'
                  ELSE 'navigan_scoped_staging_preflight' END AND pg_has_role(w.oid,g.oid,'MEMBER')))))
    AND NOT EXISTS (SELECT 1 FROM registrations x WHERE x.kind<>r.kind
                    AND (x.worker=r.worker OR x.role_arn=r.role_arn))
    AND NOT EXISTS (SELECT 1 FROM migration_management.target_staging_writer_registrations x
                    WHERE x.worker_login=r.worker OR x.worker_role_arn=r.role_arn);

CREATE FUNCTION migration_management.renewal_idle(p_target text)
RETURNS boolean LANGUAGE sql VOLATILE SET search_path=pg_catalog,pg_temp AS $$
 SELECT NOT EXISTS (
    SELECT 1 FROM migration_management.validation_jobs j JOIN migration_management.validation_plans p USING(plan_id)
        WHERE p.context->>'targetClusterId'=p_target AND j.status IN ('QUEUED','RUNNING')
    UNION ALL SELECT 1 FROM migration_management.staging_preflight_jobs
        WHERE target_cluster_id=p_target AND status IN ('QUEUED','RUNNING')
    UNION ALL SELECT 1 FROM migration_management.staging_execution_plans
        WHERE target_cluster_id=p_target AND status IN ('QUEUED','RUNNING')
    UNION ALL SELECT 1 FROM migration_management.staging_verification_jobs
        WHERE target_cluster_id=p_target AND status IN ('QUEUED','RUNNING')
 )
$$;

-- Scan only this login's domains. One outstanding challenge and at most one
-- attempt per 15 minutes per registration, including across process restarts.
CREATE FUNCTION migration_management.start_readiness_cycle()
RETURNS TABLE(target_id text, capability text, state text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE r record;
BEGIN
 IF NOT EXISTS (SELECT 1 FROM migration_management.readiness_domains WHERE inspector=session_user) THEN
    RAISE EXCEPTION 'READINESS_DOMAIN_MISSING';
 END IF;
 FOR r IN SELECT * FROM migration_management.renewable_bindings WHERE inspector=session_user
 LOOP
    target_id:=r.target; capability:=r.kind;
    IF r.expiry>clock_timestamp()+interval '4 hours' THEN
        state:=CASE WHEN r.live THEN 'CURRENT' ELSE 'HEARTBEAT_MISSING' END;
    ELSIF NOT migration_management.renewal_idle(r.target) THEN
        state:='BUSY';
    ELSIF EXISTS(SELECT 1 FROM migration_management.readiness_attempts a WHERE a.target=r.target
                 AND a.kind=r.kind AND a.started>clock_timestamp()-interval '15 minutes') THEN
        state:='DEFERRED';
    ELSE
        INSERT INTO migration_management.readiness_attempts
             (target,kind,revision,binding,previous_expiry,inspector,worker)
        VALUES(r.target,r.kind,r.revision,r.binding,r.expiry,session_user,r.worker)
        ON CONFLICT DO NOTHING;
        state:=CASE WHEN FOUND THEN 'REQUESTED' ELSE 'DEFERRED' END;
    END IF;
    RETURN NEXT;
 END LOOP;
END $$;

CREATE VIEW migration_management.active_readiness_probes AS
SELECT a.challenge, r.* FROM migration_management.readiness_attempts a
JOIN migration_management.renewable_bindings r ON (r.target,r.kind,r.revision,r.binding,r.worker,r.inspector,r.expiry)
    =(a.target,a.kind,a.revision,a.binding,a.worker,a.inspector,a.previous_expiry)
WHERE a.outcome='PROBING' AND a.started>clock_timestamp()-interval '8 minutes';

-- Scope is derived from session_user. No job payload or customer secret is returned.
CREATE FUNCTION migration_management.worker_readiness_request(p_target text,p_kind text)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT jsonb_build_object('challenge',r.challenge,'target',r.target,'kind',r.kind,
        'role',r.role_arn,'cluster',r.cluster_arn,'namespaces',r.namespaces,'repositories',r.repositories)
 FROM migration_management.active_readiness_probes r
 JOIN migration_management.readiness_attempts a USING(challenge)
 WHERE r.worker=session_user AND r.target=p_target AND r.kind=p_kind AND a.proved IS NULL
$$;

CREATE FUNCTION migration_management.record_worker_probe(p_challenge uuid,p_pass boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 UPDATE migration_management.readiness_attempts a
 SET proved=CASE WHEN p_pass THEN clock_timestamp() END, outcome=CASE WHEN p_pass THEN 'PROBING' ELSE 'PROBE_FAILED' END
 FROM migration_management.active_readiness_probes r WHERE a.challenge=p_challenge AND r.challenge=a.challenge
    AND a.worker=session_user AND a.proved IS NULL AND a.outcome='PROBING';
 RETURN FOUND;
END $$;

CREATE FUNCTION migration_management.pending_readiness_checks()
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 RETURN QUERY
 WITH changed AS (
    UPDATE migration_management.readiness_attempts a SET failure_reported=true
    WHERE a.inspector=session_user AND a.outcome='PROBE_FAILED' AND NOT a.failure_reported
    RETURNING *
 ) SELECT jsonb_build_object('target',target,'kind',kind,'state',outcome) FROM changed;
 RETURN QUERY
 WITH changed AS (
    UPDATE migration_management.readiness_attempts a SET outcome='TIMEOUT'
    WHERE a.inspector=session_user AND a.outcome='PROBING' AND a.started<=clock_timestamp()-interval '8 minutes'
    RETURNING *
 ) SELECT jsonb_build_object('target',target,'kind',kind,'state',outcome) FROM changed;
 RETURN QUERY
 WITH changed AS (
    UPDATE migration_management.readiness_attempts a SET outcome='VERIFIED',verified=clock_timestamp()
    FROM migration_management.renewable_bindings r
    WHERE a.inspector=session_user AND a.outcome='ATTESTED' AND r.inspector=session_user
      AND (r.target,r.kind,r.binding,r.revision)=(a.target,a.kind,a.binding,a.revision) AND r.live
      AND r.expiry=a.renewed_expiry AND r.expiry>clock_timestamp()
      AND (r.kind='admission' OR EXISTS(SELECT 1 FROM migration_management.staging_verification_heartbeats h
            WHERE h.target_cluster_id=r.target AND h.registration_digest=r.binding AND h.observed_at>a.attested))
    RETURNING a.*
 ) SELECT jsonb_build_object('target',target,'kind',kind,'state',outcome) FROM changed;
 RETURN QUERY
 WITH changed AS (
    UPDATE migration_management.readiness_attempts a SET outcome='HEARTBEAT_MISSING'
    WHERE a.inspector=session_user AND a.outcome='ATTESTED' AND a.attested<=clock_timestamp()-interval '3 minutes'
    RETURNING *
 ) SELECT jsonb_build_object('target',target,'kind',kind,'state',outcome) FROM changed;
 RETURN QUERY SELECT jsonb_build_object('challenge',r.challenge,'state','INSPECT','target',r.target,
    'kind',r.kind,'cluster',r.cluster_arn,'role',r.role_arn,'namespaces',r.namespaces,'repositories',r.repositories)
 FROM migration_management.active_readiness_probes r JOIN migration_management.readiness_attempts a USING(challenge)
 WHERE r.inspector=session_user AND a.proved IS NOT NULL;
END $$;

CREATE FUNCTION migration_management.finish_readiness_check(p_challenge uuid,p_pass boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE a migration_management.readiness_attempts%ROWTYPE; ref text; ok boolean;
BEGIN
 SELECT * INTO a FROM migration_management.readiness_attempts
 WHERE challenge=p_challenge AND inspector=session_user AND outcome='PROBING' AND proved IS NOT NULL FOR UPDATE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF p_pass IS NOT TRUE THEN
    UPDATE migration_management.readiness_attempts SET outcome='INSPECTION_FAILED' WHERE challenge=p_challenge;
    RETURN false;
 END IF;
 PERFORM 1 FROM migration_management.readiness_domains WHERE inspector=session_user FOR SHARE;
 PERFORM 1 FROM cluster_management.clusters WHERE cluster_id=a.target FOR UPDATE;
 PERFORM 1 FROM migration_management.target_validator_registrations WHERE target_cluster_id=a.target FOR UPDATE;
 PERFORM 1 FROM migration_management.target_staging_preflight_registrations WHERE target_cluster_id=a.target FOR UPDATE;
 IF NOT EXISTS (SELECT 1 FROM migration_management.active_readiness_probes r
                WHERE r.challenge=a.challenge AND r.inspector=session_user)
    OR NOT migration_management.renewal_idle(a.target) THEN RETURN false; END IF;
 ref:='readiness:'||a.challenge::text;
 IF a.kind='admission' THEN
    ok:=migration_management.attest_target_validator(a.target,a.revision,
        ARRAY['PRIVATE_ROUTING','DRY_RUN_GUARD','NAMESPACE_RBAC'],ref);
 ELSE
    ok:=migration_management.attest_staging_preflight(a.target,a.revision,
        ARRAY['PRIVATE_ROUTING','GET_ONLY_NAMESPACE_RBAC','EXACT_REGISTRY_SCOPE'],ref);
    IF NOT EXISTS(SELECT 1 FROM migration_management.staging_preflight_registrations_internal r
        WHERE r.target_cluster_id=a.target AND r.binding_digest=a.binding) THEN
        RAISE EXCEPTION 'STAGING_WORKER_INELIGIBLE';
    END IF;
 END IF;
 IF ok IS NOT TRUE THEN RAISE EXCEPTION 'RENEWAL_REJECTED'; END IF;
 UPDATE migration_management.readiness_attempts SET attested=clock_timestamp(),outcome='ATTESTED',
    renewed_expiry=CASE a.kind WHEN 'admission' THEN
      (SELECT readiness_expires_at FROM migration_management.target_validator_registrations WHERE target_cluster_id=a.target)
    ELSE
      (SELECT readiness_expires_at FROM migration_management.target_staging_preflight_registrations WHERE target_cluster_id=a.target)
    END
 WHERE challenge=p_challenge;
 RETURN true;
END $$;

REVOKE ALL ON migration_management.readiness_domains,migration_management.readiness_attempts,
    migration_management.renewable_bindings,migration_management.active_readiness_probes FROM PUBLIC;
REVOKE ALL ON FUNCTION migration_management.renewal_idle(text),
    migration_management.start_readiness_cycle(),migration_management.pending_readiness_checks(),
    migration_management.finish_readiness_check(uuid,boolean),
    migration_management.worker_readiness_request(text,text),
    migration_management.record_worker_probe(uuid,boolean) FROM PUBLIC;
COMMIT;
