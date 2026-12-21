"""Runtime validation planning foundation; no cluster mutations or execution."""
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
import time
import uuid

from pydantic import Field, ValidationError

from navigan.shared.errors import ApiError
from .artifact_workspace import canonical, read, storage_configuration, storage_prefix, s3_client
from .discovery_coverage import _freshness
from .models import EXTERNAL_DATA_STRATEGY, Model
from .repository import json_text
from .validation_contracts import ValidationPlan, Digest
from .validation_preparation import PreparationError, read_pinned_json, MAX_JSON
from .validation_integration import build_admission_plan, inspect_plain_export
from .validation_registrations import (
    read_registration, registration_digest, registration_matches, registry_enabled,
)
from .validation_results import read_job_evidence
from .staging_readiness import admission_current, build_scope, pending_report
from .staging_preflight import validate_report
from .staging_execution import ordered_tasks, stage_preflight
from .validation_target_preview import TargetPreviewSelection, build_package


PRIVILEGES = {
    'create': 'migration.edit', 'submit': 'migration.submit',
    'approve': 'migration.approve', 'execute': 'migration.edit',
    'cancel': 'migration.edit', 'staging-preflight': 'migration.edit',
    'staging-submit': 'migration.submit', 'staging-approve': 'migration.approve',
    'staging-execute': 'migration.edit', 'staging-cancel': 'migration.edit',
    'staging-verify': 'migration.edit',
    'list': 'migration.view', 'get': 'migration.view',
}


class CreateValidationDraft(Model):
    version: int = Field(gt=0)
    workspaceId: str = Field(pattern=r'^AWS-[a-f0-9]{32}$')
    exportId: str | None = Field(default=None, pattern=r'^EXP-[a-f0-9]{32}$')
    targetPreview: TargetPreviewSelection | None = None


class ValidationPlanAction(Model):
    version: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)
    planDigest: Digest | None = None


def digest(value):
    return sha256(canonical(value)).hexdigest()


def fail(code, message):
    raise ApiError(409, code, message)


def admission_enabled():
    return (os.environ.get('MIGRATION_RUNTIME_VALIDATION_ENABLED') == 'true'
            and os.environ.get('MIGRATION_EKS_ADMISSION_ENABLED') == 'true')


def staging_preflight_enabled():
    return admission_enabled() and registry_enabled() and os.environ.get('MIGRATION_STAGING_PREFLIGHT_ENABLED') == 'true'


def staging_execution_enabled():
    return staging_preflight_enabled() and os.environ.get('MIGRATION_STAGING_EXECUTION_ENABLED') == 'true'


def staging_verification_enabled():
    return staging_preflight_enabled() and os.environ.get("MIGRATION_STAGING_VERIFICATION_ENABLED") == "true"


def admission_target(context, registration=None):
    if not admission_enabled():
        return False
    if registry_enabled():
        return registration_matches(registration, context)
    return (not context.get('executorRegistrationDigest')
            and context.get('targetPlatform') == 'EKS' and bool(context.get('targetClusterId'))
            and context['targetClusterId'] == os.environ.get('MIGRATION_EKS_ADMISSION_TARGET_ID'))


def current_executor_registration(service, migration):
    if registry_enabled() and admission_enabled():
        return read_registration(service.repo.db, migration)
    return None, None


def authorize(service, identifier, action, *, lock=False):
    service.require_source_first()
    if action == 'staging-preflight' and not staging_preflight_enabled():
        raise ApiError(404, 'ROUTE_NOT_FOUND', 'Endpoint not found.')
    if action in {'staging-submit', 'staging-approve', 'staging-execute', 'staging-cancel'} and not staging_execution_enabled():
        raise ApiError(404, 'ROUTE_NOT_FOUND', 'Endpoint not found.')
    if action == 'staging-verify' and not staging_verification_enabled():
        raise ApiError(404, 'ROUTE_NOT_FOUND', 'Endpoint not found.')
    preparation = os.environ.get('MIGRATION_TARGET_PREPARATION_ENABLED') == 'true'
    runtime = os.environ.get('MIGRATION_RUNTIME_VALIDATION_ENABLED') == 'true'
    # Keep existing offline releases diagnostic-only until admission is enabled.
    if ((preparation and not admission_enabled() and action not in {'create', 'list', 'get', 'cancel'})
            or (not preparation and not runtime)):
        raise ApiError(404, 'ROUTE_NOT_FOUND', 'Endpoint not found.')
    service.access.require(PRIVILEGES[action])
    migration = service.repo.get(identifier, lock=lock)
    service.access.require_customer(migration['customer_id'], migration['created_by'])
    return migration


