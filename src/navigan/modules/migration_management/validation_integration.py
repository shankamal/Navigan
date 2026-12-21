"""Connect verified artifact inputs and core checks without enabling live execution."""
from .models import EXTERNAL_DATA_STRATEGY
from .validation_preparation import verify_export,load_bundle,prepare_admission_documents,require,digest
from .validation_core import KubernetesCoreChecks
from .validation_preparation import validate_admission_document
from .validation_scope import resolve_scope, PREREQUISITES, resource_key, reviewed_job_keys, replay_mapping_digest
from .workspace_export import check_review_receipt
from .validation_contracts import ValidationBinding, ValidationPlan, ValidationTask
from .validation_registry_publication import prepare_publication, assess_publication
from .validation_target_resources import assess_target_resources
from pydantic import ValidationError
from .validation_rendering import bind_collected_image_references, render_target_candidate, verify_collected_images


def reviewed_exclusions(export, workspace_artifacts, planned, read_bundle):
    """After verify_export, recheck versioned receipts against the current workspace."""
    excluded = [a for a in export['artifacts'] if a['status'] == 'EXCLUDED_FROM_REPLAY']
    if not excluded:
        return [], set()
    actual = {a['artifactId']: a for a in workspace_artifacts}
    records = {}
    for aid, item in actual.items():
        pin = item['storage']
        records[aid] = dict(artifact_id=aid, object_key=pin['key'], object_version=pin['versionId'],
                            sha256=pin['sha256'], size_bytes=pin['sizeBytes'])
    selected = {resource_key(r) for r in planned if r.get('treatment') != 'RETIRE'}
    decisions = []
    for entry in excluded:
        original = actual[entry['artifactId']]
        pin = original['storage']
        require(entry.get('objectRole') == 'HISTORICAL_REVIEW_RECEIPT'
                and entry.get('contentFormat') == 'HISTORICAL_JOB_REVIEW'
                and type(pin['sizeBytes']) is int and 0 < pin['sizeBytes'] <= 2 * 1024**2,
                'HISTORICAL_JOB_REVIEW_INVALID')
        receipt = read_bundle(pin)
        try:
            check_review_receipt(receipt, original, export, actual, records)
            job = original['source']['resource']
            review = original['validation']['historicalReview']
            if (receipt.get('schemaVersion') != 1 or original.get('workloads') != [job]
                    or entry['validation']['historicalReview'] != review
                    or not review.get('decisionId') or not review.get('reviewedBy') or not review.get('reviewedAt')):
                raise ValueError()
            if resource_key(job) in selected:
                decisions.append(dict(job=job, parent=review['parent'], decisionId=review['decisionId'],
                                      receiptDigest=pin['sha256']))
        except (KeyError, TypeError, ValueError, AttributeError):
            require(False, 'HISTORICAL_JOB_REVIEW_INVALID')
    return decisions, reviewed_job_keys(planned, decisions)


def _resolve_plain_export(export, context, workspace_artifacts, planned, *, read_bundle, confirmations=()):
    """Server-owned pinned reader; refuse unsupported replay types and missing scope.

    read_bundle must use read_pinned_json with the backend-resolved storage pin.
    This prepares source definitions only; reviewed target mappings, rendering,
    and image publication are intentionally not inferred from collected bytes.
    """
    entries=verify_export(export,context,workspace_artifacts)
    actual={a['artifactId']:a for a in workspace_artifacts}
    docs=[]
    for a in entries:
        original=actual[a['artifactId']]
        require(a.get('source')==original.get('source') and a.get('workloads')==original.get('workloads'), 'EXPORT_PROVENANCE_MISMATCH')
        if a['status']=='EXCLUDED_FROM_REPLAY' or a['kind']=='IMAGE': continue
        docs.extend((original, doc) for doc in load_bundle(read_bundle(original['storage']),a))
    decisions, keys = reviewed_exclusions(export, workspace_artifacts, planned, read_bundle)
    coverage, resolved = resolve_scope(planned, docs, confirmations=confirmations, excluded_jobs=keys)
    if decisions or coverage['missingByKind'].get('Job'):
        # An explicit empty list distinguishes a checked export from legacy blocked drafts.
        coverage['historicalJobExclusions'] = decisions
    if decisions:
        coverage['selectedResources'] += len(keys)
        coverage['decisions']['EXCLUDED_FROM_REPLAY'] = len(keys)
        planned = [r for r in planned if resource_key(r) not in keys]
    return coverage, resolved, planned


