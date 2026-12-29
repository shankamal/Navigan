BEGIN;
-- Preserve completed offboarding rows and their immutable history. Only a
-- current registration reserves this customer's account or its verified owner.
ALTER TABLE environment_management.cloud_connections
    ADD COLUMN reconnect_after varchar(36) REFERENCES environment_management.cloud_connections(connection_id),
    DROP CONSTRAINT cloud_connections_customer_id_account_id_key;
CREATE UNIQUE INDEX cloud_connections_current_customer_account
    ON environment_management.cloud_connections(customer_id,account_id) WHERE status<>'OFFBOARDED';
DROP INDEX environment_management.cloud_connections_verified_account;
CREATE UNIQUE INDEX cloud_connections_verified_account
    ON environment_management.cloud_connections(account_id)
    WHERE status NOT IN ('PENDING','OFFBOARDED');
COMMIT;