def current_context(service, migration, workspace_id):
    """Derive draft context from scoped, server-side records, not request digests."""
    identifier = migration['migration_id']
    draft = migration.get('planning_draft') or {}
    if migration['status'] not in {'ASSESSMENT_READY', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', 'REJECTED'}:
        fail('VALIDATION_MIGRATION_NOT_READY', 'Complete discovery and save the migration scope first.')
    assessment = service.repo.get_assessment(identifier).get('assessment') or {}
    inventory = service.repo.get_source_inventory(identifier).get('inventory') or {}
    if (draft.get('workflow') != 'SOURCE_FIRST' or draft.get('mode') != 'SELECTED_WORKLOADS'
            or not assessment.get('inventoryDigest') or draft.get('inventoryDigest') != assessment.get('inventoryDigest')
            or inventory.get('inventoryDigest') != draft.get('inventoryDigest')
            or draft.get('assessmentVersion') != assessment.get('assessmentVersion')):
        fail('VALIDATION_SCOPE_STALE', 'Save a current source-first workload scope before planning validation.')
    resources = [r for r in draft.get('resources', []) if r.get('treatment') != 'RETIRE']
    if not resources or not any(not r.get('dependency') and r.get('treatment') == 'MIGRATE' for r in resources):
        fail('VALIDATION_SCOPE_EMPTY', 'Select at least one workload for migration.')
    target_id = (migration.get('target_configuration') or {}).get('clusterId')
    target = service.repo.get_target_assessment(identifier).get('assessment') or {}
    snapshot = target.get('snapshot') or {}
    if (not target_id or target.get('targetClusterId') != target_id
            or target.get('assessmentVersion') != assessment['assessmentVersion']
            or _freshness(snapshot.get('observedAt'), snapshot.get('inventoryExpiresAt') or snapshot.get('expiresAt')) != 'CURRENT'):
        fail('VALIDATION_TARGET_STALE', 'Collect fresh target-bound assessment evidence first.')
    workspace = read(service, identifier, workspace_id)
    source_id = (migration.get('source_configuration') or {}).get('sourceClusterId')
    if (workspace.get('stale') or workspace.get('sourceClusterId') != source_id
            or workspace.get('inventoryDigest') != draft['inventoryDigest']):
        fail('VALIDATION_WORKSPACE_STALE', 'Select a workspace bound to the current source inventory.')
    artifacts = workspace.get('artifacts') or []
    pins = [{k: a.get(k) for k in ('artifactId','kind','status','storage')} for a in artifacts]
    blockers = ['TRUSTED_EXPORT_AND_RENDER_REQUIRED', 'AUTHORIZED_TARGET_EXECUTOR_REQUIRED']
    if not artifacts or any(a.get('status') not in {'COLLECTED','EXCLUDED_FROM_REPLAY'} or not a.get('storage') for a in artifacts):
        blockers.append('ARTIFACT_COLLECTION_INCOMPLETE')
    if any(r.get('treatment') not in {'MIGRATE','RECREATE'} for r in resources):
        blockers.append('RESOURCE_TREATMENT_REVIEW_REQUIRED')
    return dict(
        migrationVersion=migration['version'], customerId=migration['customer_id'],
        sourceClusterId=source_id, assessmentVersion=assessment['assessmentVersion'],
        sourceInventoryDigest=draft['inventoryDigest'], targetClusterId=target_id,
        targetPlatform=migration['target_platform'], targetInventoryDigest=digest(snapshot),
        targetConfigurationDigest=digest(migration['target_configuration']),
        scopeDigest=digest(draft), workspaceId=workspace_id,
        workspaceArtifactDigest=digest(sorted(pins,key=lambda a: str(a['artifactId']))),
        dataStrategy=EXTERNAL_DATA_STRATEGY,
        resourceCount=len(resources), preparationBlockers=blockers,
    )


def source_preparation(service, migration, context, export_id, *, client=None, target_preview=None):
    report, _ = prepare_source_inputs(
        service, migration, context, export_id, client=client, target_preview=target_preview,
    )
    return report


def read_export_manifest(client, workspace, export_id, *, bucket, kms_key, owner, prefix):
    """Resolve only an exact, server-derived workspace export object."""
    if not isinstance(export_id, str) or not re.fullmatch(r'EXP-[a-f0-9]{32}', export_id):
        fail('VALIDATION_EXPORT_INVALID', 'Select a valid workspace export ID.')
    key = prefix + 'exports/' + export_id + '.json'
    # Only the backend-generated exact export key is inspected. Resolve the
    # version and full-object checksum from S3, then GET that exact version.
    try:
        head = client.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner, ChecksumMode='ENABLED')
        raw_checksum = base64.b64decode(head.get('ChecksumSHA256',''), validate=True)
        if (len(raw_checksum) != 32 or head.get('ChecksumType') not in {None, 'FULL_OBJECT'}
                or head.get('ServerSideEncryption') != 'aws:kms' or head.get('SSEKMSKeyId') != kms_key
                or type(head.get('ContentLength')) is not int or not 0 < head['ContentLength'] <= MAX_JSON):
            raise ValueError()
        pin = {'bucket':bucket, 'key':key, 'versionId':head.get('VersionId'),
               'sha256':raw_checksum.hex(), 'sizeBytes':head['ContentLength']}
        export = read_pinned_json(client, pin, bucket=bucket, prefix=prefix, owner=owner, kms_key=kms_key)
    except Exception:
        fail('VALIDATION_EXPORT_UNAVAILABLE', 'The selected export could not be verified within this workspace. Create or select a current export.')
    if (export.get('exportId') != export_id or type(workspace.get('inventoryVersion')) is not int
            or export.get('inventoryVersion') != workspace.get('inventoryVersion')):
        fail('VALIDATION_EXPORT_IDENTITY_MISMATCH', 'The selected export identity does not match its stored content.')
    return export, pin


def pinned_reader(client, bucket, prefix, owner, kms_key, deadline):
    """Share the read budget and pin verification for definitions and review receipts."""
    consumed = 0
    bundles = {}
    def read_bundle(storage):
        key = digest(storage)
        if key in bundles:
            return bundles[key]
        nonlocal consumed
        size = storage.get('sizeBytes')
        if type(size) is not int or size <= 0 or consumed + size > 32_000_000 or time.monotonic() >= deadline:
            raise PreparationError('SOURCE_PREPARATION_BUDGET_EXCEEDED')
        consumed += size
        bundles[key] = read_pinned_json(client, storage, bucket=bucket, prefix=prefix, owner=owner, kms_key=kms_key)
        return bundles[key]
    return read_bundle


