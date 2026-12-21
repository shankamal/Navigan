"""RetailFlow staging preflight, separate from admission validation.

Inputs come from server-owned migration records and sealed admission inputs.
The read-only collector is for a separately registered private staging worker.
No function authorizes writes, starts a workload, reads Secret bodies or
accepts observations from a browser. Admission approval is not stage approval.
"""
from datetime import datetime, timezone
import json
import re

from pydantic import ValidationError

from .validation_contracts import ValidationPlan
from .validation_core import scope_path
from .validation_preparation import DNS, NAMESPACED, PreparationError, digest, require, validate_admission_document
from .validation_rendering import WORKLOADS, _pod_spec
from .validation_scope import FIELDS, prerequisite_key, resource_key, reviewed_job_keys, replay_mapping_digest
from .validation_target_resources import assess_target_resources

ECR_IMAGE = re.compile(
    r"(?P<account>[0-9]{12})\.dkr\.ecr\.(?P<region>[a-z0-9-]+)\.amazonaws\.com/"
    r"(?P<repository>[a-z0-9]+(?:[._/-][a-z0-9]+)*)@(?P<digest>sha256:[a-f0-9]{64})"
)


def _identity(key):
    return dict(zip(FIELDS, key))


def _path(key):
    api, kind, namespace, name = key
    return scope_path(api, namespace, NAMESPACED[(api, kind)]) + "/" + name


def _image_references(documents):
    images = set()
    for doc in documents:
        if doc["kind"] not in WORKLOADS:
            continue
        for field in ("containers", "initContainers"):
            for container in _pod_spec(doc).get(field, []):
                image = container.get("image")
                require(isinstance(image, str) and len(image) <= 1024,
                        "STAGING_IMAGE_REFERENCE_INVALID")
                images.add(image)
    return sorted(images)


def _secret_references(documents):
    """Only reference identities, never Secret values or key names."""
    uses = {}
    def record(namespace, name, purpose):
        require(isinstance(name, str) and 0 < len(name) <= 253 and DNS.fullmatch(name),
                "STAGING_SECRET_REFERENCE_INVALID")
        uses.setdefault(("v1", "Secret", namespace, name), set()).add(purpose)
    for doc in documents:
        _, kind, ns, _ = validate_admission_document(doc)
        if kind == "ServiceAccount":
            for ref in doc.get("imagePullSecrets") or []:
                record(ns, ref.get("name"), "IMAGE_PULL")
            for ref in doc.get("secrets") or []:
                record(ns, ref.get("name"), "SERVICE_ACCOUNT")
        elif kind == "Ingress":
            for tls in (doc.get("spec") or {}).get("tls") or []:
                if tls.get("secretName"):
                    record(ns, tls["secretName"], "INGRESS_TLS")
        elif kind in WORKLOADS:
            pod = _pod_spec(doc)
            for ref in pod.get("imagePullSecrets") or []:
                record(ns, ref.get("name"), "IMAGE_PULL")
            for volume in pod.get("volumes") or []:
                if "secret" in volume:
                    record(ns, volume["secret"].get("secretName"), "APPLICATION")
                for source in (volume.get("projected") or {}).get("sources") or []:
                    if "secret" in source:
                        record(ns, source["secret"].get("name"), "APPLICATION")
            for field in ("containers", "initContainers"):
                for container in pod.get(field) or []:
                    for env in container.get("env") or []:
                        reference = (env.get("valueFrom") or {}).get("secretKeyRef")
                        if reference is not None:
                            record(ns, reference.get("name"), "APPLICATION")
                    for env in container.get("envFrom") or []:
                        if "secretRef" in env:
                            record(ns, env["secretRef"].get("name"), "APPLICATION")
    return uses


