BEGIN;
-- Only the database deployment owner maintains approved policies and RDS Proxy slots.
-- No service can issue credentials, expand an approval or assign itself a domain.
CREATE TABLE migration_management.onboarding_policies (
    environment_id varchar(50) PRIMARY KEY,
    approved_version bigint NOT NULL,
    customer_id varchar(50) NOT NULL,
    account_id text NOT NULL,
    region text NOT NULL,
    installer name NOT NULL UNIQUE,
    inspector_role text NOT NULL,
    installer_role text NOT NULL,
    namespaces text[] NOT NULL CHECK(cardinality(namespaces) BETWEEN 1 AND 100),
    repositories text[] NOT NULL CHECK(cardinality(repositories) BETWEEN 1 AND 100),
    managed boolean NOT NULL DEFAULT false,
    explicit_targets text[] NOT NULL DEFAULT '{}' CHECK(array_position(explicit_targets,NULL) IS NULL),
    approval text NOT NULL CHECK(length(btrim(approval)) BETWEEN 3 AND 200),
    enabled boolean NOT NULL DEFAULT false,
    FOREIGN KEY(environment_id,approved_version)
      REFERENCES environment_management.environment_versions(environment_id,version),
    FOREIGN KEY(customer_id,account_id,region)
      REFERENCES migration_management.readiness_domains(customer_id,account_id,region),
    CHECK(inspector_role<>installer_role)
);

CREATE TABLE migration_management.onboarding_slots (
    worker name PRIMARY KEY,
    secret_arn text UNIQUE NOT NULL,
    environment_id varchar(50) NOT NULL REFERENCES migration_management.onboarding_policies,
    kind text NOT NULL CHECK(kind IN ('admission','preflight')),
    target varchar(50) REFERENCES cluster_management.clusters,
    policy_key text,
    worker_role text UNIQUE,
    binding text,
    allocated_at timestamptz,
    UNIQUE(target,kind),
    CHECK((target IS NULL)=(policy_key IS NULL)),
    CHECK((worker_role IS NULL)=(binding IS NULL))
);

CREATE FUNCTION migration_management.onboarding_login(u name, expected text)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(SELECT FROM pg_roles r WHERE r.rolname=u AND r.rolcanlogin
   AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls)
   AND pg_has_role(r.oid,to_regrole(expected),'MEMBER')
   AND NOT EXISTS(SELECT FROM pg_roles g WHERE g.oid<>r.oid AND g.rolname<>expected
                  AND pg_has_role(r.oid,g.oid,'MEMBER')))
$$;

CREATE VIEW migration_management.onboarding_targets AS
SELECT c.cluster_id AS target, c.environment_id, p.installer,d.inspector,p.installer_role,p.inspector_role,
       p.namespaces,p.repositories,
       'arn:aws:eks:'||p.region||':'||p.account_id||':cluster/'||c.cluster_name AS cluster,
       encode(sha256(convert_to(jsonb_build_array(to_jsonb(p)-'explicit_targets',
           c.cluster_id=ANY(p.explicit_targets),d.inspector,c.cluster_id,
           c.cluster_name,c.terraform_state_key,c.provisioning_role_arn)::text,'UTF8')),'hex') AS policy_key
FROM migration_management.onboarding_policies p
JOIN migration_management.readiness_domains d USING(customer_id,account_id,region)
JOIN environment_management.environments e ON e.environment_id=p.environment_id
    AND e.customer_id=p.customer_id AND e.status='ACTIVE' AND e.provider_code='AWS'
    AND e.kubernetes_distribution='EKS' AND e.approved_version=p.approved_version
JOIN customer_management.customers k ON k.customer_id=p.customer_id AND k.status='ACTIVE'
JOIN environment_management.environment_versions v ON v.environment_id=p.environment_id
    AND v.version=p.approved_version AND v.snapshot#>>'{configuration,account,accountId}'=p.account_id
    AND v.snapshot#>>'{configuration,location,region}'=p.region