def prepare_source_inputs(service, migration, context, export_id, *, client=None, target_preview=None, refresh_target=False):
    """Build a diagnostic snapshot from a server-owned, pinned export."""
    identifier = migration['migration_id']
    workspace_id = context['workspaceId']
    if not isinstance(export_id, str) or not re.fullmatch(r'EXP-[a-f0-9]{32}', export_id):
        fail('VALIDATION_EXPORT_INVALID', 'Select a valid workspace export ID.')
    if (digest(migration.get('planning_draft') or {}) != context.get('scopeDigest')
            or migration.get('version') != context.get('migrationVersion')
            or migration.get('customer_id') != context.get('customerId')):
        fail('VALIDATION_CONTEXT_CHANGED', 'Prepare a new draft for the current migration scope.')
    if 'ARTIFACT_COLLECTION_INCOMPLETE' in context['preparationBlockers']:
        fail('VALIDATION_ARTIFACTS_INCOMPLETE', 'Finish collecting or reviewing required artifacts first.')
    workspace = read(service, identifier, workspace_id)
    _, source = service.deployment_context(identifier)
    if (workspace.get('stale') or workspace.get('workspaceId') != workspace_id
            or workspace.get('migrationId') != identifier or workspace.get('customerId') != migration['customer_id']
            or workspace.get('sourceClusterId') != context['sourceClusterId']
            or source.get('source_cluster_id') != context['sourceClusterId']
            or source.get('customer_id') != migration['customer_id']
            or workspace.get('inventoryDigest') != context['sourceInventoryDigest']
            or any(j.get('status') in {'QUEUED','RUNNING'} for j in workspace.get('jobs', []))):
        fail('VALIDATION_WORKSPACE_STALE', 'Select a current workspace with completed collection.')
    bucket, kms_key, owner = storage_configuration()
    prefix = storage_prefix(migration['customer_id'], identifier, workspace_id, workspace)
    client = client or s3_client(fast=True)
    deadline = time.monotonic() + 12
    export, pin = read_export_manifest(client, workspace, export_id, bucket=bucket, kms_key=kms_key,
                                       owner=owner, prefix=prefix)
    configuration = (source.get('delivery_configuration') or {}).get('deploymentDiscovery') or {}
    confirmations = configuration.get('confirmations') or []
    read_bundle = pinned_reader(client, bucket, prefix, owner, kms_key, deadline)
    try:
        coverage = inspect_plain_export(export, {**context, 'migrationId':identifier}, workspace.get('artifacts') or [],
                                        migration['planning_draft']['resources'], read_bundle=read_bundle,
                                        confirmations=confirmations)
    except PreparationError as error:
        if str(error) == 'SOURCE_PREPARATION_BUDGET_EXCEEDED':
            fail('VALIDATION_PREPARATION_BUDGET_EXCEEDED', 'This export exceeds the synchronous source inspection budget; background preparation is required.')
        if str(error) == 'HISTORICAL_JOB_REVIEW_INVALID':
            fail('VALIDATION_JOB_REVIEW_INVALID', 'Review the historical Job and its parent CronJob in Files & images.')
        if str(error) == 'EXPORT_INVENTORY_MISMATCH':
            fail('VALIDATION_EXPORT_INVENTORY_MISMATCH',
                 'The export belongs to a different source inventory revision. Select an export from the current workspace inventory.')
        if str(error) == 'WORKSPACE_ARTIFACTS_CHANGED':
            fail('VALIDATION_WORKSPACE_ARTIFACTS_CHANGED',
                 'Workspace artifacts changed after the draft context was captured. Refresh the workspace and create a new validation draft.')
        # Do not return exception details from untrusted manifest content.
        fail('VALIDATION_SOURCE_PREPARATION_FAILED', 'The export or source definitions could not be verified for this saved scope. Review the current export and source mappings.')
    report = {'exportId':export_id, 'exportManifestDigest':digest(export),
              'exportObjectDigest':pin['sha256'], 'sourceConfigurationDigest':digest(configuration),
              'status':'SOURCE_COVERAGE_SNAPSHOT', 'coverage':coverage}
    package = None
    if target_preview is not None:
        try:
            report['targetPreview'], package = build_package(
                service, migration, context, export, workspace['artifacts'], target_preview,
                read_bundle=read_bundle, confirmations=confirmations, refresh_target=refresh_target,
            )
        except PreparationError as error:
            code = str(error)
            report['targetPreview'] = {'status':'OFFLINE_TARGET_PACKAGE_BLOCKED',
                'reason':code if re.fullmatch(r'[A-Z][A-Z0-9_]{0,100}',code) else 'TARGET_PREPARATION_FAILED'}
    return report, package


def attach_source_preparation(service, migration, context, export_id, target_preview=None):
    prepared_context, _ = prepare_draft_context(service, migration, context, export_id, target_preview)
    return prepared_context


def prepare_draft_context(service, migration, context, export_id, target_preview, *, refresh_target=False):
    if not export_id:
        if target_preview is not None:
            fail('VALIDATION_EXPORT_REQUIRED', 'Select a verified export before preparing target mappings.')
        return context, None
    report, package = prepare_source_inputs(
        service, migration, context, export_id, target_preview=target_preview, refresh_target=refresh_target,
    )
    blockers = list(context['preparationBlockers'])
    if report['coverage']['blockers']:
        blockers.append('SOURCE_PREPARATION_REVIEW_REQUIRED')
    # Public preview remains diagnostic. The caller may seal private inputs.
    if target_preview is not None:
        blockers.append('OFFLINE_TARGET_PREVIEW_REQUIRES_EXECUTION_REVIEW')
        context = {**context,'targetMappingSelection':TargetPreviewSelection.model_validate(target_preview).model_dump()}
    return {**context, 'sourcePreparation':report, 'preparationBlockers':blockers}, package