def build_scope(row, migration, task_inputs):
    """Reconcile all selected identities against exact sealed documents.

    Controller-created claims must be covered by the rendered StatefulSet
    templates; Namespace and Secret prerequisites are never write tasks.
    """
    require(row.get("status") == "COMPLETED", "STAGING_ADMISSION_NOT_COMPLETED")
    try:
        plan = ValidationPlan.model_validate_json(json.dumps(row["prepared_plan"]))
    except (KeyError, TypeError, ValueError, ValidationError):
        raise PreparationError("STAGING_ADMISSION_PLAN_INVALID") from None
    context = row.get("context") or {}
    draft = migration.get("planning_draft") or {}
    source_preparation = context.get("sourcePreparation") or {}
    binding_fields = ("customerId", "sourceClusterId", "assessmentVersion", "sourceInventoryDigest",
                      "targetClusterId", "targetPlatform", "targetInventoryDigest", "scopeDigest",
                      "workspaceId", "dataStrategy", "migrationVersion")
    require(all(context.get(field) == getattr(plan.binding, field) for field in binding_fields)
            and source_preparation.get("exportId") == plan.binding.exportId
            and source_preparation.get("exportManifestDigest") == plan.binding.exportManifestDigest
            and context.get("executorRegistrationDigest") == plan.executorRegistrationDigest,
            "STAGING_CONTEXT_CHANGED")
    require(plan.planId == row.get("plan_id")
            and plan.plan_digest() == row.get("plan_digest") == row.get("approved_plan_digest")
            and context and digest(context) == row.get("context_digest")
            and plan.binding.migrationId == migration.get("migration_id") == row.get("migration_id")
            and plan.binding.customerId == migration.get("customer_id")
            and plan.binding.sourceClusterId == (migration.get("source_configuration") or {}).get("sourceClusterId")
            and plan.binding.migrationVersion == migration.get("version")
            and plan.binding.targetClusterId == (migration.get("target_configuration") or {}).get("clusterId")
            and plan.binding.targetPlatform == migration.get("target_platform")
            and plan.binding.scopeDigest == digest(draft)
            and context.get("scopeDigest") == plan.binding.scopeDigest
            and context.get("targetConfigurationDigest") == digest(migration.get("target_configuration"))
            and draft.get("assessmentVersion") == plan.binding.assessmentVersion
            and draft.get("inventoryDigest") == plan.binding.sourceInventoryDigest,
            "STAGING_CONTEXT_CHANGED")
    require(row.get("approved_by") and row["approved_by"] not in {row.get("created_by"), row.get("submitted_by")}
            and row.get("submitted_by"), "STAGING_ADMISSION_APPROVAL_INVALID")
    require(draft.get("mode") == "SELECTED_WORKLOADS" and draft.get("workflow") == "SOURCE_FIRST"
            and draft.get("dataStrategy") == plan.binding.dataStrategy,
            "STAGING_SCOPE_INVALID")
    require(isinstance(task_inputs, dict) and set(task_inputs) == {t.taskId for t in plan.tasks},
            "STAGING_ADMISSION_INPUTS_MISMATCH")
    documents = {}
    for task in plan.tasks:
        doc = task_inputs[task.taskId]
        require(task.capability == "KUBERNETES_ADMISSION" and task.validationMode == "TARGET_CONTEXT"
                and digest(doc) == task.inputDigest, "STAGING_ADMISSION_INPUTS_MISMATCH")
        key = validate_admission_document(doc)
        require(key not in documents, "STAGING_DUPLICATE_RESOURCE")
        documents[key] = doc
    ordered = [documents[key] for key in sorted(documents)]
    require(digest(ordered) == plan.binding.renderedManifestDigest, "STAGING_MANIFEST_DIGEST_MISMATCH")

    planned = draft.get("resources") or []
    require(0 < len(planned) <= 2000 and all(r.get("treatment") in {"MIGRATE", "RECREATE", "RETIRE"}
            for r in planned), "STAGING_SCOPE_INVALID")
    all_keys = [resource_key(r) for r in planned]
    require(len(all_keys) == len(set(all_keys)), "STAGING_SCOPE_INVALID")
    selected = {resource_key(r) for r in planned if r["treatment"] != "RETIRE"}
    prerequisites = {key for key in selected if prerequisite_key(key)}
    preview = ((context.get("sourcePreparation") or {}).get("targetPreview") or {}).get("report") or {}
    decisions = (source_preparation.get("coverage") or {}).get("historicalJobExclusions", [])
    if decisions:
        require(isinstance(decisions, list) and len(decisions) <= 100
                and decisions == (preview.get("sourceCoverage") or {}).get("historicalJobExclusions")
                and replay_mapping_digest(preview.get("baseMappingDigest"), decisions) == plan.binding.mappingDigest,
                "STAGING_REPLAY_EVIDENCE_INVALID")
        # Only the approved decision set may close a gap in the saved scope.
        excluded = reviewed_job_keys(planned, decisions)
        require(excluded.isdisjoint(documents)
                and all(resource_key(item["parent"]) in documents for item in decisions),
                "STAGING_REPLAY_EVIDENCE_INVALID")
        selected -= excluded
    claims_raw = preview.get("controllerManagedClaims")
    require(isinstance(claims_raw, list), "STAGING_CLAIM_EVIDENCE_INVALID")
    claims = {resource_key(r) for r in claims_raw}
    require(len(claims) == len(claims_raw) and all(k[:2] == ("v1", "PersistentVolumeClaim") for k in claims),
            "STAGING_CLAIM_EVIDENCE_INVALID")
    represented = set()
    for key, doc in documents.items():
        if key[1] != "StatefulSet":
            continue
        spec = doc["spec"]
        replicas = spec.get("replicas", 1)
        ordinal = (spec.get("ordinals") or {}).get("start", 0)
        require(type(replicas) is int and 0 <= replicas <= 2000 and type(ordinal) is int
                and 0 <= ordinal <= 2147483647 and ordinal + replicas <= 2147483648,
                "STAGING_CLAIM_EVIDENCE_INVALID")
        for template in spec.get("volumeClaimTemplates") or []:
            name = template["metadata"]["name"]
            require(isinstance(name, str) and DNS.fullmatch(name), "STAGING_CLAIM_EVIDENCE_INVALID")
            for n in range(ordinal, ordinal + replicas):
                claim = ("v1", "PersistentVolumeClaim", key[2], f"{name}-{key[3]}-{n}")
                require(len(claim[3]) <= 253 and DNS.fullmatch(claim[3]) and claim not in represented,
                        "STAGING_CLAIM_EVIDENCE_INVALID")
                represented.add(claim)
                require(len(represented) <= 2000, "STAGING_CLAIM_EVIDENCE_INVALID")
    require(represented == claims and not claims.intersection(documents)
            and set(documents).isdisjoint(prerequisites)
            and selected == set(documents) | claims | prerequisites,
            "STAGING_SCOPE_COVERAGE_MISMATCH")
    namespaces = sorted({key[2] for key in documents} | {key[2] for key in prerequisites if key[1] == "Secret"})
    require(all(key[3] in namespaces for key in prerequisites if key[1] == "Namespace"),
            "STAGING_NAMESPACE_SCOPE_MISMATCH")
    secret_uses = _secret_references(ordered)
    return {
        "plan": plan, "documents": ordered, "claims": sorted(claims),
        "prerequisites": sorted(prerequisites, key=str), "namespaces": namespaces,
        "images": _image_references(ordered), "selectedCount": len(selected),
        "secretUses": secret_uses,
        "paths": frozenset([_path(k) for k in set(documents) | claims]
                           + [f"/api/v1/namespaces/{ns}" for ns in namespaces]),
    }


