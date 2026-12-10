BEGIN;

CREATE TABLE migration_management.target_validator_registrations (
    target_cluster_id varchar(50) PRIMARY KEY REFERENCES cluster_management.clusters(cluster_id),
    customer_id varchar(50) NOT NULL REFERENCES customer_management.customers(customer_id),
    environment_id varchar(50) NOT NULL,
    environment_approved_version bigint NOT NULL CHECK (environment_approved_version > 0),
    adapter varchar(40) NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    executor_identity_digest char(64) NOT NULL CHECK (executor_identity_digest ~ '^[a-f0-9]{64}$'),
    allowed_namespaces text[] NOT NULL CHECK (cardinality(allowed_namespaces) BETWEEN 1 AND 100),
    status varchar(16) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'ENABLED', 'DISABLED')),
    approved_at timestamptz,
    readiness_expires_at timestamptz,
    heartbeat_expires_at timestamptz,
    CHECK (
        status <> 'ENABLED' OR
        (approved_at IS NOT NULL AND readiness_expires_at > approved_at AND heartbeat_expires_at > approved_at
         AND readiness_expires_at IS NOT NULL AND heartbeat_expires_at IS NOT NULL)
    )
);

REVOKE ALL ON migration_management.target_validator_registrations FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'navigan_api') THEN
        GRANT SELECT ON migration_management.target_validator_registrations TO navigan_api;
    END IF;
END $$;

COMMIT;
