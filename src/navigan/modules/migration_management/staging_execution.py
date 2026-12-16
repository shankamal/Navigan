"""Sealed create-only staging contract; admission results alone never authorize writes."""
from datetime import datetime, timezone
import json
import re

from .staging_readiness import _identity, _path, _exact_object, admission_current
from .staging_preflight import validate_report
from .validation_preparation import digest, require, validate_admission_document, NAMESPACED, DNS

# Initial supported staging kinds match the existing RetailFlow workload-only
# adapter. No RBAC grants, Secret/Namespace provisioning or arbitrary CRDs.
ORDER = {"ConfigMap": 0, "ServiceAccount": 1, "NetworkPolicy": 2, "Service": 3,
         "PersistentVolumeClaim": 4, "StatefulSet": 5, "Deployment": 6,
         "DaemonSet": 7, "Job": 8, "CronJob": 9, "Ingress": 10}
CONTROLLERS = {"Deployment", "StatefulSet", "DaemonSet", "Job"}
UID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
RV = re.compile(r"[0-9]{1,64}")


def stage_preflight(scope, run, report, *, now):
    validate_report(scope, run, report, now=now)
    require(admission_current(scope, run, now)
            and all(r["action"] == "CREATE_CANDIDATE" for r in report["targetResources"])
            and all(r["active"] is True for r in report["namespaces"])
            and all(r["status"] == "ABSENT" for r in report["controllerManagedClaims"])
            and all(r["status"] == "DIGEST_OBSERVED" for r in report["images"])
            and all(r["status"] == "ACTIVE" for r in report["prerequisites"] if r["kind"] == "Namespace"),
            "STAGING_PREFLIGHT_BLOCKED")
    # Secret configuration, effective node pull permissions and data/traffic
    # isolation are covered ONLY by the distinct exact-seal operator attestation.
    require(set(report["blockers"]) <= {
        "STAGING_EXECUTOR_REQUIRED", "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
        "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED", "TARGET_PREREQUISITES_REQUIRED",
    }, "STAGING_PREFLIGHT_BLOCKED")
    return True


def ordered_tasks(scope, task_inputs):
    tasks = []
    for task in scope["plan"].tasks:
        doc = task_inputs[task.taskId]
        key = validate_admission_document(doc)
        require(key[1] in ORDER and digest(doc) == task.inputDigest, "STAGING_KIND_OR_INPUT_UNSUPPORTED")
        tasks.append((task, key, doc))
    require(any(key[1] in CONTROLLERS for _, key, _ in tasks), "STAGING_NO_RUNTIME_WORKLOAD")
    return sorted(tasks, key=lambda item: (ORDER[item[1][1]], item[1]))


def guard_documents(identities):
    """Operator installs a plan-specific admission guard, with no bindings to
    the IAM principal supplied by this helper. Scope is the server-owned seal.
    Kubernetes RBAC cannot use resourceNames for create; the policy enforces
    exact names/resources/namespaces and denies all other mutations.
    """
    require(isinstance(identities, list) and 0 < len(identities) <= 2000,
            "STAGING_GUARD_SCOPE_INVALID")
    allowed = []
    for entry in identities:
        require(isinstance(entry, dict) and set(entry) == {"apiVersion", "kind", "namespace", "name"},
                "STAGING_GUARD_SCOPE_INVALID")
        api, kind, ns, name = (entry[k] for k in ("apiVersion", "kind", "namespace", "name"))
        require((api, kind) in NAMESPACED and kind in ORDER and isinstance(ns,str)
                and DNS.fullmatch(ns) and len(ns)<=63 and "." not in ns
                and ns not in {"kube-system","kube-public","kube-node-lease"}
                and isinstance(name,str) and len(name)<=253 and DNS.fullmatch(name),
                "STAGING_GUARD_SCOPE_INVALID")
        group = "" if api == "v1" else api.split("/")[0]
        version = api.rsplit("/",1)[-1]
        allowed.append("/".join((ns, group, version, NAMESPACED[(api,kind)], name)))
    require(len(allowed) == len(set(allowed)), "STAGING_GUARD_SCOPE_INVALID")
    # Deny on evaluation failure. The policy is limited to its dedicated EKS
    # group; existing controller and admission-validator identities stay intact.
    name = "navigan-staging-writer-exact-scope"
    base = {"apiVersion":"admissionregistration.k8s.io/v1"}
    expression = ("request.operation == 'CREATE' && (!has(request.subResource) || request.subResource == '') && object != null && "
        "(request.namespace + '/' + request.resource.group + '/' + request.resource.version + '/' + "
        "request.resource.resource + '/' + object.metadata.name) in " + json.dumps(sorted(allowed)))
    return [
        {**base,"kind":"ValidatingAdmissionPolicy","metadata":{"name":name},"spec":{
            "failurePolicy":"Fail","matchConstraints":{"resourceRules":[{
                "apiGroups":["*"],"apiVersions":["*"],"operations":["CREATE","UPDATE","DELETE","CONNECT"],
                "resources":["*/*"]}]},
            "matchConditions":[{"name":"staging-writer","expression":"'navigan-staging-writer' in request.userInfo.groups"}],
            "validations":[{"expression":expression,"message":"Only exact sealed staging creates are allowed."}]}},
        {**base,"kind":"ValidatingAdmissionPolicyBinding","metadata":{"name":name},"spec":{
            "policyName":name,"validationActions":["Deny"]}},
    ]