def admission_current(scope, run, now):
    """Only current, complete exact admission findings are usable."""
    plan = scope["plan"]
    if not (plan.createdAt <= now < plan.validUntil and isinstance(run, dict)
            and run.get("status") == "COMPLETED"):
        return False
    expected = {task.taskId: task.inputDigest for task in plan.tasks}
    documents = {digest(doc): validate_admission_document(doc) for doc in scope["documents"]}
    findings = run.get("admissionFindings")
    if not isinstance(findings, list) or len(findings) != len(expected):
        return False
    seen = set()
    for finding in findings:
        task_id = finding.get("taskId")
        if (task_id not in expected or task_id in seen or finding.get("outcome") != "PASSED"
                or finding.get("reason") is not None
                or finding.get("resource") != _identity(documents[expected[task_id]])):
            return False
        seen.add(task_id)
    return seen == set(expected)


def pending_report(scope, run, *, now):
    """Safe additive API report: no manifests, secret values or worker authority."""
    current = admission_current(scope, run, now)
    blockers = ["FRESH_STAGING_PREFLIGHT_REQUIRED", "STAGING_EXECUTOR_REQUIRED",
                "TARGET_RESOURCE_REVIEW_REQUIRED", "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
                "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED"]
    if scope["prerequisites"] or scope["secretUses"]:
        blockers.append("TARGET_PREREQUISITES_REQUIRED")
    if scope["claims"]:
        blockers.append("CONTROLLER_MANAGED_CLAIM_REVIEW_REQUIRED")
    if scope["images"]:
        blockers.append("TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED")
    if not current:
        blockers.append("ADMISSION_EVIDENCE_NOT_CURRENT")
    return {
        "status": "PREFLIGHT_REQUIRED",
        "executionReady": False,
        "admissionCurrent": current,
        "selectedResources": scope["selectedCount"],
        "renderedResources": len(scope["documents"]),
        "prerequisites": [{**_identity(k), "status": "PENDING_TARGET_EVIDENCE"} for k in scope["prerequisites"]],
        "secretReferences": [{**_identity(k), "purposes": sorted(uses),
                              "selected": k in scope["prerequisites"], "status": "PENDING_TARGET_EVIDENCE"}
                             for k, uses in sorted(scope["secretUses"].items())],
        "controllerManagedClaims": [{**_identity(k), "status": "PENDING_TARGET_EVIDENCE"} for k in scope["claims"]],
        "images": [{"targetImage": image, "status": "PENDING_DIGEST_EVIDENCE"} for image in scope["images"]],
        "blockers": blockers,
        "postStageChecks": ["WORKLOAD_SCHEDULING", "IMAGE_PULL", "APPLICATION_HEALTH"]
                           + (["CONTROLLER_MANAGED_CLAIM_BINDING"] if scope["claims"] else []),
    }