def inspect_plain_export(export, context, workspace_artifacts, planned, *, read_bundle, confirmations=()):
    """Return actionable source coverage without returning raw manifest/Secret content."""
    coverage, _, _ = _resolve_plain_export(export, context, workspace_artifacts, planned,
                                        read_bundle=read_bundle, confirmations=confirmations)
    return coverage


def prepare_plain_export(export, context, workspace_artifacts, planned, *, read_bundle, confirmations=()):
    coverage, resolved, planned = _resolve_plain_export(export, context, workspace_artifacts, planned,
                                               read_bundle=read_bundle, confirmations=confirmations)
    require(not coverage['blockers'], 'DEPLOYMENT_PACKAGE_INCOMPLETE')
    result=prepare_admission_documents(resolved,planned)
    result['sourceCoverage']=coverage
    result.update(exportDigest=digest(export),preparationStatus='SOURCE_DEFINITIONS_VERIFIED',
                  blockers=['TARGET_MAPPING_AND_IMAGE_PUBLICATION_REQUIRED','AUTHORIZED_TARGET_EXECUTOR_REQUIRED'])
    return result


def render_plain_export_candidate(export, context, workspace_artifacts, planned, *, read_bundle,
                                  namespace_mappings, storage_mappings, image_mappings, confirmations=(),
                                  claim_bindings=(), source_resources=()):
    """Internal candidate only; callers must resolve all inputs from current records.

    Keep strict execution preparation unchanged. Namespace and Secret prerequisites
    may remain unresolved in this offline preview, but no other source blockers
    can be ignored. This does not publish images or seal a runtime plan.
    """
    coverage, resolved, planned = _resolve_plain_export(export, context, workspace_artifacts, planned,
                                               read_bundle=read_bundle, confirmations=confirmations)
    return _render_resolved_export(export, context, workspace_artifacts, planned, coverage, resolved,
                                   namespace_mappings=namespace_mappings, storage_mappings=storage_mappings,
                                   image_mappings=image_mappings, claim_bindings=claim_bindings,
                                   source_resources=source_resources)


def _render_resolved_export(export, context, workspace_artifacts, planned, coverage, resolved, *,
                            namespace_mappings, storage_mappings, image_mappings,
                            claim_bindings=(), source_resources=()):
    allowed = set(PREREQUISITES.values())
    if claim_bindings:
        allowed.add('SELECTED_DEFINITION_MISSING')
    require(set(coverage['blockers']).issubset(allowed), 'DEPLOYMENT_PACKAGE_INCOMPLETE')
    result = render_target_candidate(resolved, planned, namespace_mappings=namespace_mappings,
                                     storage_mappings=storage_mappings, image_mappings=image_mappings,
                                     data_strategy=context.get('dataStrategy'),claim_bindings=claim_bindings,source_resources=source_resources)
    if coverage['blockers'].get('SELECTED_DEFINITION_MISSING'):
        fields=('apiVersion','kind','namespace','name')
        missing={tuple(f.get(k) for k in fields) for f in coverage.get('resourceFindings',[])
                 if 'SELECTED_DEFINITION_MISSING' in f.get('blockers',[])}
        represented={tuple(f.get(k) for k in fields) for f in result['controllerManagedClaims']}
        require(missing == represented and len(missing)==coverage['blockers']['SELECTED_DEFINITION_MISSING'],
                'DEPLOYMENT_PACKAGE_INCOMPLETE')
    verify_collected_images(resolved, workspace_artifacts, image_mappings)
    if coverage.get('historicalJobExclusions'):
        result['baseMappingDigest'] = result['mappingDigest']
        result['mappingDigest'] = replay_mapping_digest(result['mappingDigest'], coverage['historicalJobExclusions'])
    result.update(sourceCoverage=coverage, exportDigest=digest(export))
    return result