def assert_absent(transport, key):
    code, obj = transport.get(_path(key))
    require(_exact_object(code, obj, key) == "ABSENT", "STAGING_TARGET_NOT_ABSENT")


def owned_identity(key, obj, expected_uid=None):
    meta = obj.get("metadata") or {} if isinstance(obj,dict) else {}
    require(isinstance(obj,dict) and (obj.get("apiVersion"),obj.get("kind"),meta.get("namespace"),meta.get("name"))==key
            and isinstance(meta.get("uid"),str) and UID.fullmatch(meta["uid"])
            and isinstance(meta.get("resourceVersion"),str) and RV.fullmatch(meta["resourceVersion"])
            and (expected_uid is None or meta["uid"] == expected_uid) and not meta.get("deletionTimestamp"),
            "STAGING_OBJECT_IDENTITY_UNVERIFIED")
    return meta["uid"],meta["resourceVersion"]


def _controller_status(kind, obj):
    spec, status, meta = obj.get("spec") or {}, obj.get("status") or {}, obj.get("metadata") or {}
    generation=meta.get("generation")
    if kind == "Job":
        return "READY" if any(c.get("type")=="Complete" and c.get("status")=="True"
                              for c in status.get("conditions") or []) else "PENDING"
    observed=status.get("observedGeneration")
    if type(generation) is not int or type(observed) is not int or observed<generation:
        return "PENDING"
    if kind == "DaemonSet":
        desired=status.get("desiredNumberScheduled")
        fields=("numberReady","numberAvailable","updatedNumberScheduled")
    elif kind == "StatefulSet":
        desired=spec.get("replicas",1)
        fields=("readyReplicas","updatedReplicas")
        if spec.get("updateStrategy",{}).get("type","RollingUpdate") != "RollingUpdate":
            return "PENDING"
        if not status.get("currentRevision") or status.get("currentRevision")!=status.get("updateRevision"):
            return "PENDING"
    else:
        desired=spec.get("replicas",1)
        fields=("readyReplicas","availableReplicas","updatedReplicas")
    if type(desired) is not int or desired<=0:
        return "PENDING"
    return "READY" if all(type(status.get(f)) is int and status[f]>=desired for f in fields) else "PENDING"


def observe_runtime(scope, tasks, receipts, transport, authorize, *, clock):
    """Redacted controller/PVC observations, not application transaction tests."""
    resources=[]
    for task,key,_ in tasks:
        authorize()
        code,obj=transport.get(_path(key))
        state="INCONCLUSIVE"
        if code==200:
            try:
                owned_identity(key,obj,receipts[task.taskId])
                if key[1] in CONTROLLERS:
                    state=_controller_status(key[1],obj)
                elif key[1]=="PersistentVolumeClaim":
                    state="READY" if (obj.get("status") or {}).get("phase")=="Bound" else "PENDING"
                else:
                    state="CONFIGURED"
            except ValueError:
                pass
        resources.append({**_identity(key),"status":state})
    claims=[]
    for key in scope["claims"]:
        authorize()
        code,obj=transport.get(_path(key))
        state="PENDING"
        if code==200:
            try:
                owned_identity(key,obj)
                state="READY" if (obj.get("status") or {}).get("phase")=="Bound" else "PENDING"
            except ValueError:
                state="INCONCLUSIVE"
        elif _exact_object(code,obj,key)!="ABSENT":
            state="INCONCLUSIVE"
        claims.append({**_identity(key),"status":state})
    healthy=all(x["status"] in {"READY","CONFIGURED"} for x in resources) and all(x["status"]=="READY" for x in claims)
    return {"status":"HEALTHY" if healthy else "VERIFICATION_PENDING",
            "observedAt":clock().isoformat(),"resources":resources,"controllerManagedClaims":claims,
            "healthScope":"CONTROLLER_READINESS_AND_PVC_BINDING",
            "applicationFunctionalHealth":"NOT_TESTED","dataMigration":"NOT_PERFORMED","trafficCutover":"NOT_PERFORMED"}