def _exact_object(status, resource, key):
    """Return only a redacted classification; malformed responses fail closed."""
    api, kind, namespace, name = key
    if not isinstance(resource, dict):
        return "INCONCLUSIVE"
    if status == 200:
        meta = resource.get("metadata") or {}
        if (resource.get("apiVersion"), resource.get("kind"), meta.get("namespace"), meta.get("name")) != key:
            return "INCONCLUSIVE"
        if not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp"):
            return "INCONCLUSIVE"
        return "EXISTS_REVIEW_REQUIRED"
    if status == 404:
        details = resource.get("details") or {}
        plural = NAMESPACED[(api, kind)]
        group = "" if api == "v1" else api.split("/")[0]
        if (resource.get("apiVersion") == "v1" and resource.get("kind") == "Status"
                and resource.get("status") == "Failure" and resource.get("reason") == "NotFound"
                and resource.get("code") == 404 and details.get("name") == name
                and details.get("kind") == plural and details.get("group", "") == group):
            return "ABSENT"
    return "INCONCLUSIVE"


def collect_preflight(scope, run, *, exact_get, ecr_client, allowed_repositories, authorize,
                      clock=lambda: datetime.now(timezone.utc)):
    """Read exact objects and registry manifests using a registered worker.

    exact_get must be its target-bound GET-only transport; authorize must
    renew/check its staging lease and registration before every external call.
    ECR registry scope is server-authorized, never derived from a browser.
    Secret disposition, image pull authorization, staging traffic/data review
    and the separate deployment approval are intentionally still blockers.
    """
    now = clock()
    report = pending_report(scope, run, now=now)
    if not report["admissionCurrent"]:
        return report
    plan = scope["plan"]
    binding = plan.binding
    binding_digest = digest(binding.model_dump(mode="json"))
    namespace_status = {}
    observations = []
    for ns in scope["namespaces"]:
        authorize()
        status, obj = exact_get(f"/api/v1/namespaces/{ns}")
        meta = (obj.get("metadata") or {}) if isinstance(obj, dict) else {}
        namespace_status[ns] = bool(status == 200 and isinstance(obj, dict)
            and obj.get("apiVersion") == "v1" and obj.get("kind") == "Namespace"
            and meta.get("name") == ns and meta.get("uid") and not meta.get("deletionTimestamp")
            and (obj.get("status") or {}).get("phase") == "Active")
    for doc in scope["documents"]:
        key = validate_admission_document(doc)
        path = _path(key)
        if not namespace_status[key[2]]:
            continue
        authorize()
        status, resource = exact_get(path)
        observations.append({**_identity(key), "bindingDigest": binding_digest, "requestPath": path,
            "observedAt": clock().isoformat(), "httpStatus": status, "resource": resource,
            "apiServed": status in {200, 404}, "namespaceActive": True})
    candidate = {"documents": scope["documents"], "manifestDigest": binding.renderedManifestDigest,
                 "mappingDigest": binding.mappingDigest, "preparationStatus": "TARGET_CANDIDATE_RENDERED"}
    report["targetResources"] = assess_target_resources(candidate, binding, observations, [], now=clock())["findings"]
    for finding in report["prerequisites"]:
        if finding["kind"] == "Namespace":
            finding["status"] = "ACTIVE" if namespace_status.get(finding["name"]) else "NAMESPACE_UNAVAILABLE"
        else:
            finding["status"] = "APPROVED_SECRET_CONFIGURATION_EVIDENCE_REQUIRED"
    report["namespaces"] = [{"name": ns, "active": active} for ns, active in namespace_status.items()]
    for finding, key in zip(report["controllerManagedClaims"], scope["claims"]):
        if namespace_status.get(key[2]):
            authorize()
            status, resource = exact_get(_path(key))
            finding["status"] = _exact_object(status, resource, key)
    # Validate the exact digest using authenticated ECR BatchGetImage, not a tag
    # or mere repository existence. A manifest is not a successful node pull.
    from hashlib import sha256
    for finding in report["images"]:
        image = finding["targetImage"]
        match = ECR_IMAGE.fullmatch(image)
        repository = image.split("@", 1)[0]
        if not match or repository not in allowed_repositories:
            finding["status"] = "REGISTRY_DESTINATION_NOT_AUTHORIZED"
            continue
        authorize()
        try:
            client = ecr_client(match["region"])
            response = client.batch_get_image(registryId=match["account"],
                repositoryName=match["repository"], imageIds=[{"imageDigest": match["digest"]}])
            entries = response.get("images") or []
            entry = entries[0] if len(entries) == 1 and not response.get("failures") else {}
            manifest = entry.get("imageManifest")
            if (entry.get("registryId") == match["account"] and entry.get("repositoryName") == match["repository"]
                    and (entry.get("imageId") or {}).get("imageDigest") == match["digest"]
                    and isinstance(manifest, str) and 0 < len(manifest.encode()) <= 8 * 1024 * 1024
                    and "sha256:" + sha256(manifest.encode()).hexdigest() == match["digest"]):
                finding["status"] = "DIGEST_OBSERVED"
            else:
                finding["status"] = "DIGEST_UNVERIFIED"
        except Exception:
            finding["status"] = "REGISTRY_OBSERVATION_UNAVAILABLE"
    authorize()
    report["observedAt"] = clock().isoformat()
    report["status"] = "PREFLIGHT_OBSERVED_WITH_BLOCKERS"
    report["blockers"] = ["STAGING_EXECUTOR_REQUIRED", "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
                          "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED"]
    if (not all(namespace_status.values()) or report["secretReferences"]
            or any(f["kind"] == "Secret" for f in report["prerequisites"])):
        report["blockers"].append("TARGET_PREREQUISITES_REQUIRED")
    if any(f["action"] != "CREATE_CANDIDATE" for f in report["targetResources"]):
        report["blockers"].append("TARGET_RESOURCE_REVIEW_REQUIRED")
    if any(f["status"] != "ABSENT" for f in report["controllerManagedClaims"]):
        report["blockers"].append("CONTROLLER_MANAGED_CLAIM_REVIEW_REQUIRED")
    if any(f["status"] != "DIGEST_OBSERVED" for f in report["images"]):
        report["blockers"].append("TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED")
    if not admission_current(scope, run, clock()):
        report["blockers"].append("ADMISSION_EVIDENCE_NOT_CURRENT")
    return report
