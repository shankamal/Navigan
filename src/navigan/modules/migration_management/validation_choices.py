"""Read-only, tenant-scoped choices for the guided target assessment."""
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait

from navigan.shared.errors import ApiError

from .artifact_workspace import read, s3_client, storage_configuration, storage_prefix
from .deployment_sources import image_parts
from .storage_evidence import ACCESS_MODES, VOLUME_MODES, storage_bytes
from .validation_plans import authorize, current_context, read_export_manifest, pinned_reader
from .validation_integration import reviewed_exclusions
from .validation_preparation import PreparationError, verify_export
from .validation_scope import resource_key
from .validation_target_preview import deployment_policy, target_registration


def saved_export_ids(db, migration_id, workspace_id):
    # The export action already records its receipt. Read only the identifier,
    # never the stored download URL or the rest of the idempotency response.
    rows = db.execute("""
        WITH candidates AS (
            SELECT response #>> '{body,exportId}' AS export_id, created_at
            FROM platform.idempotency
            WHERE operation = %s AND response #>> '{body,workspaceId}' = %s
            UNION ALL
            SELECT context #>> '{sourcePreparation,exportId}', created_at
            FROM migration_management.validation_plans
            WHERE migration_id = %s AND context->>'workspaceId' = %s
        )
        SELECT export_id FROM candidates WHERE export_id ~ '^EXP-[a-f0-9]{32}$'
        GROUP BY export_id ORDER BY max(created_at) DESC, export_id LIMIT 12
    """, [f'POST /api/v1/migrations/{migration_id}/artifact-workspaces/{workspace_id}/exports',
          workspace_id, migration_id, workspace_id]).fetchall()
    return [row['export_id'] for row in rows]


def claim_candidates(resources, selected):
    # Other inventory entries can omit resource identities, such as node names.
    storage_resources = [r for r in resources if r.get('kind') in {'StatefulSet', 'PersistentVolumeClaim'}]
    identities = Counter(resource_key(r) for r in storage_resources)
    templates = [(r['namespace'], r['name'], template) for r in storage_resources
                 if r.get('kind') == 'StatefulSet' and resource_key(r) in selected
                 and identities[resource_key(r)] == 1
                 for template in (r.get('volumeClaimTemplateNames') or [])]
    candidates = []
    for claim in storage_resources:
        key = resource_key(claim)
        if (claim.get('kind') != 'PersistentVolumeClaim' or key not in selected or identities[key] != 1
                or storage_bytes(claim.get('requestedStorage')) is None or claim.get('dataSourceKind')
                or (claim.get('volumeMode') or 'Filesystem') not in VOLUME_MODES
                or not claim.get('accessModes') or not set(claim['accessModes']) <= ACCESS_MODES):
            continue
        for namespace, sts, template in templates:
            if namespace != claim.get('namespace'):
                continue
            prefix = f'{template}-{sts}-'
            name = claim['name']
            if not name.startswith(prefix):
                continue
            ordinal = name[len(prefix):]
            if not re.fullmatch(r'0|[1-9][0-9]{0,9}', ordinal) or int(ordinal) > 2147483647:
                continue
            candidates.append(dict(namespace=namespace, statefulSet=sts, template=template, sourceClaim=name,
                                   ordinal=int(ordinal), requestedStorage=claim['requestedStorage']))
    return candidates


def image_choices(artifacts, selected, repositories):
    references = {artifact['source']['reference'] for artifact in artifacts
                  if artifact['kind'] == 'IMAGE' and artifact['status'] == 'COLLECTED'
                  and any(resource_key(link) in selected for link in artifact.get('workloads', []))}
    result = []
    for reference in sorted(references):
        source = image_parts(reference)
        same_repository = source['registry'] + '/' + source['repository']
        matches = [repo for repo in repositories if image_parts(repo)['repository'] == source['repository']]
        suggestion = same_repository if same_repository in repositories else matches[0] if len(matches) == 1 else None
        result.append(dict(sourceImage=reference, suggestedRepository=suggestion))
    return result


