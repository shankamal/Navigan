"""Post-expiry read-only observation of an immutable, fully confirmed stage."""
from datetime import datetime, timezone
import json
import re

from .staging_eks_reads import EksStagingReadTransport
from .staging_execution import CONTROLLERS, ORDER, UID, _controller_status, owned_identity
from .staging_readiness import _identity, _path
from .storage_evidence import storage_bytes
from .validation_contracts import ValidationPlan
from .validation_preparation import DNS, PreparationError, digest, require, validate_admission_document
from .validation_scope import resource_key


def historical_scope(row):
    """Derive exact paths and expected UIDs from historic server-owned inputs.

    Do not use the current source draft, expired admission context or the
    preflight absence check. No browser-supplied scope or arbitrary path.
    """
    historic = row["plan"]
    plan = ValidationPlan.model_validate_json(json.dumps(historic["prepared_plan"]))
    context = historic["context"]
    require(historic["status"] == "COMPLETED" and plan.planId == historic["plan_id"]
            and plan.plan_digest() == historic["plan_digest"] == historic["approved_plan_digest"]
            and digest(context) == historic["context_digest"]
            and plan.binding.targetPlatform == "EKS"
            and plan.binding.targetClusterId == context["targetClusterId"]
            and plan.binding.customerId == context["customerId"]
            and plan.binding.migrationId == historic["migration_id"],
            "STAGING_VERIFICATION_SEAL_CHANGED")
    inputs = row["task_inputs"]
    receipts = row["receipts"]
    expected = {task.taskId: task for task in plan.tasks}
    require(0 < len(expected) <= 2000 and set(inputs) == set(expected)
            and len(expected) == len(plan.tasks) == len(receipts)
            and {r["task_id"] for r in receipts} == set(expected),
            "STAGING_VERIFICATION_RECEIPTS_INVALID")
    deadline = datetime.fromisoformat(row["original_deadline"])
    by_task = {r["task_id"]: r for r in receipts}
    docs, tasks, uids, claims = {}, [], {}, {}
    for task_id, task in expected.items():
        doc = inputs[task_id]
        key = validate_admission_document(doc)
        receipt = by_task[task_id]
        require(key[1] in ORDER and key not in docs and task.capability == "KUBERNETES_ADMISSION"
                and task.validationMode == "TARGET_CONTEXT"
                and digest(doc) == task.inputDigest == receipt["input_digest"]
                and receipt["identity"] == _identity(key) and receipt["status"] == "CREATED"
                and isinstance(receipt["object_uid"], str) and UID.fullmatch(receipt["object_uid"])
                and datetime.fromisoformat(receipt["confirmed_at"]) < deadline,
                "STAGING_VERIFICATION_RECEIPTS_INVALID")
        docs[key] = doc
        uids[task_id] = receipt["object_uid"]
        tasks.append((task, key, doc))
        if key[1] == "StatefulSet":
            spec = doc["spec"]
            replicas = spec.get("replicas", 1)
            start = (spec.get("ordinals") or {}).get("start", 0)
            require(type(replicas) is int and 0 <= replicas <= 2000 and type(start) is int
                    and 0 <= start <= 2147483647 and start + replicas <= 2147483648,
                    "STAGING_VERIFICATION_CLAIMS_INVALID")
            for template in spec.get("volumeClaimTemplates") or []:
                name = template["metadata"]["name"]
                require(isinstance(name, str) and DNS.fullmatch(name), "STAGING_VERIFICATION_CLAIMS_INVALID")
                for ordinal in range(start, start + replicas):
                    claim = ("v1", "PersistentVolumeClaim", key[2], f"{name}-{key[3]}-{ordinal}")
                    require(claim not in claims and len(claim[3]) <= 253 and len(claims) < 2000,
                            "STAGING_VERIFICATION_CLAIMS_INVALID")
                    claims[claim] = template["spec"]
    ordered = [docs[k] for k in sorted(docs)]
    require(digest(ordered) == plan.binding.renderedManifestDigest and len(set(uids.values())) == len(uids),
            "STAGING_VERIFICATION_SEAL_CHANGED")
    expected_claims = context["sourcePreparation"]["targetPreview"]["report"]["controllerManagedClaims"]
    require(len(expected_claims) == len(claims) and set(map(resource_key, expected_claims)) == set(claims)
            and not set(claims).intersection(docs), "STAGING_VERIFICATION_CLAIMS_INVALID")
    namespaces = sorted({key[2] for key in docs})
    scope = {"plan": plan, "documents": ordered, "claims": sorted(claims), "namespaces": namespaces,
             "paths": frozenset([_path(key) for key in set(docs) | set(claims)]
                                + [f"/api/v1/namespaces/{ns}" for ns in namespaces])}
    return scope, tasks, uids, claims


def claim_status(obj, expected):
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    requested = storage_bytes((expected.get("resources") or {}).get("requests", {}).get("storage"))
    actual_request = storage_bytes((spec.get("resources") or {}).get("requests", {}).get("storage"))
    capacity = storage_bytes((status.get("capacity") or {}).get("storage"))
    if (requested is None or actual_request is None or capacity is None
            or spec.get("storageClassName") != expected.get("storageClassName")
            or set(spec.get("accessModes") or []) != set(expected.get("accessModes") or [])
            or spec.get("volumeMode", "Filesystem") != expected.get("volumeMode", "Filesystem")
            or actual_request < requested or capacity < requested):
        return "PENDING" if status.get("phase") != "Bound" else "INCONCLUSIVE"
    return "READY" if status.get("phase") == "Bound" and spec.get("volumeName") else "PENDING"


