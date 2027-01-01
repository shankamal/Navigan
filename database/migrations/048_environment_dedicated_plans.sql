BEGIN;

-- Only a new, explicitly requested planning preview has an environment scope.
-- Existing account bootstrap requests and their immutable lineage stay intact.
ALTER TABLE environment_management.bootstrap_remediation_requests
    ADD COLUMN dedicated_environment varchar(150),
    ADD COLUMN dedicated_connection_id varchar(36),
    ADD CONSTRAINT dedicated_plan_scope CHECK (
        (dedicated_environment IS NULL AND dedicated_connection_id IS NULL) OR
        (dedicated_environment IS NOT NULL AND btrim(dedicated_environment) <> ''
         AND dedicated_connection_id IS NOT NULL)),
    ADD FOREIGN KEY (dedicated_connection_id,customer_id,account_id)
        REFERENCES environment_management.cloud_connections(connection_id,customer_id,account_id);
CREATE UNIQUE INDEX open_dedicated_plan_per_environment
    ON environment_management.bootstrap_remediation_requests
        (customer_id,account_id,region,dedicated_environment)
    WHERE dedicated_environment IS NOT NULL AND status IN ('REQUESTED','APPROVED','PLAN_RUNNING');

-- Reserve account-wide setup exactly once. A planning-only lineage instead binds
-- to one new BRQ, with no possible transition to execution or shared state.
ALTER TABLE environment_management.bootstrap_execution_lineages
    ADD COLUMN plan_request_id varchar(50) UNIQUE
        REFERENCES environment_management.bootstrap_remediation_requests(request_id);
CREATE UNIQUE INDEX bootstrap_account_owner
    ON environment_management.bootstrap_execution_lineages(account_id) WHERE plan_request_id IS NULL;
ALTER TABLE environment_management.bootstrap_execution_lineages
    DROP CONSTRAINT bootstrap_execution_lineages_account_id_key;

CREATE FUNCTION environment_management.guard_dedicated_plan() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    dedicated boolean;
    plan_id text;
BEGIN
    SELECT r.dedicated_environment IS NOT NULL, l.plan_request_id INTO STRICT dedicated, plan_id
    FROM environment_management.bootstrap_remediation_requests r
    JOIN environment_management.bootstrap_execution_lineages l ON l.lineage_id=NEW.lineage_id
    WHERE r.request_id=NEW.request_id AND
          (r.dedicated_environment IS NULL OR r.dedicated_connection_id=NEW.connection_id);
    IF (dedicated AND (plan_id IS DISTINCT FROM NEW.request_id OR NEW.status NOT IN
        ('AWAITING_PLAN_AUTHORIZATION','READY_TO_PLAN','PLAN_STARTING','PLAN_RUNNING',
         'PLAN_READY','FAILED','RECONCILIATION_REQUIRED')))
       OR (NOT dedicated AND plan_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Invalid dedicated plan binding or transition';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER dedicated_plan_only BEFORE INSERT OR UPDATE
    ON environment_management.bootstrap_execution_runs
    FOR EACH ROW EXECUTE FUNCTION environment_management.guard_dedicated_plan();

CREATE FUNCTION environment_management.preserve_plan_scope() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.dedicated_environment IS DISTINCT FROM OLD.dedicated_environment OR
       NEW.dedicated_connection_id IS DISTINCT FROM OLD.dedicated_connection_id OR
       (OLD.dedicated_environment IS NOT NULL AND
        (NEW.customer_id,NEW.account_id,NEW.region,NEW.discovery_role_arn,NEW.desired_resources,
         NEW.missing_resources,NEW.requested_actions,NEW.requested_by) IS DISTINCT FROM
        (OLD.customer_id,OLD.account_id,OLD.region,OLD.discovery_role_arn,OLD.desired_resources,
         OLD.missing_resources,OLD.requested_actions,OLD.requested_by)) THEN
        RAISE EXCEPTION 'Dedicated plan scope is immutable';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER immutable_plan_scope BEFORE UPDATE
    ON environment_management.bootstrap_remediation_requests
    FOR EACH ROW EXECUTE FUNCTION environment_management.preserve_plan_scope();
COMMIT;
