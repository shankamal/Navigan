BEGIN;
-- Cycle zero covers all existing evidence, including a PLAN accepted after
-- recovery 047. Only an independently approved renewal opens another cycle.
ALTER TABLE environment_management.bootstrap_execution_runs
    ADD COLUMN approval_cycle bigint NOT NULL DEFAULT 0 CHECK (approval_cycle BETWEEN 0 AND plan_generation);
ALTER TABLE environment_management.bootstrap_execution_certificates
    ADD COLUMN approval_cycle bigint NOT NULL DEFAULT 0,
    DROP CONSTRAINT bootstrap_execution_certificates_pkey,
    ADD PRIMARY KEY (request_id, approval_cycle),
    ADD UNIQUE (request_id, approval_cycle, certificate_sha256);
ALTER TABLE environment_management.bootstrap_execution_approvals
    ADD COLUMN approval_cycle bigint NOT NULL DEFAULT 0,
    DROP CONSTRAINT bootstrap_execution_approvals_pkey,
    ADD PRIMARY KEY (request_id, approval_cycle),
    ADD FOREIGN KEY (request_id, approval_cycle, certificate_sha256)
        REFERENCES environment_management.bootstrap_execution_certificates(request_id, approval_cycle, certificate_sha256);
ALTER TABLE environment_management.bootstrap_execution_grants
    ADD COLUMN approval_cycle bigint NOT NULL DEFAULT 0,
    ADD COLUMN repeated_role boolean NOT NULL DEFAULT false,
    DROP CONSTRAINT bootstrap_execution_grants_pkey,
    ADD PRIMARY KEY (request_id, phase, approval_cycle),
    DROP CONSTRAINT bootstrap_execution_grants_role_id_key;
-- A customer stack update can retain its IAM role ID. One global first
-- registration remains unique. The trigger only allows the same PLAN owner.
CREATE UNIQUE INDEX bootstrap_role_owner ON environment_management.bootstrap_execution_grants(role_id)
    WHERE NOT repeated_role;
CREATE UNIQUE INDEX bootstrap_one_apply_grant ON environment_management.bootstrap_execution_grants(request_id)
    WHERE phase='APPLY';

CREATE FUNCTION environment_management.guard_bootstrap_cycle() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_runs
        WHERE request_id=NEW.request_id AND approval_cycle=NEW.approval_cycle) THEN
        RAISE EXCEPTION 'Invalid bootstrap approval cycle';
    END IF;
    IF TG_TABLE_NAME='bootstrap_execution_grants' THEN
        NEW.repeated_role := NEW.phase='PLAN' AND EXISTS (
            SELECT 1 FROM environment_management.bootstrap_execution_grants
            WHERE request_id=NEW.request_id AND phase='PLAN' AND role_id=NEW.role_id
              AND role_arn=NEW.role_arn AND approval_cycle<NEW.approval_cycle
              AND NOT repeated_role AND expires_at<=NEW.verified_at);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER current_cycle BEFORE INSERT ON environment_management.bootstrap_execution_grants
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_bootstrap_cycle();
CREATE TRIGGER current_cycle BEFORE INSERT ON environment_management.bootstrap_execution_certificates
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_bootstrap_cycle();
CREATE TRIGGER current_cycle BEFORE INSERT ON environment_management.bootstrap_execution_approvals
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_bootstrap_cycle();

