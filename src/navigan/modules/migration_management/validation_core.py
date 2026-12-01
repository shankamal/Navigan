"""Kubernetes runtime check primitives, not an enabled executor.

All requests use a separately authenticated, target-bound transport. The caller
must enforce a current run lease and verified namespace/target identity for each
operation. This module is deliberately not registered in validation_jobs.ADAPTERS.
"""
import re
from typing import Protocol

from .validation_preparation import NAMESPACED, validate_admission_document, digest, DNS


class TargetTransport(Protocol):
    def request(self, method, path, *, body, query): ...


class CheckError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise CheckError(code)


def scope_path(api, namespace, plural):
    prefix = "/api/v1" if api == "v1" else "/apis/" + api
    return f"{prefix}/namespaces/{namespace}/{plural}"


def namespace_policy_observation(transport, namespace, authorize):
    """Observe current policy presence without estimating remaining quota."""
    counts = {}
    for suffix, kind in (("resourcequotas", "ResourceQuota"), ("limitranges", "LimitRange")):
        authorize()
        try:
            data = transport.request(
                "GET", scope_path("v1", namespace, suffix), body=None, query={},
            )
        except CheckError:
            return {"status": "UNAVAILABLE"}
        if not isinstance(data, dict):
            return {"status": "UNAVAILABLE"}
        metadata, items = data.get("metadata"), data.get("items")
        if (
            data.get("apiVersion") != "v1" or data.get("kind") != kind + "List"
            or not isinstance(metadata, dict) or metadata.get("continue")
            or not isinstance(items, list) or not all(
                isinstance(item, dict) and isinstance(item.get("metadata"), dict)
                and item["metadata"].get("namespace") == namespace for item in items
            )
        ):
            return {"status": "UNAVAILABLE"}
        counts[suffix] = len(items)
    return {
        "status": "POLICIES_OBSERVED" if any(counts.values()) else "NO_POLICIES_OBSERVED",
        "resourceQuotas": counts["resourcequotas"], "limitRanges": counts["limitranges"],
    }


class KubernetesCoreChecks:
    """Only dry-run create and SubjectAccessReview; no persisted workload writes."""
    def __init__(self, transport, assert_authorized):
        self.transport = transport
        self.assert_authorized = assert_authorized

    def admission(self, document, expected_input_digest):
        api, kind, namespace, name = validate_admission_document(document)
        require(digest(document) == expected_input_digest, "TASK_INPUT_CHANGED")
        self.assert_authorized("KUBERNETES_ADMISSION", expected_input_digest)
        result = self.transport.request("POST", scope_path(api, namespace, NAMESPACED[(api, kind)]),
                                        body=document, query={"dryRun": "All", "fieldValidation": "Strict"})
        # Transport must raise on non-2xx. Never return the submitted or mutated manifest.
        require(isinstance(result, dict) and result.get("apiVersion") == api and result.get("kind") == kind
                and (result.get("metadata") or {}).get("name") == name
                and (result.get("metadata") or {}).get("namespace") == namespace, "ADMISSION_RESPONSE_MISMATCH")
        return {"outcome": "PASSED", "mode": "TARGET_CONTEXT", "check": "DRY_RUN_CREATE", "inputDigest": expected_input_digest,
                "limitations": ["Dry-run create only; update, actual scheduling, runtime identity and workload behavior are not established."]}

    def authorization(self, request, expected_input_digest):
        """Evaluate a named ServiceAccount's exact namespaced API operation."""
        require(digest(request) == expected_input_digest, "TASK_INPUT_CHANGED")
        require(set(request) == {"namespace", "serviceAccount", "verb", "group", "resource", "name"}, "AUTHORIZATION_INPUT_INVALID")
        ns, sa = request["namespace"], request["serviceAccount"]
        require(isinstance(ns, str) and len(ns) <= 63 and DNS.fullmatch(ns) and "." not in ns
                and ns not in {"kube-system", "kube-public", "kube-node-lease"}
                and isinstance(sa, str) and len(sa) <= 253 and DNS.fullmatch(sa), "AUTHORIZATION_IDENTITY_INVALID")
        require(request["verb"] in {"get", "list", "watch", "create", "update", "patch", "delete"}
                and isinstance(request["group"], str) and (not request["group"] or DNS.fullmatch(request["group"]))
                and isinstance(request["resource"], str) and DNS.fullmatch(request["resource"])
                and isinstance(request["name"], str) and (not request["name"] or DNS.fullmatch(request["name"])), "AUTHORIZATION_OPERATION_INVALID")
        self.assert_authorized("IDENTITY", expected_input_digest)
        attributes = {k: request[k] for k in ("namespace", "verb", "group", "resource", "name") if request[k] != "" or k == "group"}
        body = {"apiVersion": "authorization.k8s.io/v1", "kind": "SubjectAccessReview", "spec": {
            "user": f"system:serviceaccount:{ns}:{sa}",
            "groups": ["system:serviceaccounts", f"system:serviceaccounts:{ns}", "system:authenticated"],
            "resourceAttributes": attributes}}
        result = self.transport.request("POST", "/apis/authorization.k8s.io/v1/subjectaccessreviews", body=body, query={})
        require(isinstance(result, dict) and result.get("kind") == "SubjectAccessReview" and result.get("spec") == body["spec"], "AUTHORIZATION_RESPONSE_MISMATCH")
        status = result.get("status") or {}
        outcome = ("INCONCLUSIVE" if status.get("evaluationError") or type(status.get("allowed")) is not bool
                   or (status.get("allowed") is True and status.get("denied") is True)
                   else "PASSED" if status["allowed"] else "REMEDIATION_REQUIRED")
        return {"outcome": outcome, "mode": "TARGET_CONTEXT", "check": "SUBJECT_ACCESS_REVIEW", "inputDigest": expected_input_digest,
                "limitations": ["Kubernetes authorization only; ServiceAccount existence, admission, workload identity and cloud permissions are separate."]}