COLUMNS = ('plan_id,migration_id,target_platform,version,status,context,context_digest,'
           'prepared_plan,plan_digest,approved_plan_digest,created_by,submitted_by,approved_by,created_at,updated_at')
TABLE = 'migration_management.validation_plans'


def public(row, access=None, registration=None):
    # Do not expose raw manifest content, execution lease tokens or credentials.
    result = {k: row[k] for k in ('version','status')}
    result.update(planId=row['plan_id'], migrationId=row['migration_id'],
                  context=row['context'], contextDigest=row['context_digest'],
                  planDigest=row['plan_digest'], approvedPlanDigest=row['approved_plan_digest'],
                  createdBy=row['created_by'], submittedBy=row['submitted_by'], approvedBy=row['approved_by'],
                  executionReady=False)
    if (row['plan_digest'] and row['context'].get('targetMappingSelection') is not None
            and admission_target(row['context'], registration)):
        action = {'DRAFT':'submit', 'SUBMITTED':'approve', 'APPROVED':'execute'}.get(row['status'])
        if (action and (action != 'execute' or not registry_enabled() or registration.get('binding_digest'))
                and access and access.has(PRIVILEGES[action])
                and (action != 'approve' or access.user_id not in {row['created_by'], row['submitted_by']})):
            result['admissionAction'] = action
    return result


def review_admission(row, response, migration, assessment, registration, registration_blocker):
    """Describe live prerequisites without reading artifacts or changing a plan."""
    if row['status'] not in {'DRAFT', 'SUBMITTED', 'APPROVED'}:
        return response
    context = row['context']
    prepared = row.get('prepared_plan') or {}
    if not prepared:
        return response

    snapshot = assessment.get('snapshot') or {}
    assessment_expiry = snapshot.get('inventoryExpiresAt') or snapshot.get('expiresAt')
    same_evidence = bool(snapshot) and digest(snapshot) == context.get('targetInventoryDigest')
    plan_expiry = prepared.get('validUntil')
    target_id = (migration.get('target_configuration') or {}).get('clusterId')
    blocker = None
    if context.get('migrationVersion') != migration['version'] or context.get('targetClusterId') != target_id:
        blocker = 'VALIDATION_CONTEXT_CHANGED'
    elif _freshness(prepared.get('createdAt'), plan_expiry) != 'CURRENT':
        blocker = 'VALIDATION_PLAN_EXPIRED'
    elif (assessment.get('targetClusterId') != target_id
          or assessment.get('assessmentVersion') != context.get('assessmentVersion')
          or _freshness(snapshot.get('observedAt'), assessment_expiry) != 'CURRENT'):
        blocker = 'VALIDATION_TARGET_STALE'
    elif not same_evidence:
        blocker = 'VALIDATION_TARGET_EVIDENCE_CHANGED'
    elif not admission_target(context, registration):
        blocker = registration_blocker or 'VALIDATION_EXECUTOR_UNAVAILABLE'
    elif row['status'] == 'APPROVED' and registry_enabled() and not registration.get('binding_digest'):
        blocker = 'VALIDATION_EXECUTOR_UNAVAILABLE'

    response['admissionReadiness'] = {
        'planExpiresAt': plan_expiry,
        'targetEvidenceExpiresAt': assessment_expiry if same_evidence else None,
        'blocker': blocker,
    }
    if blocker:
        response.pop('admissionAction', None)
    return response


def get_row(db, identifier, plan_id, lock=False):
    row = db.execute(f'SELECT {COLUMNS} FROM {TABLE} WHERE migration_id=%s AND plan_id=%s'
                     + (' FOR UPDATE' if lock else ''), [identifier,plan_id]).fetchone()
    if not row:
        raise ApiError(404,'VALIDATION_PLAN_NOT_FOUND','Validation plan was not found within this migration.')
    return row


def audit(service, identifier, action, row):
    service.repo.db.execute(
        'INSERT INTO migration_management.migration_audit_log '
        '(migration_id,action,performed_by,correlation_id,new_value) VALUES (%s,%s,%s,%s,%s::jsonb)',
        [identifier,'VALIDATION_'+action.upper(),service.principal.user_id,service.correlation,
         json_text(dict(planId=row['plan_id'],version=row['version'],status=row['status'],planDigest=row['plan_digest']))],
    )


def matching_draft(service, identifier, context, prepared):
    """Called under the migration lock, after rechecking pins, mappings and registration."""
    row = service.repo.db.execute(
        f"SELECT {COLUMNS} FROM {TABLE} WHERE migration_id=%s AND status <> 'CANCELLED' "
        "ORDER BY created_at DESC LIMIT 1 FOR UPDATE", [identifier],
    ).fetchone()
    if (not row or row['status'] != 'DRAFT' or row['created_by'] != service.principal.user_id
            or row['context_digest'] != digest(context) or row['context'] != context
            or bool(row['plan_digest']) != bool(prepared)):
        return None
    if prepared:
        previous = row['prepared_plan'] or {}
        if (_freshness(previous.get('createdAt'), previous.get('validUntil')) != 'CURRENT'
                or previous.get('binding') != prepared.binding.model_dump(mode='json')):
            return None
    return row