CREATE TABLE environment_management.bootstrap_plan_renewals (
    request_id varchar(50) NOT NULL REFERENCES environment_management.bootstrap_execution_runs,
    plan_generation bigint NOT NULL CHECK (plan_generation>0),
    run_version bigint NOT NULL CHECK (run_version>0),
    review_id bigint UNIQUE NOT NULL REFERENCES environment_management.bootstrap_remediation_history,
    certificate_sha256 varchar(64) UNIQUE NOT NULL,
    previous_binding_sha256 varchar(64) NOT NULL CHECK (previous_binding_sha256 ~ '^[a-f0-9]{64}$'),
    binding_sha256 varchar(64) NOT NULL CHECK (binding_sha256 ~ '^[a-f0-9]{64}$'),
    release jsonb NOT NULL CHECK (jsonb_typeof(release)='object'),
    inventory_sha256 varchar(64) NOT NULL CHECK (inventory_sha256 ~ '^[a-f0-9]{64}$'),
    state_sha256 varchar(64) NOT NULL CHECK (state_sha256 ~ '^[a-f0-9]{64}$'),
    approved_by varchar(100) NOT NULL CHECK (length(approved_by)>0),
    decision_reason text NOT NULL CHECK (length(btrim(decision_reason)) BETWEEN 1 AND 2000),
    approved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (request_id, plan_generation),
    FOREIGN KEY (request_id, certificate_sha256)
        REFERENCES environment_management.bootstrap_execution_certificates(request_id, certificate_sha256)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_plan_renewals
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();
REVOKE ALL ON environment_management.bootstrap_plan_renewals FROM PUBLIC;

-- A review never authorizes APPLY. The immutable review and the run update
-- must match the same expired, accepted certificate and current account.
CREATE FUNCTION environment_management.guard_shared_plan_renewal() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM environment_management.bootstrap_execution_runs r
        JOIN environment_management.bootstrap_remediation_requests q USING(request_id)
        JOIN environment_management.bootstrap_execution_inputs i USING(request_id)
        JOIN environment_management.cloud_connections k ON k.connection_id=r.connection_id
        JOIN environment_management.bootstrap_execution_certificates c
            ON c.request_id=r.request_id AND c.approval_cycle=r.approval_cycle
        JOIN environment_management.bootstrap_execution_approvals p
            ON p.request_id=r.request_id AND p.certificate_sha256=c.certificate_sha256
        JOIN environment_management.bootstrap_execution_grants g
            ON g.request_id=r.request_id AND g.approval_cycle=r.approval_cycle AND g.phase='PLAN'
        JOIN environment_management.bootstrap_execution_authorizations a
            ON a.request_id=r.request_id AND a.plan_generation=r.plan_generation AND a.phase='PLAN'
        JOIN environment_management.bootstrap_execution_attempts t
            ON t.request_id=r.request_id AND t.plan_generation=r.plan_generation AND t.phase='PLAN'
        JOIN environment_management.bootstrap_execution_results b ON b.attempt_id=t.attempt_id
        JOIN environment_management.bootstrap_remediation_history h ON h.request_id=r.request_id
        WHERE r.request_id=NEW.request_id AND r.status='AWAITING_APPLY_AUTHORIZATION'
          AND r.version=NEW.run_version AND r.plan_generation=NEW.plan_generation
          AND r.binding_sha256=NEW.previous_binding_sha256
          AND q.status='APPROVED' AND q.version=r.request_version AND q.dedicated_environment IS NULL
          AND k.status='VERIFIED' AND k.discovery_role_arn=q.discovery_role_arn
          AND c.certificate_sha256=NEW.certificate_sha256 AND c.resource_count=8
          AND t.initiated_by=c.plan_actor AND p.approved_by NOT IN (c.plan_actor,q.requested_by,r.initiated_by)
          AND g.role_arn='arn:aws:iam::'||r.account_id||':role/NaviganBootstrapPlan-'||substr(r.request_id,5)
          AND (NEW.release - 'moduleSha256' #- '{PLAN,imageUri}' #- '{APPLY,imageUri}') =
              (i.release - 'moduleSha256' #- '{PLAN,imageUri}' #- '{APPLY,imageUri}')
          AND NEW.release#>>'{PLAN,imageUri}'=NEW.release#>>'{APPLY,imageUri}'
          AND split_part(NEW.release#>>'{PLAN,imageUri}','@sha256:',1)=
              split_part(i.release#>>'{PLAN,imageUri}','@sha256:',1)
          AND c.expires_at<=now() AND g.expires_at<=now() AND a.expires_at<=now()
          AND h.history_id=NEW.review_id AND h.status='FRESH_PLAN_REQUESTED'
          AND h.details->>'runVersion'=r.version::text AND h.details->>'certificateSha256'=c.certificate_sha256
          AND h.details->>'bindingSha256'=NEW.binding_sha256 AND h.details->>'stateSha256'=NEW.state_sha256
          AND h.performed_by=q.requested_by
          AND NEW.approved_by NOT IN (h.performed_by,c.plan_actor,r.initiated_by)
          AND NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_remediation_history x
              WHERE x.request_id=r.request_id AND x.history_id>h.history_id
              AND x.status IN ('FRESH_PLAN_REQUESTED','FRESH_PLAN_DECLINED'))
    ) OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_authorizations WHERE request_id=NEW.request_id AND phase='APPLY')
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_attempts WHERE request_id=NEW.request_id AND phase='APPLY')
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_grants WHERE request_id=NEW.request_id AND phase='APPLY') THEN
        RAISE EXCEPTION 'Shared plan renewal prerequisites not satisfied';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER renewal_guard BEFORE INSERT ON environment_management.bootstrap_plan_renewals
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_shared_plan_renewal();