JOIN cluster_management.clusters c ON c.environment_id=p.environment_id AND c.customer_id=p.customer_id
    AND c.environment_approved_version=p.approved_version AND c.platform='EKS' AND c.status='ACTIVE'
WHERE p.enabled AND c.cluster_id ~ '^CLU-[a-f0-9]{32}$'
    -- One physical endpoint must not be enrolled under multiple customers or IDs.
    AND NOT EXISTS (SELECT FROM cluster_management.clusters x
        JOIN environment_management.environment_versions y ON y.environment_id=x.environment_id
           AND y.version=x.environment_approved_version
        WHERE x.cluster_id<>c.cluster_id AND x.cluster_name=c.cluster_name AND x.platform='EKS'
          AND x.status<>'DELETED' AND coalesce(x.workflow->>'ownershipStatus','')<>'ARCHIVED'
          AND y.snapshot#>>'{configuration,account,accountId}'=p.account_id
          AND y.snapshot#>>'{configuration,location,region}'=p.region)
    AND c.cluster_name ~ '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}$'
    AND coalesce(c.workflow->>'ownershipStatus','') IN ('','MANAGED','IMPORTED')
    AND (c.cluster_id=ANY(p.explicit_targets) OR
         (p.managed AND coalesce(c.workflow->>'ownershipStatus','') IN ('','MANAGED')
          AND c.terraform_state_key='customers/'||c.customer_id||'/environments/'||c.environment_id||
              '/clusters/'||c.cluster_name||'/terraform.tfstate'
          AND split_part(c.provisioning_role_arn,':',5)=p.account_id))
    AND NOT EXISTS(SELECT FROM unnest(p.namespaces) ns WHERE ns IS NULL OR ns='default' OR ns LIKE 'kube-%'
          OR ns !~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$')
    AND migration_management.onboarding_login(p.installer,'navigan_readiness_installer')
    AND migration_management.onboarding_login(d.inspector,'navigan_readiness_inspector')
    AND NOT EXISTS(SELECT FROM migration_management.target_validator_registrations a
       WHERE a.target_cluster_id=c.cluster_id AND a.status='DISABLED')
    AND NOT EXISTS(SELECT FROM migration_management.target_staging_preflight_registrations f
       WHERE f.target_cluster_id=c.cluster_id AND f.status='DISABLED');

CREATE VIEW migration_management.onboarding_registrations AS
 SELECT target_cluster_id AS target,'admission'::text AS kind,revision,worker_login AS worker,
        worker_role_arn AS role_arn,allowed_namespaces AS namespaces,ARRAY[]::text[] AS repositories,
        binding_digest::text AS binding,status::text,readiness_expires_at AS expiry,cluster_arn
 FROM migration_management.target_validator_registrations
 UNION ALL
 SELECT target_cluster_id,'preflight',revision,worker_login,worker_role_arn,allowed_namespaces,
        allowed_repositories,binding_digest,status,readiness_expires_at,cluster_arn
 FROM migration_management.target_staging_preflight_registrations;

CREATE FUNCTION migration_management.onboarding_scan()
RETURNS SETOF text LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT target::text FROM migration_management.onboarding_targets WHERE installer=session_user ORDER BY target
$$;

-- Serialize a single target. Never recycle a reservation after a partial external operation.
CREATE FUNCTION migration_management.onboarding_plan(id text, reserve boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE t record; r record; s migration_management.onboarding_slots%ROWTYPE;
        k text; result jsonb; g text;
BEGIN
 SELECT * INTO t FROM migration_management.onboarding_targets WHERE target=id AND installer=session_user;
 IF NOT FOUND THEN RAISE EXCEPTION 'ONBOARDING_SCOPE'; END IF;
 IF reserve THEN
    PERFORM 1 FROM migration_management.onboarding_policies WHERE environment_id=t.environment_id FOR SHARE;
    PERFORM 1 FROM cluster_management.clusters WHERE cluster_id=id FOR UPDATE;
    PERFORM 1 FROM migration_management.target_validator_registrations WHERE target_cluster_id=id FOR UPDATE;
    PERFORM 1 FROM migration_management.target_staging_preflight_registrations WHERE target_cluster_id=id FOR UPDATE;
    IF NOT EXISTS (SELECT FROM migration_management.onboarding_targets
         WHERE target=id AND installer=session_user AND policy_key=t.policy_key)
        THEN RAISE EXCEPTION 'ONBOARDING_CHANGED'; END IF;
 END IF;
 IF NOT migration_management.renewal_idle(id) OR EXISTS(
    SELECT FROM migration_management.validation_jobs j JOIN migration_management.validation_plans p USING(plan_id)
    WHERE p.context->>'targetClusterId'=id AND j.status IN ('CANCEL_REQUESTED','CLEANUP_REQUIRED')
 ) THEN RAISE EXCEPTION 'ONBOARDING_BUSY'; END IF;
 result:=to_jsonb(t)-'installer'-'inspector';
 FOREACH k IN ARRAY ARRAY['admission','preflight'] LOOP
    g:=CASE k WHEN 'admission' THEN 'navigan_scoped_validator' ELSE 'navigan_scoped_staging_preflight' END;
    SELECT * INTO r FROM migration_management.onboarding_registrations WHERE target=id AND kind=k;
    SELECT * INTO s FROM migration_management.onboarding_slots WHERE target=id AND kind=k;
    IF s.target IS NOT NULL AND (s.policy_key<>t.policy_key OR s.environment_id<>t.environment_id
       OR s.binding IS DISTINCT FROM r.binding OR s.worker_role IS DISTINCT FROM r.role_arn
       OR (r.target IS NOT NULL AND s.worker<>r.worker)) THEN RAISE EXCEPTION 'ONBOARDING_DRIFT'; END IF;
    IF r.target IS NOT NULL THEN
       IF r.namespaces<>t.namespaces OR (k='preflight' AND r.repositories<>t.repositories)
          OR r.cluster_arn IS DISTINCT FROM t.cluster OR r.role_arn IS NULL
          OR (s.target IS NULL AND NOT EXISTS (SELECT FROM migration_management.renewable_bindings b
                WHERE b.target=id AND b.kind=k AND b.binding=r.binding AND b.inspector=t.inspector))
          THEN RAISE EXCEPTION 'ONBOARDING_EXISTING_SCOPE'; END IF;
    ELSIF s.target IS NULL THEN
       SELECT * INTO s FROM migration_management.onboarding_slots a
       WHERE a.kind=k AND a.environment_id=t.environment_id AND a.target IS NULL
         AND NOT EXISTS(SELECT FROM migration_management.onboarding_registrations z WHERE z.worker=a.worker)
         AND NOT EXISTS(SELECT FROM migration_management.target_staging_writer_registrations z WHERE z.worker_login=a.worker)
       ORDER BY a.worker LIMIT 1;
       IF FOUND AND reserve THEN
           SELECT * INTO s FROM migration_management.onboarding_slots a
           WHERE a.worker=s.worker AND a.target IS NULL FOR UPDATE SKIP LOCKED;
       END IF;
       IF NOT FOUND THEN RAISE EXCEPTION 'ONBOARDING_CAPACITY'; END IF;
       IF reserve THEN
           UPDATE migration_management.onboarding_slots SET target=id,policy_key=t.policy_key,allocated_at=clock_timestamp()
             WHERE worker=s.worker;
       END IF;
    END IF;
    IF NOT migration_management.onboarding_login(coalesce(s.worker,r.worker),g)
       THEN RAISE EXCEPTION 'ONBOARDING_LOGIN'; END IF;
    result:=result||jsonb_build_object(k,jsonb_build_object('role',r.role_arn,'secret',s.secret_arn,
           'owned',s.worker IS NOT NULL,'status',coalesce(r.status,'NEW')));
 END LOOP;
 RETURN result;
END $$;

-- Keep ordinary renewals unchanged. Never renew an automated binding after its policy is withdrawn.
ALTER VIEW migration_management.renewable_bindings RENAME TO registered_renewal_candidates;
CREATE VIEW migration_management.renewable_bindings AS
SELECT b.* FROM migration_management.registered_renewal_candidates b
LEFT JOIN migration_management.onboarding_slots s ON s.target=b.target AND s.kind=b.kind
WHERE s.target IS NULL OR EXISTS (SELECT FROM migration_management.onboarding_targets t
    WHERE t.target=s.target AND t.policy_key=s.policy_key AND s.binding=b.binding
      AND s.worker=b.worker AND s.worker_role=b.role_arn AND t.inspector=b.inspector);

-- Only newly enrolled records pinned to this exact authorized slot can enter initial probes.
-- The sentinel is never stored in any registration or used to authorize dispatch.
CREATE VIEW migration_management.initial_readiness_bindings AS
SELECT r.kind,r.target,r.revision,r.binding,r.worker,r.role_arn,r.cluster_arn,r.namespaces,r.repositories,t.inspector
FROM migration_management.onboarding_targets t
JOIN cluster_management.clusters c ON c.cluster_id=t.target
JOIN migration_management.onboarding_slots s ON s.target=t.target AND t.policy_key=s.policy_key
JOIN migration_management.onboarding_registrations r ON r.target=s.target AND r.kind=s.kind
    AND r.worker=s.worker AND r.role_arn=s.worker_role AND r.binding=s.binding
WHERE r.status='PENDING' AND r.expiry IS NULL AND r.revision=1 AND r.cluster_arn=t.cluster
    AND r.namespaces=t.namespaces AND (r.kind='admission' OR r.repositories=t.repositories)
    AND r.binding=encode(sha256(convert_to((jsonb_build_array(
        r.target,c.customer_id,t.environment_id,c.environment_approved_version,
        CASE r.kind WHEN 'admission' THEN 'EKS' ELSE 'EKS_PREFLIGHT' END,
        r.revision,r.worker,r.role_arn,r.cluster_arn,r.namespaces) ||
        CASE WHEN r.kind='preflight' THEN jsonb_build_array(r.repositories) ELSE '[]'::jsonb END)::text,'UTF8')),'hex')
    AND NOT EXISTS (SELECT FROM migration_management.onboarding_registrations other
       WHERE other.kind<>r.kind AND (other.worker=r.worker OR other.role_arn=r.role_arn))
    AND migration_management.onboarding_login(r.worker,CASE r.kind WHEN 'admission'
       THEN 'navigan_scoped_validator' ELSE 'navigan_scoped_staging_preflight' END)
    AND NOT EXISTS(SELECT FROM migration_management.target_staging_writer_registrations w
       WHERE w.worker_login=r.worker OR w.worker_role_arn=r.role_arn);

CREATE OR REPLACE VIEW migration_management.active_readiness_probes AS
SELECT a.challenge,r.* FROM migration_management.readiness_attempts a
JOIN migration_management.renewable_bindings r ON (r.target,r.kind,r.revision,r.binding,r.worker,r.inspector,r.expiry)
    =(a.target,a.kind,a.revision,a.binding,a.worker,a.inspector,a.previous_expiry)
WHERE a.outcome='PROBING' AND a.started>clock_timestamp()-interval '8 minutes'
UNION ALL
SELECT a.challenge,b.kind,b.target,c.customer_id,c.environment_id,c.environment_approved_version,b.revision,
    b.binding,b.worker,b.role_arn,b.cluster_arn,b.namespaces,b.repositories,'-infinity'::timestamptz,
    false,NULL::jsonb,b.inspector
FROM migration_management.readiness_attempts a
JOIN migration_management.initial_readiness_bindings b ON (b.target,b.kind,b.revision,b.binding,b.worker,b.inspector)
    =(a.target,a.kind,a.revision,a.binding,a.worker,a.inspector)
JOIN cluster_management.clusters c ON c.cluster_id=b.target
WHERE a.previous_expiry='-infinity' AND a.outcome='PROBING' AND a.started>clock_timestamp()-interval '8 minutes';

CREATE FUNCTION migration_management.onboarding_register(id text, pin text, admission text, preflight text)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE plan jsonb; k text; arn text; s record; b text; n integer;
BEGIN
 plan:=migration_management.onboarding_plan(id,true);
 IF plan->>'policy_key' IS DISTINCT FROM pin OR admission IS NULL OR preflight IS NULL OR admission=preflight
    THEN RAISE EXCEPTION 'ONBOARDING_CHANGED'; END IF;
 FOREACH k IN ARRAY ARRAY['admission','preflight'] LOOP
    arn:=CASE k WHEN 'admission' THEN admission ELSE preflight END;
    IF arn IN (plan->>'inspector_role',plan->>'installer_role') OR EXISTS(
       SELECT FROM migration_management.target_staging_writer_registrations WHERE worker_role_arn=arn)
       THEN RAISE EXCEPTION 'ONBOARDING_IDENTITY'; END IF;
    IF plan->k->>'role' IS NOT NULL THEN
       IF plan->k->>'role'<>arn THEN RAISE EXCEPTION 'ONBOARDING_ROLE_CHANGED'; END IF;
       CONTINUE;
    END IF;
    SELECT * INTO STRICT s FROM migration_management.onboarding_slots WHERE target=id AND kind=k FOR UPDATE;
    IF arn !~ ('^arn:aws:iam::'||split_part(plan->>'cluster',':',5)||':role/ng-'||
        id||'-'||substr(k,1,1)||'-worker$') THEN RAISE EXCEPTION 'ONBOARDING_ROLE'; END IF;
    IF k='admission' THEN
       PERFORM migration_management.enroll_target_validator(id,0,s.worker,arn,
          ARRAY(SELECT jsonb_array_elements_text(plan->'namespaces')));
    ELSE
       PERFORM migration_management.enroll_staging_preflight(id,0,s.worker,arn,
          ARRAY(SELECT jsonb_array_elements_text(plan->'namespaces')),
          ARRAY(SELECT jsonb_array_elements_text(plan->'repositories')));
    END IF;
    SELECT binding INTO STRICT b FROM migration_management.onboarding_registrations WHERE target=id AND kind=k;
    UPDATE migration_management.onboarding_slots SET binding=b,worker_role=arn WHERE worker=s.worker;
 END LOOP;
 INSERT INTO migration_management.readiness_attempts(target,kind,revision,binding,previous_expiry,inspector,worker)
 SELECT target,kind,revision,binding,'-infinity',inspector,worker
 FROM migration_management.initial_readiness_bindings i WHERE i.target=id AND NOT EXISTS(
    SELECT FROM migration_management.readiness_attempts a WHERE a.target=id AND a.kind=i.kind
      AND a.started>clock_timestamp()-interval '15 minutes')
 ON CONFLICT DO NOTHING;
 GET DIAGNOSTICS n=ROW_COUNT;
 RETURN n;
END $$;

REVOKE ALL ON migration_management.onboarding_policies,migration_management.onboarding_slots,
 migration_management.onboarding_targets,migration_management.onboarding_registrations,
 migration_management.registered_renewal_candidates,migration_management.renewable_bindings,
 migration_management.initial_readiness_bindings FROM PUBLIC;
REVOKE ALL ON FUNCTION migration_management.onboarding_scan(),migration_management.onboarding_plan(text,boolean),
 migration_management.onboarding_register(text,text,text,text),migration_management.onboarding_login(name,text)
 FROM PUBLIC;
COMMIT;