def observe(scope, tasks, uids, claims, transport, authorize, *, clock):
    resources, generated = [], []
    for task, key, doc in tasks:
        authorize()
        code, obj = transport.get(_path(key))
        state = "MISSING" if code == 404 else "ACCESS_DENIED" if code in {401, 403} else "INCONCLUSIVE"
        if code == 200:
            try:
                owned_identity(key, obj, uids[task.taskId])
                if key[1] in CONTROLLERS:
                    # A scaled-down replacement spec must not satisfy the
                    # original sealed replica floor merely by retaining UID.
                    if key[1] in {"Deployment", "StatefulSet"} and (
                        (obj.get("spec") or {}).get("replicas", 1) != doc["spec"].get("replicas", 1)
                    ):
                        state = "PENDING"
                    else:
                        state = _controller_status(key[1], obj)
                elif key[1] == "PersistentVolumeClaim":
                    state = claim_status(obj, doc["spec"])
                else:
                    state = "CONFIGURED"
            except PreparationError as error:
                if str(error) == "STAGING_OBJECT_IDENTITY_UNVERIFIED":
                    state = "IDENTITY_MISMATCH"
            except (TypeError, KeyError, ValueError):
                pass
        resources.append({**_identity(key), "status": state})
    for key in scope["claims"]:
        authorize()
        code, obj = transport.get(_path(key))
        state = "PENDING" if code == 404 else "INCONCLUSIVE"
        if code == 200:
            try:
                owned_identity(key, obj)
                state = claim_status(obj, claims[key])
            except (PreparationError, TypeError, KeyError, ValueError):
                pass
        generated.append({**_identity(key), "status": state})
    healthy = all(x["status"] in {"READY", "CONFIGURED"} for x in resources) and all(
        x["status"] == "READY" for x in generated)
    return {"status": "HEALTHY" if healthy else "VERIFICATION_PENDING",
            "observedAt": clock().isoformat(), "resources": resources, "controllerManagedClaims": generated,
            "healthScope": "CONTROLLER_READINESS_AND_PVC_BINDING",
            "applicationFunctionalHealth": "NOT_TESTED", "dataMigration": "NOT_PERFORMED",
            "trafficCutover": "NOT_PERFORMED"}


def run_verification_once(session, stopped, *, target_id, cluster_arn, region, role_arn,
                          transaction=None, transport_factory=EksStagingReadTransport,
                          clock=lambda: datetime.now(timezone.utc)):
    if transaction is None:
        from navigan.shared.database import transaction
    secret = "STAGING_DB_SECRET_ARN"
    with transaction(secret) as db:
        job = db.execute("SELECT * FROM migration_management.staging_verification_claim()").fetchone()
    if not job:
        return {"processed": False}

    def bound_inputs():
        require(not stopped.is_set(), "STAGING_WORKER_STOPPING")
        with transaction(secret) as db:
            result = db.execute("SELECT migration_management.staging_verification_inputs(%s,%s) AS inputs",
                                [job["job_id"], job["lease_token"]]).fetchone()
        require(bool(result and result["inputs"]), "STAGING_VERIFICATION_LEASE_INACTIVE")
        return result["inputs"]

    try:
        initial = bound_inputs()
        require(datetime.fromisoformat(initial["original_deadline"]) <= clock(),
                "STAGING_VERIFICATION_ORIGINAL_WINDOW_ACTIVE")
        scope, tasks, uids, claims = historical_scope(initial)
        registration = initial["registration"]
        require(registration["target_cluster_id"] == target_id == scope["plan"].binding.targetClusterId
                and registration["cluster_arn"] == cluster_arn and registration["worker_role_arn"] == role_arn
                and set(scope["namespaces"]) <= set(registration["allowed_namespaces"]),
                "STAGING_VERIFICATION_BINDING_CHANGED")
        frozen = digest(initial)

        def authorize():
            require(clock() < datetime.fromisoformat(initial["deadline"])
                    and digest(bound_inputs()) == frozen, "STAGING_VERIFICATION_LEASE_INACTIVE")

        authorize()
        transport = transport_factory(scope=scope, target_id=target_id, registered_arn=cluster_arn,
            region=region, allowed_namespaces=registration["allowed_namespaces"], role_arn=role_arn, session=session)
        report = observe(scope, tasks, uids, claims, transport, authorize, clock=clock)
        authorize()
        with transaction(secret) as db:
            result = db.execute("SELECT migration_management.staging_verification_complete(%s,%s,%s::jsonb) AS done",
                                [job["job_id"], job["lease_token"], json.dumps(report)]).fetchone()
            require(result and result["done"], "STAGING_VERIFICATION_COMPLETION_REJECTED")
        return {"processed": True, "status": "PASSED" if report["status"] == "HEALTHY" else "FAILED"}
    except Exception as error:
        with transaction(secret) as db:
            db.execute("SELECT migration_management.staging_verification_fail(%s,%s)", [job["job_id"], job["lease_token"]])
        code = str(error) if isinstance(error, PreparationError) else ""
        return {"processed": True, "status": "FAILED",
                "code": code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,100}", code) else "STAGING_VERIFICATION_FAILED"}