-- Database independently checks all ledger-side prerequisites. The service
-- checks exact CodeBuild completion, immutable result and remote state/lock.
CREATE OR REPLACE FUNCTION environment_management.guard_expired_plan_recovery() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM environment_management.bootstrap_execution_runs r
        JOIN environment_management.bootstrap_execution_attempts a
            ON a.request_id=r.request_id AND a.plan_generation=r.plan_generation AND a.phase='PLAN'
        JOIN environment_management.bootstrap_execution_results b ON b.attempt_id=a.attempt_id
        JOIN environment_management.bootstrap_execution_authorizations c
            ON c.request_id=r.request_id AND c.plan_generation=r.plan_generation AND c.phase='PLAN'
        WHERE r.request_id=NEW.request_id AND r.status='PLAN_RUNNING'
            AND r.version=NEW.run_version AND r.plan_generation=NEW.plan_generation
            AND a.attempt_id=NEW.attempt_id AND b.result_sha256=NEW.result_sha256
            AND c.expires_at=NEW.authorization_expires_at
            AND c.expires_at<=now() AND NEW.certificate_expires_at<=now()
    ) OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_certificates e
          JOIN environment_management.bootstrap_execution_runs r USING(request_id,approval_cycle)
          WHERE e.request_id=NEW.request_id)
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_grants e
          JOIN environment_management.bootstrap_execution_runs r USING(request_id,approval_cycle)
          WHERE e.request_id=NEW.request_id)
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_approvals e
          JOIN environment_management.bootstrap_execution_runs r USING(request_id,approval_cycle)
          WHERE e.request_id=NEW.request_id)
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_attempts WHERE request_id=NEW.request_id AND phase='APPLY')
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_authorizations WHERE request_id=NEW.request_id AND phase='APPLY') THEN
        RAISE EXCEPTION 'Expired bootstrap plan recovery prerequisites not satisfied';
    END IF;
    RETURN NEW;
END $$;


-- No additional UPDATE grants. Only an audited renewal may change the
-- worker pin. Original inputs and each successive pin remain immutable.
CREATE OR REPLACE FUNCTION environment_management.guard_bootstrap_execution_run() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE renewal environment_management.bootstrap_plan_renewals%ROWTYPE;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Bootstrap run cannot be deleted';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['status','version','updated_at','plan_generation']) <>
       (to_jsonb(OLD) - ARRAY['status','version','updated_at','plan_generation'])
       OR NEW.version <> OLD.version + 1 OR NEW.updated_at < OLD.updated_at THEN
        RAISE EXCEPTION 'Bootstrap execution binding or version cannot change';
    END IF;
    IF OLD.status='AWAITING_APPLY_AUTHORIZATION' AND NEW.status='AWAITING_PLAN_AUTHORIZATION'
       AND NEW.plan_generation=OLD.plan_generation+1 THEN
        SELECT * INTO STRICT renewal FROM environment_management.bootstrap_plan_renewals
        WHERE request_id=OLD.request_id AND plan_generation=OLD.plan_generation AND run_version=OLD.version
          AND previous_binding_sha256=OLD.binding_sha256 AND approved_at=now();
        NEW.approval_cycle := NEW.plan_generation;
        NEW.binding_sha256 := renewal.binding_sha256;
        NEW.module_sha256 := renewal.release->>'moduleSha256';
        NEW.image_sha256 := split_part(renewal.release->'PLAN'->>'imageUri','@sha256:',2);
        RETURN NEW;
    END IF;
    IF OLD.status='PLAN_RUNNING' AND NEW.status='AWAITING_PLAN_AUTHORIZATION'
       AND NEW.plan_generation=OLD.plan_generation+1
       AND EXISTS (SELECT 1 FROM environment_management.bootstrap_expired_plan_recoveries
           WHERE request_id=OLD.request_id AND plan_generation=OLD.plan_generation AND run_version=OLD.version)
    THEN
        RETURN NEW;
    END IF;
    IF NEW.plan_generation<>OLD.plan_generation OR NOT (
        (OLD.status = 'AWAITING_PLAN_AUTHORIZATION' AND NEW.status = 'READY_TO_PLAN') OR
        (OLD.status = 'READY_TO_PLAN' AND NEW.status = 'PLAN_STARTING') OR
        (OLD.status = 'PLAN_STARTING' AND NEW.status IN ('PLAN_RUNNING','RECONCILIATION_REQUIRED')) OR
        (OLD.status = 'PLAN_RUNNING' AND NEW.status IN ('PLAN_READY','FAILED')) OR
        (OLD.status = 'PLAN_READY' AND NEW.status IN ('REJECTED','AWAITING_APPLY_AUTHORIZATION')) OR
        (OLD.status = 'AWAITING_APPLY_AUTHORIZATION' AND NEW.status = 'READY_TO_APPLY') OR
        (OLD.status = 'READY_TO_APPLY' AND NEW.status = 'APPLY_STARTING') OR
        (OLD.status = 'APPLY_STARTING' AND NEW.status IN ('APPLY_RUNNING','RECONCILIATION_REQUIRED')) OR
        (OLD.status = 'APPLY_RUNNING' AND NEW.status IN ('VERIFY_REQUIRED','RECONCILIATION_REQUIRED')) OR
        (OLD.status = 'VERIFY_REQUIRED' AND NEW.status IN ('COMPLETED','RECONCILIATION_REQUIRED'))
    ) THEN
        RAISE EXCEPTION 'Invalid bootstrap execution state transition';
    END IF;
    RETURN NEW;
END $$;

DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['navigan_api','navigan_prod_api'] LOOP
        IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
            EXECUTE format('GRANT SELECT,INSERT ON environment_management.bootstrap_plan_renewals TO %I',role_name);
        END IF;
    END LOOP;
END $$;
COMMIT;
