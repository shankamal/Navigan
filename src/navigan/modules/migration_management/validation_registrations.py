"""Read target validator registrations from server-owned cluster records."""

import os
import re
from hashlib import sha256

from .artifact_workspace import canonical


def registry_enabled():
    return os.environ.get('MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED') == 'true'


def read_registration(db, migration):
    """Return the current registration and its gate result for the selected target."""
    target = migration.get('target_configuration') or {}
    target_id = target.get('clusterId')
    if migration.get('target_platform') != 'EKS' or not target_id:
        return None, 'VALIDATION_TARGET_ADAPTER_UNAVAILABLE'
    row = db.execute(
        """SELECT r.target_cluster_id, r.customer_id, r.environment_id, r.environment_approved_version,
                  r.adapter, r.revision, r.executor_identity_digest, r.allowed_namespaces, r.status, r.binding_digest,
                  r.approved_at <= clock_timestamp() AND r.readiness_expires_at > clock_timestamp()
                      AND r.heartbeat_expires_at > clock_timestamp() AS evidence_current
           FROM migration_management.target_validator_registrations r
           JOIN cluster_management.clusters c ON c.cluster_id = r.target_cluster_id
               AND c.customer_id = r.customer_id AND c.environment_id = r.environment_id
               AND c.environment_approved_version = r.environment_approved_version AND c.platform = r.adapter
           WHERE r.target_cluster_id = %s AND r.customer_id = %s AND r.adapter = %s
               AND c.environment_id = %s AND c.environment_approved_version = %s AND c.cluster_name = %s
               AND c.status = 'ACTIVE' AND COALESCE(c.workflow->>'ownershipStatus', '') <> 'ARCHIVED'""",
        [target_id, migration['customer_id'], migration['target_platform'],
         target.get('environmentId'), target.get('environmentApprovedVersion'), target.get('clusterName')],
    ).fetchone()
    if not row:
        return None, 'VALIDATION_EXECUTOR_NOT_REGISTERED'
    if row['status'] != 'ENABLED':
        return None, 'VALIDATION_EXECUTOR_NOT_ENABLED'
    if not row['evidence_current']:
        return None, 'VALIDATION_EXECUTOR_EVIDENCE_STALE'
    namespaces = row['allowed_namespaces']
    if (not namespaces or any(
            not isinstance(ns, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', ns)
            or ns in {'kube-system', 'kube-public', 'kube-node-lease'} for ns in namespaces)
            or len(namespaces) != len(set(namespaces))):
        return None, 'VALIDATION_EXECUTOR_NAMESPACE_SCOPE_INVALID'
    return {**row, 'allowed_namespaces': sorted(namespaces)}, None


def registration_digest(registration):
    """Seal stable authorization facts. Renewed evidence does not change the binding."""
    if registration.get('binding_digest'):
        return registration['binding_digest']
    fields = (
        'target_cluster_id', 'customer_id', 'environment_id', 'environment_approved_version',
        'adapter', 'revision', 'executor_identity_digest', 'allowed_namespaces',
    )
    return sha256(canonical({field: registration[field] for field in fields})).hexdigest()


def registration_matches(registration, context):
    return bool(
        registration and registration['target_cluster_id'] == context.get('targetClusterId')
        and registration['customer_id'] == context.get('customerId')
        and registration['adapter'] == context.get('targetPlatform')
        and registration_digest(registration) == context.get('executorRegistrationDigest')
    )
