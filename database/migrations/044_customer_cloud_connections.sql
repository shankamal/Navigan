BEGIN;
-- Customer-level AWS discovery registration. Only a Secrets Manager reference is
-- persisted; never store STS credentials or the discovery External ID in Aurora.
CREATE TABLE environment_management.cloud_connections (
    connection_id varchar(36) PRIMARY KEY CHECK(connection_id ~ '^CAC-[a-f0-9]{32}$'),
    customer_id varchar(50) NOT NULL REFERENCES customer_management.customers(customer_id),
    account_id varchar(12) NOT NULL CHECK(account_id ~ '^[0-9]{12}$'),
    discovery_role_arn text NOT NULL CHECK(discovery_role_arn = 'arn:aws:iam::'||account_id||':role/NaviganDiscoveryRole'),
    external_id_secret_arn text NOT NULL UNIQUE,
    default_region varchar(32) NOT NULL,
    status text NOT NULL CHECK(status IN ('PENDING','VERIFIED','OFFBOARD_REQUESTED','OFFBOARDING','OFFBOARDED')),
    created_by varchar(100) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    verified_at timestamptz,
    offboarding jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(offboarding)='object'),
    UNIQUE(customer_id,account_id),
    CHECK((status<>'PENDING')=(verified_at IS NOT NULL))
);
-- A verified physical account must not be claimed by a second customer.
CREATE UNIQUE INDEX cloud_connections_verified_account
    ON environment_management.cloud_connections(account_id) WHERE status<>'PENDING';
CREATE TABLE environment_management.cloud_connection_history (
    event_id varchar(36) PRIMARY KEY,
    connection_id varchar(36) NOT NULL REFERENCES environment_management.cloud_connections,
    action text NOT NULL,
    actor varchar(100) NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    evidence jsonb NOT NULL CHECK(jsonb_typeof(evidence)='object')
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON environment_management.cloud_connection_history
    FOR EACH ROW EXECUTE FUNCTION customer_management.reject_mutation();
-- Only identifiers and blocker categories are exposed; no worker credentials,
-- registration bindings, job payloads or evidence are exposed to this API.
CREATE VIEW environment_management.cloud_offboarding_activity AS
 SELECT cluster_id, 'Node group request'::text AS kind FROM cluster_management.cluster_node_group_requests
 WHERE status NOT IN ('ACTIVE','REJECTED','CANCELLED')
 UNION ALL SELECT cluster_id,'Kubernetes upgrade' FROM cluster_management.upgrade_plans
 WHERE status NOT IN ('SUCCEEDED','REJECTED','CANCELLED')
 UNION ALL SELECT cluster_id,'Utility upgrade' FROM cluster_management.utility_upgrade_plans
 WHERE status NOT IN ('SUCCEEDED','REJECTED','CANCELLED')
 UNION ALL SELECT cluster_id,'Connector installation' FROM cluster_management.cluster_connectors
 WHERE status IN ('ENROLLED','ACTIVE','STALE') AND installation_status IN ('REQUESTED','RUNNING')
 UNION ALL SELECT cluster_id,'Access reconciliation' FROM cluster_management.cluster_access_reconciliations
 WHERE status IN ('PENDING','RUNNING')
 UNION ALL SELECT cluster_id,'Web kubectl session' FROM cluster_management.webkubectl_sessions
 WHERE status='ACTIVE' AND expires_at>now()
 UNION ALL SELECT target_cluster_id,'Admission worker registration' FROM migration_management.target_validator_registrations
 WHERE status<>'DISABLED'
 UNION ALL SELECT target_cluster_id,'Staging preflight worker registration' FROM migration_management.target_staging_preflight_registrations
 WHERE status<>'DISABLED'
 UNION ALL SELECT target_cluster_id,'Staging writer registration' FROM migration_management.target_staging_writer_registrations
 WHERE status<>'DISABLED'
 UNION ALL SELECT m.target_configuration->>'clusterId','Migration workflow'
 FROM migration_management.migrations m WHERE m.status NOT IN ('REJECTED','CANCELLED')
 UNION ALL SELECT m.target_configuration->>'clusterId','Admission plan'
 FROM migration_management.validation_plans p JOIN migration_management.migrations m USING(migration_id)
 WHERE p.status NOT IN ('CANCELLED','COMPLETED')
 UNION ALL SELECT m.target_configuration->>'clusterId','Admission job'
 FROM migration_management.validation_jobs j JOIN migration_management.validation_plans p USING(plan_id)
 JOIN migration_management.migrations m USING(migration_id)
 WHERE j.status IN ('QUEUED','RUNNING','CANCEL_REQUESTED','CLEANUP_REQUIRED')
 UNION ALL SELECT target_cluster_id,'Staging preflight job' FROM migration_management.staging_preflight_jobs
 WHERE status IN ('QUEUED','RUNNING')
 UNION ALL SELECT target_cluster_id,'Staging execution' FROM migration_management.staging_execution_plans
 WHERE status NOT IN ('CANCELLED','STAGED')
 UNION ALL SELECT target_cluster_id,'Runtime verification job' FROM migration_management.staging_verification_jobs
 WHERE status IN ('QUEUED','RUNNING');
REVOKE ALL ON environment_management.cloud_connections, environment_management.cloud_connection_history,
 environment_management.cloud_offboarding_activity FROM PUBLIC;

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_api') THEN
        GRANT SELECT, INSERT, UPDATE ON environment_management.cloud_connections TO navigan_api;
        GRANT SELECT, INSERT ON environment_management.cloud_connection_history TO navigan_api;
        GRANT SELECT ON environment_management.cloud_offboarding_activity TO navigan_api;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='navigan_prod_api') THEN
        GRANT SELECT, INSERT, UPDATE ON environment_management.cloud_connections TO navigan_prod_api;
        GRANT SELECT, INSERT ON environment_management.cloud_connection_history TO navigan_prod_api;
        GRANT SELECT ON environment_management.cloud_offboarding_activity TO navigan_prod_api;
    END IF;
END $$;
COMMIT;