def create(service, identifier, body):
    migration = authorize(service, identifier, 'create', lock=True)
    if body['version'] != migration['version']:
        fail('CONCURRENT_UPDATE','Reload the current migration before creating a validation draft.')
    context = current_context(service,migration,body['workspaceId'])
    context, package = prepare_draft_context(
        service, migration, context, body.get('exportId'), body.get('targetPreview'), refresh_target=True,
    )
    plan_id = 'VAL-' + uuid.uuid4().hex
    plan = None
    registration = None
    if package and 'RESOURCE_TREATMENT_REVIEW_REQUIRED' not in context['preparationBlockers']:
        registration, blocker = current_executor_registration(service, migration)
        if registration:
            namespaces = {document['metadata']['namespace'] for document in package['documents']}
            if namespaces <= set(registration['allowed_namespaces']):
                context['executorRegistrationDigest'] = registration_digest(registration)
            else:
                blocker = 'VALIDATION_EXECUTOR_NAMESPACE_SCOPE_MISMATCH'
        if blocker:
            context['admissionPreparationBlocker'] = blocker
    if (admission_target(context, registration) and package
            and 'RESOURCE_TREATMENT_REVIEW_REQUIRED' not in context['preparationBlockers']):
        now = datetime.now(timezone.utc)
        try:
            plan, task_inputs = build_admission_plan(
                package, context['sourcePreparation']['targetPreview']['report']['packageDigest'],
                plan_id=plan_id, version=1, created_at=now, valid_until=now + timedelta(minutes=30),
                executor_registration_digest=context.get('executorRegistrationDigest'),
            )
        except PreparationError as error:
            context['admissionPreparationBlocker'] = str(error)
    if body.get('targetPreview') is not None:
        existing = matching_draft(service, identifier, context, plan)
        if existing:
            return public(existing, service.access, registration)
    db = service.repo.db
    row = db.execute(
        f"INSERT INTO {TABLE} (plan_id,migration_id,target_platform,context,context_digest,created_by,"
        f" prepared_plan,plan_digest) VALUES (%s,%s,%s,%s::jsonb,%s,%s,%s::jsonb,%s) RETURNING {COLUMNS}",
        [plan_id,identifier,migration['target_platform'],json_text(context),digest(context),service.principal.user_id,
         plan.model_dump_json() if plan else None, plan.plan_digest() if plan else None],
    ).fetchone()
    if plan:
        db.execute(
            "INSERT INTO migration_management.validation_plan_inputs (plan_id, task_inputs) VALUES (%s,%s::jsonb)",
            [plan_id, json_text(task_inputs)],
        )
    audit(service,identifier,'create',row)
    return public(row, service.access, registration)


def retrieve(service,identifier,plan_id=None):
    migration = authorize(service,identifier,'get' if plan_id else 'list')
    registration, registration_blocker = current_executor_registration(service, migration)

    def with_readiness(rows):
        assessment = {}
        if any(row.get('prepared_plan') and row['status'] in {'DRAFT', 'SUBMITTED', 'APPROVED'}
               for row in rows):
            assessment = service.repo.get_target_assessment(identifier).get('assessment') or {}
        return [
            review_admission(row, public(row, service.access, registration), migration,
                             assessment, registration, registration_blocker)
            for row in rows
        ]

    if plan_id:
        row = get_row(service.repo.db, identifier, plan_id)
        response, = with_readiness([row])
        if (
            os.environ.get("MIGRATION_RUNTIME_VALIDATION_ENABLED") == "true"
            and row["status"] in {"QUEUED", "COMPLETED", "FAILED", "CLEANUP_REQUIRED"}
            and row["approved_plan_digest"]
        ):
            run = read_job_evidence(service.repo.db, identifier, plan_id, row["approved_plan_digest"])
            if run is not None:
                try:
                    current = current_context(service, migration, row["context"]["workspaceId"])
                except ApiError as error:
                    if error.code not in {
                        "VALIDATION_MIGRATION_NOT_READY", "VALIDATION_SCOPE_STALE",
                        "VALIDATION_SCOPE_EMPTY", "VALIDATION_TARGET_STALE",
                        "VALIDATION_WORKSPACE_STALE",
                    }:
                        raise
                    current = {}
                if any(current.get(field) != row["context"].get(field) for field in (
                    "migrationVersion", "scopeDigest", "targetInventoryDigest",
                    "targetConfigurationDigest", "sourceInventoryDigest", "workspaceArtifactDigest",
                )):
                    run = {"status": "STALE", "admissionFindings": []}
                response["validationRun"] = run
                # Staging is a separate authorization boundary. Reconcile the
                # exact sealed scope for the final readiness screen without
                # exposing manifests or marking the deployment executable.
                if row["status"] == "COMPLETED" and row["context"].get("sourcePreparation"):
                    try:
                        scope = completed_staging_scope(service.repo.db, row, migration)
                        now = datetime.now(timezone.utc)
                        response["stagingReadiness"] = pending_report(scope, run, now=now)
                        if staging_preflight_enabled():
                            stored = service.repo.db.execute(
                                "SELECT migration_management.read_staging_preflight(%s,%s,%s) AS preflight",
                                [identifier, plan_id, row["plan_digest"]],
                            ).fetchone()
                            preflight = stored["preflight"] if stored else None
                            if preflight:
                                status = preflight["status"]
                                response["stagingPreflight"] = {
                                    "jobId": preflight["jobId"], "status": status, "expiresAt": preflight["expiresAt"],
                                }
                                if status == "COMPLETED" and admission_current(scope, run, now):
                                    try:
                                        response["stagingReadiness"] = validate_report(scope, run, preflight["report"], now=now)
                                    except (PreparationError, KeyError, TypeError, ValueError, AttributeError):
                                        response["stagingPreflight"]["status"] = "STALE"
                                elif status == "COMPLETED":
                                    response["stagingPreflight"]["status"] = "STALE"
                    except (PreparationError, KeyError, TypeError, ValueError, AttributeError):
                        response["stagingReadiness"] = {"status": "BLOCKED", "executionReady": False,
                                                       "blockers": ["STAGING_SCOPE_REVIEW_REQUIRED"]}
        if row["status"] == "COMPLETED" and row["context"].get("sourcePreparation"):
            response["stagingPreflightAvailable"] = staging_preflight_enabled()
            response["stagingExecutionAvailable"] = staging_execution_enabled()
            if staging_execution_enabled() or staging_verification_enabled():
                response["stagingExecution"] = read_stage(service, identifier, plan_id)
                response["stagingCanSubmit"] = (
                    staging_execution_enabled() and service.access.has(PRIVILEGES["staging-submit"])
                    and response["stagingExecution"] is None
                    and (response.get("stagingPreflight") or {}).get("status") == "COMPLETED"
                )
        return response
    rows = service.repo.db.execute(f'SELECT {COLUMNS} FROM {TABLE} WHERE migration_id=%s ORDER BY created_at DESC LIMIT 50',[identifier]).fetchall()
    return {'migrationId':identifier,'items':with_readiness(rows)}