def get_choices(service, identifier, workspace_id, export_id=None):
    if (not re.fullmatch(r'AWS-[a-f0-9]{32}', workspace_id)
            or (export_id is not None and not re.fullmatch(r'EXP-[a-f0-9]{32}', export_id))):
        raise ApiError(400, 'VALIDATION_CHOICES_INVALID', 'Select a valid workspace and export.')
    migration = authorize(service, identifier, 'create')
    if os.environ.get('MIGRATION_TARGET_PREPARATION_ENABLED') != 'true':
        raise ApiError(404, 'ROUTE_NOT_FOUND', 'Endpoint not found.')
    context = {**current_context(service, migration, workspace_id), 'migrationId': identifier}
    workspace = read(service, identifier, workspace_id)
    artifacts = workspace['artifacts']
    if ('ARTIFACT_COLLECTION_INCOMPLETE' in context['preparationBlockers']
            or any(job['status'] in {'QUEUED', 'RUNNING'} for job in workspace.get('jobs', []))):
        raise ApiError(409, 'VALIDATION_ARTIFACTS_INCOMPLETE', 'Finish collection before selecting an export.')
    try:
        _, target = target_registration(service, migration, context)
        _, repositories = deployment_policy(target)
    except PreparationError as error:
        raise ApiError(409, str(error), 'Verify the target registration and its destination repository policy.') from None
    bucket, kms_key, owner = storage_configuration()
    prefix = storage_prefix(migration['customer_id'], identifier, workspace_id, workspace)
    client = s3_client(fast=True)

    def eligible(candidate):
        try:
            export, _ = read_export_manifest(client, workspace, candidate, bucket=bucket, kms_key=kms_key,
                                             owner=owner, prefix=prefix)
            verify_export(export, context, artifacts)
            by_id = {item['artifactId']: item for item in artifacts}
            if any(item.get('source') != by_id[item['artifactId']].get('source')
                   or item.get('workloads') != by_id[item['artifactId']].get('workloads')
                   for item in export['artifacts']):
                return None
            return export
        except (ApiError, PreparationError):
            return None

    deadline = time.monotonic() + 12
    ids = saved_export_ids(service.repo.db, identifier, workspace_id)
    if export_id and export_id not in ids:
        ids = [export_id, *ids]
    workers = ThreadPoolExecutor(max_workers=6)
    try:
        checks = [workers.submit(eligible, candidate) for candidate in ids]
        done, pending = wait(checks, timeout=9)
        if pending:
            raise ApiError(503, 'VALIDATION_CHOICES_TIMEOUT', 'Export verification timed out. Retry or enter an export ID.')
        exports = [result for check in checks if check in done and (result := check.result()) is not None]
    finally:
        workers.shutdown(wait=False, cancel_futures=True)
    exports.sort(key=lambda export: (export.get('createdAt') or '', export['exportId']), reverse=True)
    chosen = next((export for export in exports if export['exportId'] == export_id), None) if export_id else (
        exports[0] if exports else None
    )
    if export_id and chosen is None:
        raise ApiError(409, 'VALIDATION_EXPORT_UNAVAILABLE', 'The export no longer matches this workspace and scope.')
    inventory = service.repo.get_source_inventory(identifier).get('inventory') or {}
    if inventory.get('inventoryDigest') != context['sourceInventoryDigest']:
        raise ApiError(409, 'VALIDATION_SCOPE_STALE', 'Source inventory changed. Refresh the saved scope.')
    planned = migration['planning_draft']['resources']
    excluded = set()
    if chosen:
        try:
            _, excluded = reviewed_exclusions(chosen, artifacts, planned,
                pinned_reader(client, bucket, prefix, owner, kms_key, deadline))
        except PreparationError as error:
            if str(error) == 'SOURCE_PREPARATION_BUDGET_EXCEEDED':
                raise ApiError(503, 'VALIDATION_CHOICES_TIMEOUT', 'Job review verification timed out. Retry.') from None
            raise ApiError(409, 'VALIDATION_JOB_REVIEW_INVALID',
                           'Check historical Job receipts and parent CronJobs in Files & images.') from None
    selected = {resource_key(r) for r in planned
                if r.get('treatment') in {'MIGRATE', 'RECREATE'}}
    workloads = sum(r.get('treatment') == 'MIGRATE' and not r.get('dependency') for r in planned)
    return dict(
        replaySummary=dict(selected=workloads, excluded=len(excluded), eligible=workloads-len(excluded)) if chosen else None,
        exports=[dict(exportId=export['exportId'], createdAt=export.get('createdAt')) for export in exports],
        selectedExportId=chosen['exportId'] if chosen else None, repositories=repositories,
        images=image_choices(chosen['artifacts'], selected - excluded, repositories) if chosen else [],
        claimCandidates=claim_candidates(inventory.get('resources') or [], selected),
    )