def prepare_target_package(export, context, workspace_artifacts, planning_draft, *, read_bundle,
                           namespace_mappings, storage_mappings, image_mappings, allowed_repositories,
                           now, confirmations=(), claim_bindings=(), source_resources=(),
                           target_observations=(), ownership_reviews=(), registry_observations=(),
                           use_collected_image_references=False):
    """Compose the TC-01 pipeline from backend-resolved, current trusted records.

    The caller must resolve the authenticated platform/target identity, draft,
    reviewed mappings, export/pins, destination policy and observations from
    server-owned records, under the existing customer authorization and revision
    checks. Never expose this internal function as a browser-supplied contract.
    Rebuild from those records on revalidation; no writes or execution approval.
    Only `report` is intended for future public serialization. `package`
    contains private manifests and storage pins and must remain server-side.
    """
    # The scope digest still binds the exact saved draft, including legacy strategies.
    require(isinstance(planning_draft, dict) and digest(planning_draft) == context.get('scopeDigest')
            and planning_draft.get('inventoryDigest') == context.get('sourceInventoryDigest')
            and planning_draft.get('assessmentVersion') == context.get('assessmentVersion')
            and context.get('dataStrategy') in {EXTERNAL_DATA_STRATEGY, planning_draft.get('dataStrategy')}
            and planning_draft.get('workflow') == 'SOURCE_FIRST'
            and planning_draft.get('mode') == 'SELECTED_WORKLOADS', 'PREPARATION_SCOPE_BINDING_MISMATCH')
    planned = planning_draft.get('resources')
    require(isinstance(planned, list) and 0 < len(planned) <= 2000
            and all(isinstance(r, dict) for r in planned), 'PLANNED_SCOPE_INVALID')
    # Validate the complete context before downloading any artifact. Mapping
    # and rendered digests are replaced with the verified results below.
    fields = set(ValidationBinding.model_fields) - {'exportId','exportManifestDigest','mappingDigest','renderedManifestDigest'}
    require(fields <= set(context), 'PREPARATION_TARGET_CONTEXT_INCOMPLETE')
    base = {k: context[k] for k in fields}
    require(context.get('exportId') == export.get('exportId'), 'PREPARATION_EXPORT_BINDING_MISMATCH')
    require(base['targetPlatform'] in {'EKS','AKS','GKE','OPENSHIFT','SELF_MANAGED_KUBERNETES'},
            'PREPARATION_PLATFORM_UNSUPPORTED')
    try:
        binding = ValidationBinding(**base, exportId=export.get('exportId'),
                                    exportManifestDigest=digest(export), mappingDigest='0'*64,
                                    renderedManifestDigest='0'*64)
    except ValidationError:
        require(False, 'PREPARATION_TARGET_CONTEXT_INVALID')
    coverage, resolved, planned = _resolve_plain_export(export, context, workspace_artifacts, planned,
                                               read_bundle=read_bundle, confirmations=confirmations)
    if use_collected_image_references:
        resolved = bind_collected_image_references(resolved, workspace_artifacts)
    candidate = _render_resolved_export(export, context, workspace_artifacts, planned, coverage, resolved,
                                       namespace_mappings=namespace_mappings, storage_mappings=storage_mappings,
                                       image_mappings=image_mappings, claim_bindings=claim_bindings,
                                       source_resources=source_resources)
    binding = ValidationBinding(**{**binding.model_dump(), 'mappingDigest':candidate['mappingDigest'],
                                   'renderedManifestDigest':candidate['manifestDigest']})
    publication = prepare_publication(candidate, binding, export, resolved, image_mappings, allowed_repositories)
    resource_report = assess_target_resources(candidate, binding, target_observations, ownership_reviews, now=now)
    registry_report = assess_publication(publication, binding, registry_observations, now=now)
    # Source prerequisites and controller-managed claims are deliberately kept
    # separate from ordinary resource GET classification and never marked ready.
    blockers = ['AUTHORIZED_TARGET_EXECUTOR_REQUIRED', 'RUNTIME_VALIDATION_REQUIRED']
    if coverage['targetPrerequisiteCount']:
        blockers.append('TARGET_PREREQUISITES_REQUIRED')
    if candidate['controllerManagedClaims']:
        blockers.append('CONTROLLER_MANAGED_CLAIMS_RUNTIME_EVIDENCE_REQUIRED')
    if any(f['action'] not in {'CREATE_CANDIDATE','REUSE_CANDIDATE'} for f in resource_report['findings']):
        blockers.append('TARGET_RESOURCE_REVIEW_REQUIRED')
    if not registry_report['allManifestDigestsObserved']:
        blockers.append('TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED')
    if publication['requests']:
        blockers.append('WORKLOAD_IMAGE_PULL_AUTHORIZATION_REQUIRED')
    package = {'schemaVersion':1, 'binding':binding.model_dump(mode='json'),
               'documents':candidate['documents'], 'controllerManagedClaims':candidate['controllerManagedClaims'],
               'publicationPlan':publication}
    report = {'status':'TARGET_PACKAGE_CANDIDATE', 'packageDigest':digest(package),
              'bindingDigest':digest(package['binding']), 'sourceCoverage':coverage,
              'targetResources':resource_report, 'registry':registry_report,
              'renderedResourceCount':len(candidate['documents']),
              'controllerManagedClaimCount':len(candidate['controllerManagedClaims']),
              'controllerManagedClaims':candidate['controllerManagedClaims'],
              'publicationRequestCount':len(publication['requests']),
              'blockers':blockers, 'targetReady':False, 'executionReady':False}
    if 'baseMappingDigest' in candidate:
        report['baseMappingDigest'] = candidate['baseMappingDigest']
    return {'package':package, 'report':report}


