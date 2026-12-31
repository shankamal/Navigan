BEGIN;
-- New opt-in ledger only. Existing manual BRQs, approval history and connections
-- remain unchanged. Physical-account reservation is global across AWS regions.
ALTER TABLE environment_management.bootstrap_remediation_requests
    ADD CONSTRAINT bootstrap_request_exact_scope_unique UNIQUE (request_id, customer_id, account_id, region);
ALTER TABLE environment_management.cloud_connections
    ADD CONSTRAINT cloud_connection_exact_scope_unique UNIQUE (connection_id, customer_id, account_id);

CREATE TABLE environment_management.bootstrap_execution_lineages (
    lineage_id varchar(36) PRIMARY KEY CHECK (lineage_id ~ '^BBL-[a-f0-9]{32}$'),
    account_id varchar(12) NOT NULL UNIQUE CHECK (account_id ~ '^[0-9]{12}$'),
    customer_id varchar(50) NOT NULL,
    connection_id varchar(36) NOT NULL,
    created_by varchar(100) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    ownership_evidence_sha256 varchar(64) NOT NULL CHECK (ownership_evidence_sha256 ~ '^[a-f0-9]{64}$'),
    UNIQUE (lineage_id, customer_id, account_id, connection_id),
    FOREIGN KEY (connection_id, customer_id, account_id)
        REFERENCES environment_management.cloud_connections(connection_id, customer_id, account_id)
);
-- Never silently release a lineage after failure, offboarding or completion.
-- Adoption/reconciliation must be a separate audited operation and is not
-- implemented by this migration.
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_lineages
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_runs (
    request_id varchar(50) PRIMARY KEY,
    customer_id varchar(50) NOT NULL,
    account_id varchar(12) NOT NULL,
    region varchar(32) NOT NULL,
    connection_id varchar(36) NOT NULL,
    lineage_id varchar(36) NOT NULL UNIQUE,
    request_version bigint NOT NULL CHECK (request_version > 0),
    binding_sha256 varchar(64) NOT NULL UNIQUE CHECK (binding_sha256 ~ '^[a-f0-9]{64}$'),
    module_sha256 varchar(64) NOT NULL CHECK (module_sha256 ~ '^[a-f0-9]{64}$'),
    image_sha256 varchar(64) NOT NULL CHECK (image_sha256 ~ '^[a-f0-9]{64}$'),
    expected_spec_sha256 varchar(64) NOT NULL CHECK (expected_spec_sha256 ~ '^[a-f0-9]{64}$'),
    terraform_version varchar(20) NOT NULL CHECK (terraform_version ~ '^[0-9]+[.][0-9]+[.][0-9]+$'),
    status varchar(32) NOT NULL DEFAULT 'AWAITING_PLAN_AUTHORIZATION' CHECK (status IN (
        'AWAITING_PLAN_AUTHORIZATION', 'READY_TO_PLAN', 'PLAN_STARTING', 'PLAN_RUNNING',
        'PLAN_READY', 'AWAITING_APPLY_AUTHORIZATION', 'READY_TO_APPLY', 'APPLY_STARTING',
        'APPLY_RUNNING', 'VERIFY_REQUIRED', 'COMPLETED', 'REJECTED', 'FAILED', 'RECONCILIATION_REQUIRED'
    )),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    initiated_by varchar(100) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (request_id, customer_id, account_id, region)
        REFERENCES environment_management.bootstrap_remediation_requests(request_id, customer_id, account_id, region),
    FOREIGN KEY (lineage_id, customer_id, account_id, connection_id)
        REFERENCES environment_management.bootstrap_execution_lineages(lineage_id, customer_id, account_id, connection_id)
);
-- The ledger accepts a single monotonic transition. The application will
-- additionally enforce the actor, live grant, immutable certificate, build ID
-- and evidence-specific preconditions while holding the same account lock.
CREATE FUNCTION environment_management.guard_bootstrap_execution_run() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Bootstrap run cannot be deleted';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['status','version','updated_at']) <>
       (to_jsonb(OLD) - ARRAY['status','version','updated_at'])
       OR NEW.version <> OLD.version + 1 OR NEW.updated_at < OLD.updated_at THEN
        RAISE EXCEPTION 'Bootstrap execution binding or version cannot change';
    END IF;
    IF NOT (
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
CREATE TRIGGER monotonic BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_runs
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_bootstrap_execution_run();

CREATE TABLE environment_management.bootstrap_execution_certificates (
    request_id varchar(50) PRIMARY KEY REFERENCES environment_management.bootstrap_execution_runs,
    certificate_sha256 varchar(64) NOT NULL UNIQUE CHECK (certificate_sha256 ~ '^[a-f0-9]{64}$'),
    plan_sha256 varchar(64) NOT NULL CHECK (plan_sha256 ~ '^[a-f0-9]{64}$'),
    plan_json_sha256 varchar(64) NOT NULL CHECK (plan_json_sha256 ~ '^[a-f0-9]{64}$'),
    managed_policy_sha256 varchar(64) NOT NULL CHECK (managed_policy_sha256 ~ '^[a-f0-9]{64}$'),
    artifact_version text NOT NULL CHECK (length(artifact_version) BETWEEN 1 AND 1024 AND artifact_version <> 'null'),
    resource_count integer NOT NULL CHECK (resource_count > 0),
    plan_actor varchar(100) NOT NULL,
    certified_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > certified_at AND expires_at <= certified_at + interval '1 hour'),
    UNIQUE (request_id, certificate_sha256)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_certificates
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_approvals (
    request_id varchar(50) PRIMARY KEY,
    certificate_sha256 varchar(64) NOT NULL,
    approved_by varchar(100) NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT now(),
    decision_reason text NOT NULL CHECK (length(decision_reason) BETWEEN 1 AND 2000),
    FOREIGN KEY (request_id, certificate_sha256)
        REFERENCES environment_management.bootstrap_execution_certificates(request_id, certificate_sha256)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_approvals
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_grants (
    request_id varchar(50) NOT NULL REFERENCES environment_management.bootstrap_execution_runs,
    phase varchar(5) NOT NULL CHECK (phase IN ('PLAN','APPLY')),
    role_arn text NOT NULL,
    role_id text NOT NULL,
    policy_sha256 varchar(64) NOT NULL CHECK (policy_sha256 ~ '^[a-f0-9]{64}$'),
    verified_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (request_id, phase),
    CHECK (expires_at > verified_at AND expires_at <= verified_at + interval '1 hour'),
    UNIQUE (role_id)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_grants
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_attempts (
    request_id varchar(50) NOT NULL REFERENCES environment_management.bootstrap_execution_runs,
    phase varchar(5) NOT NULL CHECK (phase IN ('PLAN','APPLY')),
    attempt_id varchar(36) NOT NULL UNIQUE CHECK (attempt_id ~ '^BBA-[a-f0-9]{32}$'),
    initiated_by varchar(100) NOT NULL,
    dispatch_sha256 varchar(64) NOT NULL CHECK (dispatch_sha256 ~ '^[a-f0-9]{64}$'),
    input_sha256 varchar(64) NOT NULL CHECK (input_sha256 ~ '^[a-f0-9]{64}$'),
    input_version text NOT NULL CHECK (length(input_version) BETWEEN 1 AND 1024 AND input_version <> 'null'),
    project_arn text NOT NULL,
    worker_role_arn text NOT NULL,
    image_uri text NOT NULL,
    buildspec_sha256 varchar(64) NOT NULL CHECK (buildspec_sha256 ~ '^[a-f0-9]{64}$'),
    intent_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (request_id, phase)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_attempts
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_builds (
    attempt_id varchar(36) PRIMARY KEY REFERENCES environment_management.bootstrap_execution_attempts(attempt_id),
    build_arn text NOT NULL UNIQUE,
    bound_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_builds
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_results (
    attempt_id varchar(36) PRIMARY KEY REFERENCES environment_management.bootstrap_execution_builds(attempt_id),
    result_sha256 varchar(64) NOT NULL CHECK (result_sha256 ~ '^[a-f0-9]{64}$'),
    artifact_version text NOT NULL CHECK (length(artifact_version) BETWEEN 1 AND 1024 AND artifact_version <> 'null'),
    observed_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_results
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

CREATE TABLE environment_management.bootstrap_execution_events (
    request_id varchar(50) NOT NULL REFERENCES environment_management.bootstrap_execution_runs,
    version bigint NOT NULL CHECK (version > 0),
    event varchar(50) NOT NULL,
    actor varchar(100) NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    -- Store the redacted outcome digest, not Terraform JSON, state, credentials,
    -- role trust documents, secret values, or presigned URLs.
    evidence_sha256 varchar(64) NOT NULL CHECK (evidence_sha256 ~ '^[a-f0-9]{64}$'),
    PRIMARY KEY (request_id, version)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_events
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();

REVOKE ALL ON environment_management.bootstrap_execution_lineages,
    environment_management.bootstrap_execution_runs, environment_management.bootstrap_execution_certificates,
    environment_management.bootstrap_execution_approvals, environment_management.bootstrap_execution_grants,
    environment_management.bootstrap_execution_attempts, environment_management.bootstrap_execution_builds,
    environment_management.bootstrap_execution_results,
    environment_management.bootstrap_execution_events FROM PUBLIC;

-- Platform administrator registered, externally verified legacy retirement evidence.
-- No runtime principal may insert or amend the authority record. A separate
-- authenticated Architect review is still mandatory, and all live checks stay.
CREATE TABLE environment_management.bootstrap_legacy_retirements (
    request_id varchar(50) PRIMARY KEY,
    account_id varchar(12) NOT NULL UNIQUE CHECK (account_id ~ '^[0-9]{12}$'),
    customer_id varchar(50) NOT NULL,
    region varchar(32) NOT NULL,
    connection_id varchar(36) NOT NULL,
    previous_connection_id varchar(36) NOT NULL REFERENCES environment_management.cloud_connections(connection_id),
    request_version bigint NOT NULL CHECK (request_version > 0),
    receipt_sha256 varchar(64) NOT NULL UNIQUE CHECK (receipt_sha256 ~ '^[a-f0-9]{64}$'),
    state_sha256 varchar(64) NOT NULL CHECK (state_sha256 ~ '^[a-f0-9]{64}$'),
    kms_key_arn text NOT NULL,
    custodian_actor varchar(100) NOT NULL CHECK (length(custodian_actor)>0),
    registered_by text NOT NULL DEFAULT session_user,
    registered_at timestamptz NOT NULL DEFAULT now(),
    CHECK (previous_connection_id <> connection_id),
    FOREIGN KEY (request_id, customer_id, account_id, region)
        REFERENCES environment_management.bootstrap_remediation_requests (request_id,customer_id,account_id,region),
    FOREIGN KEY (connection_id,customer_id,account_id)
        REFERENCES environment_management.cloud_connections (connection_id,customer_id,account_id)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_legacy_retirements
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();
REVOKE ALL ON environment_management.bootstrap_legacy_retirements FROM PUBLIC;

-- Immutable request context and private versioned secret references. Never
-- persist raw external IDs, signed URLs, role credentials or Terraform binary.
CREATE TABLE environment_management.bootstrap_execution_inputs (
    request_id varchar(50) PRIMARY KEY REFERENCES environment_management.bootstrap_execution_runs,
    kms_key_arn text NOT NULL,
    provisioning_secret jsonb NOT NULL CHECK (jsonb_typeof(provisioning_secret)='object'),
    release jsonb NOT NULL CHECK (jsonb_typeof(release)='object'),
    ownership_proof jsonb CHECK (ownership_proof IS NULL OR jsonb_typeof(ownership_proof)='object')
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_inputs
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();
CREATE TABLE environment_management.bootstrap_execution_authorizations (
    request_id varchar(50) REFERENCES environment_management.bootstrap_execution_runs,
    phase varchar(5) NOT NULL CHECK (phase IN ('PLAN','APPLY')),
    grant_secret jsonb NOT NULL CHECK (jsonb_typeof(grant_secret)='object'),
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > issued_at AND expires_at <= issued_at + interval '1 hour'),
    template_sha256 varchar(64) NOT NULL CHECK (template_sha256 ~ '^[a-f0-9]{64}$'),
    PRIMARY KEY(request_id, phase)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.bootstrap_execution_authorizations
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();
REVOKE ALL ON environment_management.bootstrap_execution_inputs,
    environment_management.bootstrap_execution_authorizations FROM PUBLIC;
DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['navigan_api','navigan_prod_api'] LOOP
        IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
            EXECUTE format('GRANT SELECT, INSERT ON environment_management.bootstrap_execution_lineages,
                environment_management.bootstrap_execution_runs,
                environment_management.bootstrap_execution_certificates,
                environment_management.bootstrap_execution_approvals,
                environment_management.bootstrap_execution_grants,
                environment_management.bootstrap_execution_attempts,
                environment_management.bootstrap_execution_builds,
                environment_management.bootstrap_execution_results,
                environment_management.bootstrap_execution_events,
                environment_management.bootstrap_execution_inputs,
                environment_management.bootstrap_execution_authorizations TO %I',role_name);
            EXECUTE format('REVOKE ALL ON environment_management.bootstrap_legacy_retirements FROM %I',role_name);
            EXECUTE format('GRANT SELECT ON environment_management.bootstrap_legacy_retirements TO %I',role_name);
            EXECUTE format('GRANT UPDATE (status,version,updated_at) ON environment_management.bootstrap_execution_runs TO %I',role_name);
        END IF;
    END LOOP;
END $$;
COMMIT;