def completed_staging_scope(db, row, migration):
    stored = db.execute(
        "SELECT migration_management.staging_completed_inputs(%s,%s,%s) AS task_inputs",
        [migration["migration_id"], row["plan_id"], row["plan_digest"]],
    ).fetchone()
    return build_scope(row, migration, stored["task_inputs"] if stored else None)


def request_staging_preflight(service, identifier, plan_id, body):
    migration = authorize(service, identifier, 'staging-preflight', lock=True)
    db = service.repo.db
    row = get_row(db, identifier, plan_id, lock=True)
    if row["version"] != body["version"]:
        fail('CONCURRENT_UPDATE', 'Reload the validation plan before requesting preflight.')
    if row["status"] != "COMPLETED" or row["plan_digest"] != body.get("planDigest"):
        fail('STAGING_ADMISSION_REQUIRED', 'Complete admission on the exact approved plan first.')
    current = current_context(service, migration, row["context"]["workspaceId"])
    if any(current.get(field) != row["context"].get(field) for field in (
        "migrationVersion", "scopeDigest", "targetInventoryDigest", "targetConfigurationDigest",
        "sourceInventoryDigest", "workspaceArtifactDigest",
    )):
        fail('STAGING_CONTEXT_CHANGED', 'Prepare and approve a current admission plan.')
    try:
        scope = completed_staging_scope(db, row, migration)
    except (PreparationError, KeyError, TypeError, ValueError, AttributeError):
        fail('STAGING_SCOPE_REVIEW_REQUIRED', 'Review the sealed resource scope before preflight.')
    run = read_job_evidence(db, identifier, plan_id, row["approved_plan_digest"])
    if not admission_current(scope, run, datetime.now(timezone.utc)):
        fail('STAGING_ADMISSION_NOT_CURRENT', 'Current successful admission evidence is required.')
    queued = db.execute("SELECT migration_management.enqueue_staging_preflight(%s,%s,%s,%s) AS job_id",
                        [identifier, plan_id, row["plan_digest"], service.principal.user_id]).fetchone()
    if not queued or not queued["job_id"]:
        fail('STAGING_PREFLIGHT_UNAVAILABLE', 'Verify current target evidence and the separate preflight registration.')
    audit(service, identifier, 'staging_preflight', row)
    return {"migrationId": identifier, "planId": plan_id, "jobId": queued["job_id"],
            "status": "ACCEPTED", "executionReady": False}


def read_stage(service, identifier, plan_id):
    stored = service.repo.db.execute(
        "SELECT migration_management.read_staging_execution(%s,%s) AS stage",
        [identifier, plan_id],
    ).fetchone()
    stage = stored["stage"] if stored else None
    if stage:
        action = {"SUBMITTED": "approve", "APPROVED": "execute"}.get(stage["status"])
        if (staging_execution_enabled() and action and service.access.has(PRIVILEGES["staging-" + action])
                and service.principal.user_id != stage["submittedBy" if action == "approve" else "approvedBy"]):
            stage["nextAction"] = action
        stage["canCancel"] = (staging_execution_enabled() and stage["status"] in {"SUBMITTED", "APPROVED", "QUEUED", "STALE"}
                              and service.access.has(PRIVILEGES["staging-cancel"]))
        if staging_verification_enabled():
            result = service.repo.db.execute(
                "SELECT migration_management.read_staging_verification(%s,%s) AS verification",
                [identifier, plan_id],
            ).fetchone()
            verification = result["verification"] if result else None
            if verification:
                stage["verification"] = verification
                stage["canVerify"] = (
                    stage["status"] == "VERIFICATION_PENDING" and verification["eligible"]
                    and service.access.has(PRIVILEGES["staging-verify"])
                    and (verification.get("latest") or {}).get("status") not in {"QUEUED", "RUNNING"}
                )
    return stage