def build_admission_plan(package, expected_package_digest, *, plan_id, version, created_at, valid_until,
                         executor_registration_digest=None):
    """Build admission-only tasks from a trusted, server-owned rendered package.

    The caller supplies the digest from its verified package record. The
    returned task inputs are private and belong in the worker's input store.
    """
    require(isinstance(package, dict) and package.get("schemaVersion") == 1,
            "VALIDATION_PACKAGE_INVALID")
    require(digest(package) == expected_package_digest, "VALIDATION_PACKAGE_CHANGED")

    documents = package.get("documents")
    require(isinstance(documents, list) and 0 < len(documents) <= 2000
            and all(isinstance(document, dict) for document in documents),
            "VALIDATION_PACKAGE_DOCUMENTS_INVALID")
    try:
        binding = ValidationBinding.model_validate(package.get("binding"))
    except ValidationError:
        require(False, "VALIDATION_PACKAGE_BINDING_INVALID")
    require(digest(documents) == binding.renderedManifestDigest,
            "VALIDATION_RENDERED_MANIFESTS_CHANGED")
    identities = [validate_admission_document(document) for document in documents]
    require(len(set(identities)) == len(identities), "VALIDATION_PACKAGE_DUPLICATE_RESOURCE")

    task_inputs = {f"admission-{index}": document for index, document in enumerate(documents, 1)}
    tasks = [
        ValidationTask(
            taskId=task_id, capability="KUBERNETES_ADMISSION",
            inputDigest=digest(document), validationMode="TARGET_CONTEXT",
        )
        for task_id, document in task_inputs.items()
    ]
    plan = ValidationPlan(
        planId=plan_id, version=version, binding=binding, tasks=tasks,
        executorRegistrationDigest=executor_registration_digest,
        createdAt=created_at, validUntil=valid_until,
    )
    return plan, task_inputs


def run_nonpersisting_check(plan, task, task_input, transport, assert_authorized):
    """Dispatch only explicitly approved dry-run/SAR operations.

    The caller must authenticate the target, enforce the lease and validate the
    approved task contract; assert_authorized is called by every core operation.
    No real worker registration, enqueue, or actual runtime readiness claim.
    """
    require(any(t==task for t in plan.tasks),'VALIDATION_TASK_NOT_FOUND')
    require(task.validationMode=='TARGET_CONTEXT' and digest(task_input)==task.inputDigest,'TASK_INPUT_CHANGED')
    core=KubernetesCoreChecks(transport,assert_authorized)
    if task.capability=='KUBERNETES_ADMISSION': return core.admission(task_input,task.inputDigest)
    if task.capability=='IDENTITY': return core.authorization(task_input,task.inputDigest)
    require(False,'VALIDATION_TASK_ADAPTER_UNAVAILABLE')