PINNED_IMAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[a-f0-9]{64}")
PROBE_NAMESPACE = re.compile(r"navigan-validation-[a-f0-9]{12,32}")
PROBE_NAME = re.compile(r"probe-[a-f0-9]{12,32}")


def build_probe(namespace, name, run_id, trusted_image, *, storage=None, node_selector=None):
    """Build fixed, isolated, non-privileged probe manifests; do not apply them.

    The image must be resolved from a trusted server-side allowlist, not a workload
    image. This first probe tests a bounded filesystem volume or a small Pod only.
    """
    require(isinstance(namespace, str) and PROBE_NAMESPACE.fullmatch(namespace)
            and isinstance(name, str) and PROBE_NAME.fullmatch(name)
            and isinstance(run_id, str) and re.fullmatch(r"RUN-[a-f0-9]{32}", run_id), "PROBE_SCOPE_INVALID")
    require(isinstance(trusted_image, str) and PINNED_IMAGE.fullmatch(trusted_image), "PROBE_IMAGE_NOT_PINNED")
    selector = node_selector if node_selector is not None else {}
    require(isinstance(selector, dict) and len(selector) <= 20 and all(isinstance(k, str) and isinstance(v, str) and len(k) <= 253 and len(v) <= 63 for k,v in selector.items()), "PROBE_SELECTOR_INVALID")
    labels = {"navigan.io/validation-run": run_id, "navigan.io/validation-probe": name}
    def metadata(n):
        return {"namespace": namespace, "name": n, "labels": labels.copy()}
    container = {"name": "probe", "image": trusted_image, "imagePullPolicy": "Always", "command": ["/bin/sh", "-ec", "true"],
                 "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"cpu": "100m", "memory": "64Mi"}},
                 "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}}
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": metadata(name), "spec": {
        "restartPolicy": "Never", "activeDeadlineSeconds": 180, "terminationGracePeriodSeconds": 5,
        "automountServiceAccountToken": False, "enableServiceLinks": False, "nodeSelector": selector,
        "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [container]}}
    objects = []
    if storage is not None:
        require(set(storage) == {"storageClassName", "capacityGi", "accessMode"}, "STORAGE_PROBE_INPUT_INVALID")
        require(isinstance(storage["storageClassName"], str) and len(storage["storageClassName"]) <= 253 and DNS.fullmatch(storage["storageClassName"])
                and type(storage["capacityGi"]) is int and 1 <= storage["capacityGi"] <= 10
                and storage["accessMode"] in {"ReadWriteOnce", "ReadWriteOncePod"}, "STORAGE_PROBE_UNSUPPORTED")
        claim = name + "-pvc"
        objects.append({"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": metadata(claim), "spec": {
            "storageClassName": storage["storageClassName"], "accessModes": [storage["accessMode"]],
            "volumeMode": "Filesystem", "resources": {"requests": {"storage": f'{storage["capacityGi"]}Gi'}}}})
        pod["spec"]["securityContext"]["fsGroup"] = 10001
        pod["spec"]["volumes"] = [{"name": "scratch", "persistentVolumeClaim": {"claimName": claim}}]
        container["volumeMounts"] = [{"name": "scratch", "mountPath": "/scratch"}]
        container["command"] = ["/bin/sh", "-ec", "printf navigan-validation > /scratch/check; test \"$(cat /scratch/check)\" = navigan-validation; rm /scratch/check"]
    objects.append(pod)
    return {"objects": objects, "inputDigest": digest(objects), "mode": "ISOLATED", "targetReady": False,
            "limitations": ["Probe resource requests and PVC capacity are not the complete application requirements.", "Provider storage deletion and actual target-context policy require separate evidence."]}


def evaluate_probe_observation(probe, pod, *, pod_uid, pvc=None, pvc_uid=None):
    """Interpret trusted API observations of the exact created probe objects.

    Caller must verify run lease, target identity, expected UIDs and cleanup
    independently. A successful isolated probe is not application readiness.
    """
    require(digest(probe["objects"]) == probe["inputDigest"], "PROBE_INPUT_CHANGED")
    expected = probe["objects"][-1]
    def matches(actual, desired, uid):
        meta = (actual or {}).get("metadata") or {}
        return (isinstance(uid, str) and bool(uid) and meta.get("uid") == uid
                and all(meta.get(k) == desired["metadata"][k] for k in ("namespace", "name"))
                and all((meta.get("labels") or {}).get(k) == v for k,v in desired["metadata"]["labels"].items()))
    require(matches(pod, expected, pod_uid), "PROBE_IDENTITY_MISMATCH")
    spec = pod.get("spec") or {}
    desired_spec = expected["spec"]
    def contains(actual, desired):
        if isinstance(desired, dict):
            return isinstance(actual, dict) and all(k in actual and contains(actual[k], v) for k, v in desired.items())
        if isinstance(desired, list):
            return isinstance(actual, list) and len(actual) == len(desired) and all(contains(a, d) for a, d in zip(actual, desired))
        return type(actual) is type(desired) and actual == desired
    # Admission mutation can change the meaning of the probe. Do not credit
    # sidecars, injected init containers, host access or altered probe inputs.
    require(contains(spec, desired_spec)
            and not any(spec.get(k) for k in ("initContainers", "ephemeralContainers", "hostNetwork", "hostPID", "hostIPC")),
            "PROBE_SPEC_MISMATCH")
    status = pod.get("status") or {}
    containers = status.get("containerStatuses") or []
    terminated = (containers[0].get("state") or {}).get("terminated") or {} if len(containers)==1 and containers[0].get("name")=="probe" else {}
    succeeded = (status.get("phase") == "Succeeded" and terminated.get("exitCode") == 0
                 and isinstance((pod.get("spec") or {}).get("nodeName"), str) and bool(pod["spec"]["nodeName"]))
    if len(probe["objects"]) == 2:
        require(matches(pvc, probe["objects"][0], pvc_uid), "PROBE_PVC_IDENTITY_MISMATCH")
        require(contains(pvc.get("spec") or {}, probe["objects"][0]["spec"]), "PROBE_PVC_SPEC_MISMATCH")
        succeeded = (succeeded and (pvc.get("status") or {}).get("phase") == "Bound"
                     and bool((pvc.get("spec") or {}).get("volumeName")))
    return {"outcome": "PASSED" if succeeded else "INCONCLUSIVE", "mode": "ISOLATED", "cleanupVerified": False,
            "inputDigest": probe["inputDigest"], "check": "STORAGE_MOUNT" if len(probe["objects"])==2 else "SCHEDULING_SMOKE"}


def registry_observation(expected_digest, actual_image_id, *, pull_verified):
    """Interpret an authenticated runtime image-pull observation, never run images."""
    require(isinstance(expected_digest, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", expected_digest), "IMAGE_DIGEST_INVALID")
    matched = isinstance(actual_image_id, str) and (actual_image_id == expected_digest or actual_image_id.endswith("@"+expected_digest))
    return {"outcome": "PASSED" if pull_verified is True and matched else "INCONCLUSIVE",
            "check": "EXACT_IMAGE_DIGEST_PULL", "limitations": ["Requires independently authenticated, current pull evidence; cached image status or archive collection alone is insufficient."]}