def request_staging_verification(service, identifier, plan_id, body):
    # The stage digest/version are optimistic concurrency checks only.
    # SQL derives all inputs from immutable stage receipts, not current admission.
    authorize(service, identifier, "staging-verify", lock=True)
    db = service.repo.db
    actor = service.principal.user_id
    result = db.execute(
        "SELECT migration_management.enqueue_staging_verification(%s,%s,%s,%s,%s) AS job_id",
        [identifier, plan_id, body.get("planDigest"), body["version"], actor],
    ).fetchone()
    if not result or not result["job_id"]:
        fail("STAGING_VERIFICATION_NOT_READY",
             "Verify the closed writer, complete creation receipts and current read-only worker readiness.")
    db.execute(
        'INSERT INTO migration_management.migration_audit_log '
        '(migration_id,action,performed_by,correlation_id,new_value) VALUES (%s,%s,%s,%s,%s::jsonb)',
        [identifier, "STAGING_VERIFICATION_REQUESTED", actor, service.correlation,
         json_text({"jobId": result["job_id"], "stageDigest": body.get("planDigest"), "reason": body["reason"]})],
    )
    return read_stage(service, identifier, plan_id)


def request_staging_execution(service, identifier, plan_id, action, body):
    migration = authorize(service, identifier, "staging-" + action, lock=True)
    db = service.repo.db
    row = get_row(db, identifier, plan_id, lock=True)
    actor = service.principal.user_id
    if row["status"] != "COMPLETED" or row["approved_plan_digest"] != row["plan_digest"]:
        fail("STAGING_ADMISSION_REQUIRED", "Complete admission on the exact approved plan first.")
    if action == "submit":
        if row["version"] != body["version"] or row["plan_digest"] != body.get("planDigest"):
            fail("CONCURRENT_UPDATE", "Reload the completed admission plan.")
        current = current_context(service, migration, row["context"]["workspaceId"])
        if any(current.get(field) != row["context"].get(field) for field in (
                "migrationVersion", "scopeDigest", "targetInventoryDigest", "targetConfigurationDigest",
                "sourceInventoryDigest", "workspaceArtifactDigest")):
            fail("STAGING_CONTEXT_CHANGED", "Prepare and approve a current admission plan.")
        try:
            scope = completed_staging_scope(db, row, migration)
            run = read_job_evidence(db, identifier, plan_id, row["approved_plan_digest"])
            stored = db.execute("SELECT migration_management.read_staging_preflight(%s,%s,%s) AS preflight",
                                [identifier, plan_id, row["plan_digest"]]).fetchone()
            preflight = stored["preflight"] if stored else None
            if not preflight or preflight["status"] != "COMPLETED":
                fail("STAGING_PREFLIGHT_REQUIRED", "Complete a current staging preflight first.")
            stage_preflight(scope, run, preflight["report"], now=datetime.now(timezone.utc))
            by_digest = {digest(doc): doc for doc in scope["documents"]}
            ordered_tasks(scope, {task.taskId: by_digest[task.inputDigest] for task in scope["plan"].tasks})
        except (PreparationError, KeyError, TypeError, ValueError, AttributeError):
            fail("STAGING_PREFLIGHT_BLOCKED", "Resolve the current sealed staging prerequisites first.")
        result = db.execute("SELECT migration_management.submit_staging_execution(%s,%s,%s,%s,%s) AS stage_id",
                            [identifier, plan_id, row["plan_digest"], preflight["jobId"], actor]).fetchone()
        if not result or not result["stage_id"]:
            fail("STAGING_WRITER_NOT_READY", "Verify the separate writer attestation, evidence and active staging operation.")
    else:
        result = db.execute("SELECT migration_management.change_staging_execution(%s,%s,%s,%s,%s,%s) AS done",
                            [identifier, plan_id, body["version"], body.get("planDigest"), actor, action]).fetchone()
        if not result or not result["done"]:
            fail("STAGING_TRANSITION_REJECTED", "Reload the stage; current evidence and independent approval are required.")
    stage = read_stage(service, identifier, plan_id)
    db.execute(
        'INSERT INTO migration_management.migration_audit_log '
        '(migration_id,action,performed_by,correlation_id,new_value) VALUES (%s,%s,%s,%s,%s::jsonb)',
        [identifier, "STAGING_" + action.upper(), actor, service.correlation,
         json_text({**{k: stage[k] for k in ("stageId", "stageDigest", "version", "status")},
                    "reason": body["reason"]})],
    )
    return stage


def require_prepared(row, supplied_digest, now=None):
    """Require a server-rendered plan bound to the persisted draft."""
    if not row.get('prepared_plan') or not row.get('plan_digest'):
        fail('VALIDATION_PREPARATION_REQUIRED','Verified export and rendered task inputs are required before submission.')
    try:
        plan = ValidationPlan.model_validate_json(json_text(row['prepared_plan']))
    except ValidationError:
        fail('VALIDATION_PLAN_INVALID','Stored validation plan failed contract validation.')
    if plan.planId != row['plan_id'] or plan.plan_digest() != row['plan_digest'] or supplied_digest != row['plan_digest']:
        fail('VALIDATION_PLAN_DIGEST_MISMATCH','Review the exact prepared plan digest.')
    context = row.get('context')
    if context is not None:
        if plan.executorRegistrationDigest != context.get('executorRegistrationDigest'):
            fail('VALIDATION_PLAN_BINDING_MISMATCH','Prepared plan does not match the executor registration.')
        if 'PERSISTENT_DATA_STRATEGY_CONFLICT' in context.get('preparationBlockers', []):
            fail('VALIDATION_DATA_STRATEGY_CONFLICT', 'Selected persistent claims require a separately handled data migration strategy.')
        expected = {key: context.get(key) for key in (
            'customerId','migrationVersion','sourceClusterId','assessmentVersion',
            'sourceInventoryDigest','targetClusterId','targetPlatform',
            'targetInventoryDigest','scopeDigest','workspaceId','dataStrategy',
        )}
        expected['migrationId'] = row['migration_id']
        source_prepared = context.get('sourcePreparation')
        if source_prepared:
            expected.update(exportId=source_prepared['exportId'],
                            exportManifestDigest=source_prepared['exportManifestDigest'])
        if any(getattr(plan.binding,key) != value for key,value in expected.items()):
            fail('VALIDATION_PLAN_BINDING_MISMATCH','Prepared plan does not match the persisted draft context.')
    now = now or datetime.now(timezone.utc)
    if not plan.createdAt <= now < plan.validUntil:
        fail('VALIDATION_PLAN_EXPIRED','Prepare a new current validation plan.')
    return plan


