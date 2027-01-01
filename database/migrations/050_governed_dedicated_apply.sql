BEGIN;

-- Opt in only on a new request. Existing previews never acquire execution rights.
ALTER TABLE environment_management.bootstrap_remediation_requests
    ADD COLUMN dedicated_apply boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT dedicated_apply_requires_environment
        CHECK (NOT dedicated_apply OR dedicated_environment IS NOT NULL);

CREATE FUNCTION environment_management.preserve_dedicated_mode() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.dedicated_apply IS DISTINCT FROM OLD.dedicated_apply THEN
        RAISE EXCEPTION 'Dedicated authorization mode is immutable';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER immutable_dedicated_mode BEFORE UPDATE OF dedicated_apply
    ON environment_management.bootstrap_remediation_requests
    FOR EACH ROW EXECUTE FUNCTION environment_management.preserve_dedicated_mode();

CREATE OR REPLACE FUNCTION environment_management.guard_dedicated_plan() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    dedicated boolean;
    executable boolean;
    plan_id text;
BEGIN
    SELECT r.dedicated_environment IS NOT NULL, r.dedicated_apply,l.plan_request_id
    INTO STRICT dedicated,executable,plan_id
    FROM environment_management.bootstrap_remediation_requests r
    JOIN environment_management.bootstrap_execution_lineages l ON l.lineage_id=NEW.lineage_id
    WHERE r.request_id=NEW.request_id AND
          (r.dedicated_environment IS NULL OR r.dedicated_connection_id=NEW.connection_id);
    IF (dedicated AND (plan_id IS DISTINCT FROM NEW.request_id OR (NOT executable AND NEW.status NOT IN
        ('AWAITING_PLAN_AUTHORIZATION','READY_TO_PLAN','PLAN_STARTING','PLAN_RUNNING',
         'PLAN_READY','FAILED','RECONCILIATION_REQUIRED'))))
       OR (NOT dedicated AND plan_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Invalid dedicated plan binding or transition';
    END IF;
    IF dedicated AND executable AND NEW.status IN
        ('AWAITING_APPLY_AUTHORIZATION','READY_TO_APPLY','APPLY_STARTING',
         'APPLY_RUNNING','VERIFY_REQUIRED','COMPLETED') AND NOT EXISTS (
        SELECT 1 FROM environment_management.bootstrap_execution_certificates c
        JOIN environment_management.bootstrap_execution_approvals a
            USING (request_id,approval_cycle,certificate_sha256)
        JOIN environment_management.bootstrap_remediation_requests q USING (request_id)
        WHERE c.request_id=NEW.request_id AND c.approval_cycle=NEW.approval_cycle
          AND q.version=NEW.request_version AND q.status='APPROVED'
          AND a.approved_by NOT IN (c.plan_actor,q.requested_by,NEW.initiated_by)
          AND (NEW.status NOT IN ('AWAITING_APPLY_AUTHORIZATION','READY_TO_APPLY','APPLY_STARTING')
               OR c.expires_at>now())
    ) THEN
        RAISE EXCEPTION 'Missing independent dedicated execution approval';
    END IF;
    RETURN NEW;
END $$;
COMMIT;
