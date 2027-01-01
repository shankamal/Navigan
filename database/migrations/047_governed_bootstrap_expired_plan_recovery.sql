BEGIN;
-- Preserve every existing row as generation 1. Only successful, unaccepted,
-- expired PLAN attempts may advance the same immutable run to a new generation.
ALTER TABLE environment_management.bootstrap_execution_runs
    ADD COLUMN plan_generation bigint NOT NULL DEFAULT 1 CHECK (plan_generation > 0);
ALTER TABLE environment_management.bootstrap_execution_attempts
    ADD COLUMN plan_generation bigint NOT NULL DEFAULT 1 CHECK (plan_generation > 0),
    DROP CONSTRAINT bootstrap_execution_attempts_pkey,
    ADD PRIMARY KEY (request_id, phase, plan_generation);
ALTER TABLE environment_management.bootstrap_execution_authorizations
    ADD COLUMN plan_generation bigint NOT NULL DEFAULT 1 CHECK (plan_generation > 0),
    DROP CONSTRAINT bootstrap_execution_authorizations_pkey,
    ADD PRIMARY KEY (request_id, phase, plan_generation);
-- APPLY is never retryable, regardless of generation.
CREATE UNIQUE INDEX bootstrap_execution_one_apply_attempt
    ON environment_management.bootstrap_execution_attempts(request_id) WHERE phase='APPLY';
CREATE UNIQUE INDEX bootstrap_execution_one_apply_authorization
    ON environment_management.bootstrap_execution_authorizations(request_id) WHERE phase='APPLY';

CREATE TABLE environment_management.bootstrap_expired_plan_recoveries (
    request_id varchar(50) NOT NULL REFERENCES environment_management.bootstrap_execution_runs,
    plan_generation bigint NOT NULL CHECK (plan_generation > 0),
    run_version bigint NOT NULL CHECK (run_version > 0),
    attempt_id varchar(36) NOT NULL UNIQUE REFERENCES environment_management.bootstrap_execution_results(attempt_id),
    certificate_sha256 varchar(64) NOT NULL CHECK (certificate_sha256 ~ '^[a-f0-9]{64}$'),
    result_sha256 varchar(64) NOT NULL CHECK (result_sha256 ~ '^[a-f0-9]{64}$'),
    certificate_expires_at timestamptz NOT NULL,
    authorization_expires_at timestamptz NOT NULL,
    state_evidence_sha256 varchar(64) NOT NULL CHECK (state_evidence_sha256 ~ '^[a-f0-9]{64}$'),
    actor varchar(100) NOT NULL CHECK (length(actor)>0),
    recovered_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (request_id, plan_generation),
    UNIQUE (request_id, run_version),
    CHECK (certificate_expires_at <= recovered_at AND authorization_expires_at <= recovered_at)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_expired_plan_recoveries
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();
REVOKE ALL ON environment_management.bootstrap_expired_plan_recoveries FROM PUBLIC;

-- All attempts/consent records must be inserted for the current run generation.
-- This also fails closed if the prior API is rolled back after a recovery.
CREATE FUNCTION environment_management.guard_bootstrap_plan_generation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_runs r
        WHERE r.request_id=NEW.request_id AND r.plan_generation=NEW.plan_generation) THEN
        RAISE EXCEPTION 'Invalid bootstrap plan generation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER current_generation BEFORE INSERT ON environment_management.bootstrap_execution_attempts
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_bootstrap_plan_generation();
CREATE TRIGGER current_generation BEFORE INSERT ON environment_management.bootstrap_execution_authorizations
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_bootstrap_plan_generation();

-- Database independently checks all ledger-side prerequisites. The service
-- checks exact CodeBuild completion, immutable result and remote state/lock.
CREATE FUNCTION environment_management.guard_expired_plan_recovery() RETURNS trigger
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
    ) OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_certificates WHERE request_id=NEW.request_id)
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_grants WHERE request_id=NEW.request_id)
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_approvals WHERE request_id=NEW.request_id)
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_attempts WHERE request_id=NEW.request_id AND phase='APPLY')
      OR EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_authorizations WHERE request_id=NEW.request_id AND phase='APPLY') THEN
        RAISE EXCEPTION 'Expired bootstrap plan recovery prerequisites not satisfied';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER recovery_guard BEFORE INSERT ON environment_management.bootstrap_expired_plan_recoveries
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_expired_plan_recovery();

-- Retain the original immutable binding and normal transition matrix. Only
-- allow PLAN_RUNNING -> AWAITING_PLAN_AUTHORIZATION with an exact audit row
-- for the old generation/version and an increment of exactly one.
CREATE OR REPLACE FUNCTION environment_management.guard_bootstrap_execution_run() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Bootstrap run cannot be deleted';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['status','version','updated_at','plan_generation']) <>
       (to_jsonb(OLD) - ARRAY['status','version','updated_at','plan_generation'])
       OR NEW.version <> OLD.version + 1 OR NEW.updated_at < OLD.updated_at THEN
        RAISE EXCEPTION 'Bootstrap execution binding or version cannot change';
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
            EXECUTE format('GRANT SELECT,INSERT ON environment_management.bootstrap_expired_plan_recoveries TO %I',role_name);
            EXECUTE format('GRANT UPDATE (plan_generation) ON environment_management.bootstrap_execution_runs TO %I',role_name);
        END IF;
    END LOOP;
END $$;
COMMIT;
