BEGIN;

CREATE TABLE migration_management.validation_plan_inputs (
    plan_id varchar(40) PRIMARY KEY REFERENCES migration_management.validation_plans(plan_id),
    task_inputs jsonb NOT NULL CHECK (jsonb_typeof(task_inputs) = 'object')
);

CREATE TABLE migration_management.validation_job_evidence (
    job_id varchar(40) NOT NULL REFERENCES migration_management.validation_jobs(job_id),
    task_id varchar(128) NOT NULL CHECK (task_id ~ '^[A-Za-z0-9_-]+$'),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    PRIMARY KEY (job_id, task_id)
);

CREATE VIEW migration_management.validation_worker_context AS
SELECT p.plan_id, m.version AS migration_version, m.planning_draft,
       m.target_configuration, a.target_snapshot,
       jsonb_build_object(
           'cluster_id', k.cluster_id, 'cluster_name', k.cluster_name,
           'customer_id', k.customer_id, 'environment_id', k.environment_id,
           'environment_approved_version', k.environment_approved_version,
           'platform', k.platform, 'connectorId', r.connector_id
       ) AS target_identity,
       COALESCE(s.delivery_configuration -> 'deploymentDiscovery', '{}'::jsonb) AS source_discovery,
       w.manifest -> 'artifacts' AS manifest_artifacts, w.bucket_name,
       w.workspace_id
FROM migration_management.validation_plans p
JOIN migration_management.migrations m ON m.migration_id = p.migration_id
JOIN migration_management.source_clusters s
  ON s.source_cluster_id = m.source_configuration ->> 'sourceClusterId'
  AND s.customer_id = m.customer_id
JOIN migration_management.artifact_workspaces w
  ON w.workspace_id = p.context ->> 'workspaceId'
  AND w.migration_id = m.migration_id AND w.customer_id = m.customer_id
  AND w.source_cluster_id = s.source_cluster_id
JOIN LATERAL (
    SELECT inventory_digest, inventory_version
    FROM migration_management.migration_source_inventories
    WHERE migration_id = m.migration_id ORDER BY inventory_version DESC LIMIT 1
) i ON i.inventory_digest = w.inventory_digest
   AND i.inventory_digest = p.context ->> 'sourceInventoryDigest'
   AND (COALESCE(w.manifest ->> 'storageLayoutVersion', '1') <> '2'
        OR i.inventory_version = w.inventory_version)
JOIN LATERAL (
    SELECT assessment_version, inventory_digest
    FROM migration_management.migration_assessments
    WHERE migration_id = m.migration_id ORDER BY assessment_version DESC LIMIT 1
) assessment ON assessment.inventory_digest = i.inventory_digest
JOIN LATERAL (
    SELECT target_cluster_id, assessment_version, target_snapshot
    FROM migration_management.migration_target_assessments
    WHERE migration_id = m.migration_id ORDER BY created_at DESC, id DESC LIMIT 1
) a ON a.assessment_version = assessment.assessment_version
   AND a.assessment_version::text = p.context ->> 'assessmentVersion'
JOIN cluster_management.clusters k ON k.cluster_id = a.target_cluster_id
    AND k.cluster_id = m.target_configuration ->> 'clusterId'
    AND k.customer_id = m.customer_id AND k.platform = 'EKS' AND k.status = 'ACTIVE'
JOIN cluster_management.cluster_runtime_inventories r ON r.cluster_id = k.cluster_id
JOIN cluster_management.cluster_connectors c
  ON c.connector_id = r.connector_id AND c.cluster_id = k.cluster_id AND c.status = 'ACTIVE'
WHERE p.status = 'QUEUED' AND p.target_platform = 'EKS'
  AND m.status IN ('ASSESSMENT_READY', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', 'REJECTED')
  AND NOT EXISTS (
      SELECT 1 FROM migration_management.migration_audit_log deleted
      WHERE deleted.migration_id = m.migration_id AND deleted.action = 'MIGRATION_DELETED'
  )
  AND NOT EXISTS (
      SELECT 1 FROM migration_management.workspace_collection_jobs j
      WHERE j.workspace_id = w.workspace_id AND j.status IN ('QUEUED', 'RUNNING')
  )
  AND COALESCE(k.workflow ->> 'ownershipStatus', '') <> 'ARCHIVED'
  AND r.connector_id = a.target_snapshot ->> 'connectorId'
  AND r.source_revision::text = a.target_snapshot ->> 'sourceRevision'
  AND r.observed_at = (a.target_snapshot ->> 'observedAt')::timestamptz
  AND r.expires_at = (a.target_snapshot ->> 'expiresAt')::timestamptz
  AND r.expires_at > clock_timestamp();

REVOKE ALL ON migration_management.validation_plan_inputs,
    migration_management.validation_job_evidence,
    migration_management.validation_worker_context FROM PUBLIC;

COMMIT;
