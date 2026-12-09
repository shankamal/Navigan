"""Trusted, version-pinned manifest preparation. No cluster or storage writes.

Only plain, reviewed Kubernetes manifest bundles are supported here. This
module does not infer target namespace/image/storage mappings, seal plans,
or execute Helm, Kustomize, repository scripts or application images.
"""
import base64
import hashlib
import json
import re

import yaml

from .artifact_workspace import canonical

MAX_JSON = 8_000_000
MAX_YAML = 1_000_000
MAX_NODES = 30_000
MAX_DEPTH = 48
HEX = re.compile(r"[0-9a-f]{64}")
DNS = re.compile(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*")
# Explicitly namespaced GVKs supported by the first Kubernetes adapter.
NAMESPACED = {
    ("v1", "ConfigMap"): "configmaps",
    ("v1", "ServiceAccount"): "serviceaccounts",
    ("v1", "Service"): "services",
    ("v1", "PersistentVolumeClaim"): "persistentvolumeclaims",
    ("apps/v1", "Deployment"): "deployments",
    ("apps/v1", "StatefulSet"): "statefulsets",
    ("apps/v1", "DaemonSet"): "daemonsets",
    ("batch/v1", "Job"): "jobs",
    ("batch/v1", "CronJob"): "cronjobs",
    ("networking.k8s.io/v1", "Ingress"): "ingresses",
    ("networking.k8s.io/v1", "NetworkPolicy"): "networkpolicies",
    ("rbac.authorization.k8s.io/v1", "Role"): "roles",
    ("rbac.authorization.k8s.io/v1", "RoleBinding"): "rolebindings",
    ("autoscaling/v2", "HorizontalPodAutoscaler"): "horizontalpodautoscalers",
    ("policy/v1", "PodDisruptionBudget"): "poddisruptionbudgets",
}


class PreparationError(ValueError):
    """Error code only: never echo manifest contents or secret values."""


def require(value, code):
    if not value:
        raise PreparationError(code)


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def read_pinned_json(client, pin, *, bucket, prefix, owner, kms_key):
    """Read a server-resolved pin, never a browser URL or arbitrary S3 key."""
    key = pin.get("key")
    version = pin.get("versionId")
    sha = pin.get("sha256")
    size = pin.get("sizeBytes")
    require(pin.get("bucket") == bucket and isinstance(key, str)
            and key.startswith(prefix) and bool(prefix) and prefix.endswith("/")
            and isinstance(version, str) and version not in {"", "null"}
            and isinstance(sha, str) and HEX.fullmatch(sha)
            and type(size) is int and 0 < size <= MAX_JSON,
            "ARTIFACT_PIN_INVALID")
    try:
        response = client.get_object(Bucket=bucket, Key=key, VersionId=version,
                                     ExpectedBucketOwner=owner)
        body = response["Body"]
        try:
            require(response.get("VersionId") == version
                    and response.get("ContentLength") == size
                    and response.get("ServerSideEncryption") == "aws:kms"
                    and response.get("SSEKMSKeyId") == kms_key,
                    "ARTIFACT_METADATA_MISMATCH")
            raw = body.read(size + 1)
        finally:
            body.close()
        require(len(raw) == size and hashlib.sha256(raw).hexdigest() == sha,
                "ARTIFACT_CHECKSUM_MISMATCH")
        value = json.loads(raw, object_pairs_hook=unique_json,
                           parse_constant=lambda _: (_ for _ in ()).throw(PreparationError("INVALID_JSON_CONSTANT")))
        require(isinstance(value, dict), "ARTIFACT_JSON_INVALID")
        return value
    except PreparationError:
        raise
    except Exception:
        raise PreparationError("ARTIFACT_READ_FAILED") from None


def export_version_compatible(exported_version, current_version):
    """Target changes can advance the migration without changing source evidence."""
    return (type(exported_version) is int and type(current_version) is int
            and 0 < exported_version <= current_version)


def verify_export(export, context, workspace_artifacts):
    """Compare export against current backend context and immutable pins."""
    require(export.get("schemaVersion") == 1 and export.get("kind") == "MIGRATION_WORKSPACE_EXPORT",
            "EXPORT_FORMAT_INVALID")
    for key in ("migrationId", "customerId", "sourceClusterId", "workspaceId"):
        require(key in context and export.get(key) == context[key], "EXPORT_CONTEXT_MISMATCH")
    # A target reassessment can advance the migration revision without
    # changing the source evidence. The current selection is resolved later.
    require(export_version_compatible(export.get("migrationVersion"), context.get("migrationVersion")),
            "EXPORT_CONTEXT_MISMATCH")
    require(export.get("inventoryDigest") == context.get("sourceInventoryDigest"), "EXPORT_INVENTORY_MISMATCH")
    pins = [{k: a.get(k) for k in ("artifactId", "kind", "status", "storage")} for a in workspace_artifacts]
    require(digest(sorted(pins, key=lambda a: str(a["artifactId"]))) == context.get("workspaceArtifactDigest"), "WORKSPACE_ARTIFACTS_CHANGED")
    artifacts = export.get("artifacts")
    require(isinstance(artifacts, list) and 0 < len(artifacts) <= 100, "EXPORT_ARTIFACTS_INVALID")
    by_id = {a["artifactId"]: a for a in pins}
    require(len(by_id) == len(pins) == len(artifacts), "EXPORT_ARTIFACTS_MISMATCH")
    seen = set()
    for a in artifacts:
        aid = a.get("artifactId")
        expected = by_id.get(aid)
        require(expected is not None and aid not in seen and a.get("kind") == expected["kind"]
                and a.get("status") == expected["status"] and a.get("status") in {"COLLECTED", "EXCLUDED_FROM_REPLAY"},
                "EXPORT_ARTIFACT_MISMATCH")
        seen.add(aid)
        storage = expected.get("storage")
        require(isinstance(storage, dict) and all(storage.get(k) is not None and a.get("storage", {}).get(k) == storage[k]
                for k in ("bucket", "key", "versionId", "sha256", "sizeBytes")), "EXPORT_STORAGE_MISMATCH")
        require(a.get("replayRequired") is (a["status"] == "COLLECTED"), "EXPORT_REPLAY_MISMATCH")
    return artifacts


class StrictYaml(yaml.SafeLoader):
    def __init__(self, stream):
        super().__init__(stream)
        self.depth = self.nodes = 0

    def compose_node(self, parent, index):
        require(not self.check_event(yaml.AliasEvent), "YAML_ALIAS_UNSUPPORTED")
        self.depth += 1
        self.nodes += 1
        require(self.depth <= MAX_DEPTH and self.nodes <= MAX_NODES, "YAML_COMPLEXITY_LIMIT")
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            require(isinstance(key, str) and key != "<<" and key not in result, "YAML_KEY_INVALID_OR_DUPLICATE")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def parse_manifest_bytes(raw):
    try:
        docs = [d for d in yaml.load_all(raw.decode("utf-8"), Loader=StrictYaml) if d is not None]
        require(0 < len(docs) <= 100 and all(isinstance(d, dict) for d in docs), "MANIFEST_DOCUMENT_INVALID")
        # Reject YAML-native date, bytes, sets and nonfinite numbers.
        json.dumps(docs, allow_nan=False)
        return docs
    except PreparationError:
        raise
    except Exception:
        raise PreparationError("MANIFEST_PARSE_FAILED") from None


def load_bundle(bundle, artifact):
    """Parse one exact plain-manifest entry point from a collected Git bundle."""
    source = artifact.get("source") or {}
    require(artifact.get("kind") == "REPOSITORY_DEFINITION" and artifact.get("status") == "COLLECTED"
            and artifact.get("contentFormat") == "REPOSITORY_FILE_BUNDLE"
            and source.get("format") == "MANIFESTS", "RENDERING_REQUIRED")
    require(bundle.get("format") == "REPOSITORY_FILE_BUNDLE"
            and bundle.get("repository") == source.get("repository") and bundle.get("commit") == source.get("commit")
            and bundle.get("entrypoint") == source.get("filePath"), "BUNDLE_PROVENANCE_MISMATCH")
    if "selectedDocument" in source:
        from .dependency_artifact_planning import document_identity, selected_document_key
        key = selected_document_key(source)
        document = bundle.get("document")
        # The collector verifies the original Git blob before projecting it.
        # The reader authenticates the persisted bundle via the workspace S3 pin.
        require(bundle.get("schemaVersion") == 2 and key is not None
                and bundle.get("gitBlob") == source.get("gitBlob")
                and bundle.get("selectedDocument") == source["selectedDocument"]
                and document_identity(document) == key and "files" not in bundle,
                "BUNDLE_DOCUMENT_SELECTION_MISMATCH")
        return [document]
    require(bundle.get("schemaVersion") == 1, "BUNDLE_PROVENANCE_MISMATCH")
    files = bundle.get("files")
    require(isinstance(files, list) and len(files) == 1 and files[0].get("path") == source.get("filePath"), "BUNDLE_ENTRYPOINT_MISMATCH")
    file = files[0]
    try:
        encoded = file["contentBase64"]
        require(isinstance(encoded, str) and len(encoded) <= 1_333_340, "MANIFEST_SIZE_LIMIT")
        raw = base64.b64decode(encoded, validate=True)
        require(0 < len(raw) <= MAX_YAML and hashlib.sha256(raw).hexdigest() == file.get("sha256")
                and hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == file.get("gitBlob"),
                "BUNDLE_FILE_INTEGRITY_FAILED")
        return parse_manifest_bytes(raw)
    except PreparationError:
        raise
    except Exception:
        raise PreparationError("MANIFEST_PARSE_FAILED") from None


def identity(doc):
    metadata = doc.get("metadata") or {}
    return (doc.get("apiVersion"), doc.get("kind"), metadata.get("namespace"), metadata.get("name"))


def validate_admission_document(doc):
    """Allow only explicitly scoped, non-Secret named objects for dry-run create."""
    api, kind, namespace, name = identity(doc)
    require((api, kind) in NAMESPACED, "ADMISSION_KIND_UNSUPPORTED")
    require(isinstance(namespace, str) and len(namespace) <= 63 and DNS.fullmatch(namespace) and "." not in namespace
            and namespace not in {"kube-system", "kube-public", "kube-node-lease"}
            and isinstance(name, str) and len(name) <= 253 and DNS.fullmatch(name), "ADMISSION_IDENTITY_INVALID")
    metadata = doc["metadata"]
    require(not ({"uid", "resourceVersion", "creationTimestamp", "managedFields", "ownerReferences", "finalizers", "generateName", "deletionTimestamp", "deletionGracePeriodSeconds"} & set(metadata))
            and "status" not in doc, "SERVER_MANAGED_FIELDS_REQUIRE_REVIEW")
    return api, kind, namespace, name


def prepare_admission_documents(documents, planned):
    """Require an exact reviewed resource set. Never silently omit dependencies.

    This verifies identity and shape, not the semantic accuracy of mappings.
    Final rendering, image publication and artifact approval remain separate.
    """
    keys = [(r.get("apiVersion"), r.get("kind"), r.get("namespace"), r.get("name"))
            for r in planned if r.get("treatment") in {"MIGRATE", "RECREATE"}]
    require(keys and len(keys) == len(set(keys)), "PLANNED_SCOPE_INVALID")
    require(all(r.get("treatment") in {"MIGRATE", "RECREATE", "RETIRE"} for r in planned), "UNRESOLVED_TREATMENT")
    seen = {}
    for doc in documents:
        key = validate_admission_document(doc)
        require(key in keys and key not in seen, "MANIFEST_SCOPE_MISMATCH")
        seen[key] = doc
    require(set(seen) == set(keys), "MANIFEST_SCOPE_INCOMPLETE")
    ordered = [seen[k] for k in sorted(seen)]
    return {"documents": ordered, "manifestDigest": digest(ordered), "targetReady": False}
