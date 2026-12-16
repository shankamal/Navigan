BEGIN;

-- Capture a comparison point only for new assessments observed at the exact
-- recorded revision. Never infer historical evidence from a later report.
ALTER TABLE migration_management.migration_target_assessments
    ADD COLUMN worker_evidence_hash bytea;

-- Conservative superset of _build_target_snapshot inputs. Ignore workload
-- telemetry, but retain identities, order, node scheduling and storage data.
CREATE FUNCTION migration_management.worker_inventory_hash(resources jsonb, metrics jsonb)
RETURNS bytea LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
    SELECT sha256(convert_to(jsonb_build_array(
        (SELECT jsonb_agg(jsonb_build_array(
             item->'kind',item->'namespace',item->'name',
             item->'allocatableCpu',item->'allocatableMemory',item->'unschedulable',
             item->'taintCount',item->'nodeLabels',item->'nodeTaints',
             item->'provisioner',item->'volumeBindingMode',item->'reclaimPolicy'
         ) ORDER BY ord) FROM jsonb_array_elements(resources) WITH ORDINALITY AS r(item,ord)),
        (SELECT jsonb_object_agg(key,value) FROM jsonb_each(metrics)
          WHERE key ~ '^(api|discoveryStatus_|storageClassDiscoveryStatus|csiDriverDiscoveryStatus)')
    )::text,'UTF8'))
$$;

CREATE FUNCTION migration_management.capture_worker_inventory()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    snap jsonb := NEW.target_snapshot;
BEGIN
    NEW.worker_evidence_hash := NULL;
    IF NEW.evidence_level='CONNECTOR_RUNTIME_INVENTORY'
       AND snap->>'source'='CLUSTER_MANAGEMENT_CONNECTOR'
       AND snap->>'evidenceLevel'=NEW.evidence_level
       AND snap->'coverageComplete'='false'::jsonb
       AND snap->>'naviganClusterId'=NEW.target_cluster_id THEN
        SELECT migration_management.worker_inventory_hash(r.resources,r.metrics)
          INTO NEW.worker_evidence_hash
          FROM cluster_management.cluster_runtime_inventories r
          JOIN cluster_management.clusters k USING (cluster_id)
         WHERE r.cluster_id=NEW.target_cluster_id AND r.connector_id=snap->>'connectorId'
           AND r.source_revision::text=snap->>'sourceRevision'
           AND r.observed_at=(snap->>'observedAt')::timestamptz
           AND r.expires_at=(snap->>'expiresAt')::timestamptz
           AND r.expires_at=(snap->>'inventoryExpiresAt')::timestamptz
           AND r.status=snap->>'inventoryStatus' AND k.status=snap->>'clusterStatus'
           AND k.platform=snap->>'platform' AND k.cluster_name=snap->>'clusterName';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION migration_management.capture_worker_inventory() FROM PUBLIC;
CREATE TRIGGER capture_worker_inventory BEFORE INSERT
ON migration_management.migration_target_assessments
FOR EACH ROW EXECUTE FUNCTION migration_management.capture_worker_inventory();

-- Keep the original snapshot in the worker response and the legacy path exact.
CREATE OR REPLACE VIEW migration_management.validation_worker_context_internal AS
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
    SELECT target_cluster_id, assessment_version, target_snapshot, worker_evidence_hash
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
  AND r.expires_at > clock_timestamp()
  AND (
      (r.source_revision::text = a.target_snapshot ->> 'sourceRevision'
       AND r.observed_at = (a.target_snapshot ->> 'observedAt')::timestamptz
       AND r.expires_at = (a.target_snapshot ->> 'expiresAt')::timestamptz)
      OR (p.context->>'executorRegistrationDigest' IS NOT NULL
          AND a.worker_evidence_hash IS NOT NULL
          AND r.source_revision > (a.target_snapshot->>'sourceRevision')::numeric
          AND r.observed_at > (a.target_snapshot->>'observedAt')::timestamptz
          AND r.observed_at <= clock_timestamp()
          AND (a.target_snapshot->>'expiresAt')::timestamptz > clock_timestamp()
          AND k.cluster_name=a.target_snapshot->>'clusterName'
          AND k.status=a.target_snapshot->>'clusterStatus'
          AND r.status=a.target_snapshot->>'inventoryStatus'
          AND a.worker_evidence_hash=migration_management.worker_inventory_hash(r.resources,r.metrics))
  );

COMMIT;