def transition(row, action, actor, supplied_digest, now=None, *, executor_available=False):
    allowed = {'submit': {'DRAFT'}, 'approve': {'SUBMITTED'}, 'execute': {'APPROVED'},
               'cancel': {'DRAFT','SUBMITTED','APPROVED'}}
    if row['status'] not in allowed[action]:
        fail('INVALID_VALIDATION_TRANSITION','Validation plan status does not allow this action.')
    if action == 'cancel':
        return 'CANCELLED'
    require_prepared(row,supplied_digest,now)
    if action == 'approve' and actor in {row['created_by'],row['submitted_by']}:
        fail('SEPARATION_OF_DUTIES_REQUIRED','The creator or submitter cannot approve this validation plan.')
    if action == 'execute':
        if not row.get('approved_by') or row.get('approved_plan_digest') != row['plan_digest']:
            fail('VALIDATION_APPROVAL_REQUIRED','Approve the exact prepared plan first.')
        if not executor_available:
            fail('VALIDATION_EXECUTOR_UNAVAILABLE','No authorized target validation executor is enabled.')
        return 'QUEUED'
    return {'submit':'SUBMITTED','approve':'APPROVED'}[action]


def change(service,identifier,plan_id,action,body):
    migration = authorize(service,identifier,action,lock=True)
    db = service.repo.db
    row = get_row(db,identifier,plan_id,lock=True)
    if row['version'] != body['version']:
        fail('CONCURRENT_UPDATE','Reload the validation plan before updating it.')
    registration = None
    if action != 'cancel':
        registration, blocker = current_executor_registration(service, migration)
        selection = row['context'].get('targetMappingSelection')
        if registry_enabled():
            if not admission_target(row['context'], registration):
                fail(blocker or 'VALIDATION_EXECUTOR_REGISTRATION_CHANGED',
                     'Review the current target executor registration and prepare a new plan.')
            if action == 'execute' and not registration.get('binding_digest'):
                fail('VALIDATION_EXECUTOR_UNAVAILABLE','Complete target executor onboarding before dispatch.')
        if selection is not None and not (admission_target(row['context'], registration) and row.get('prepared_plan')):
            fail('VALIDATION_PREPARATION_REQUIRED','Offline target preview is diagnostic only; a trusted runtime plan is still required.')
        context = current_context(service,migration,row['context']['workspaceId'])
        context = attach_source_preparation(
            service,migration,context,(row['context'].get('sourcePreparation') or {}).get('exportId'),selection,
        )
        if registry_enabled():
            context['executorRegistrationDigest'] = registration_digest(registration)
        if digest(context) != row['context_digest']:
            fail('VALIDATION_CONTEXT_CHANGED','Prepare a new plan for the current migration context.')
    actor = service.principal.user_id
    executor_available = False
    if action == 'execute' and selection is not None and admission_target(row['context'], registration):
        if registry_enabled():
            if registration.get('binding_digest'):
                checked = db.execute(
                    'SELECT migration_management.lock_registered_validation_dispatch(%s,%s) AS ready',
                    [plan_id, registration['binding_digest']],
                ).fetchone()
                executor_available = bool(checked and checked['ready'])
        else:
            executor_available = bool(db.execute(
                "SELECT plan_id FROM migration_management.validation_plan_inputs WHERE plan_id=%s",
                [plan_id],
            ).fetchone())
    status = transition(row,action,actor,body.get('planDigest'),executor_available=executor_available)
    updated = db.execute(
        f'UPDATE {TABLE} SET status=%s,version=version+1,updated_at=now(), '
        'submitted_by=%s,approved_by=%s,approved_plan_digest=%s WHERE plan_id=%s AND migration_id=%s AND version=%s '
        f'RETURNING {COLUMNS}',
        [status,actor if action=='submit' else row['submitted_by'],actor if action=='approve' else row['approved_by'],
         row['plan_digest'] if action=='approve' else row['approved_plan_digest'],plan_id,identifier,row['version']],
    ).fetchone()
    if not updated:
        fail('CONCURRENT_UPDATE','Reload the validation plan before updating it.')
    if status == 'QUEUED':
        plan = require_prepared(row, body.get('planDigest'))
        db.execute(
            "INSERT INTO migration_management.validation_jobs (job_id,plan_id,plan_digest,status,deadline) "
            "VALUES (%s,%s,%s,'QUEUED',%s)",
            ['RUN-'+uuid.uuid4().hex,plan_id,plan.plan_digest(),plan.validUntil],
        )
    audit(service,identifier,action,updated)
    return public(updated, service.access, registration)
