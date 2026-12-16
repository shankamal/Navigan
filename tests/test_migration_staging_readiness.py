"""Focused regression for the staging preflight; no AWS or Kubernetes writes."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest import TestCase, main
from unittest.mock import Mock

from navigan.modules.migration_management.staging_readiness import (
    admission_current, build_scope, collect_preflight, pending_report,
)
from navigan.modules.migration_management.staging_eks_reads import EksStagingReadTransport
from navigan.modules.migration_management.validation_contracts import ValidationBinding, ValidationPlan, ValidationTask
from navigan.modules.migration_management.validation_preparation import digest, PreparationError, validate_admission_document, NAMESPACED

NOW = datetime(2026, 12, 16, 8, tzinfo=timezone.utc)
HASH = "a" * 64
MANIFEST = '{"schemaVersion":2}'
IMAGE_DIGEST = "sha256:" + sha256(MANIFEST.encode()).hexdigest()
REGISTRY = "123456789012.dkr.ecr.ap-south-1.amazonaws.com"
REPOSITORY = REGISTRY + "/retailflow/example"
IMAGE = REPOSITORY + "@" + IMAGE_DIGEST
NS = "retailflow"


def identity(api, kind, name, ns=NS):
    return dict(apiVersion=api, kind=kind, name=name, namespace=ns)


def fixture():
    documents = []
    def doc(api, kind, name, **fields):
        documents.append({"apiVersion": api, "kind": kind, "metadata": {"name": name, "namespace": NS}, **fields})
    for i in range(12):
        doc("v1", "ConfigMap", f"config-{i}", data={"data": "PRIVATE_CONFIG_NOT_FOR_REPORT"})
    pod = {"containers": [{"name": "app", "image": IMAGE,
                           "env": [{"name": "PASSWORD", "valueFrom": {"secretKeyRef": {"name": "retailflow-secrets", "key": "do-not-report-key"}}}]}],
           "imagePullSecrets": [{"name": "source-ecr-pull"}]}
    for name in ("postgres", "redis"):
        doc("apps/v1", "StatefulSet", name, spec={"replicas": 1, "template": {"spec": pod},
            "volumeClaimTemplates": [{"metadata": {"name": "data"}, "spec": {"storageClassName": "gp3"}}]})
    doc("apps/v1", "Deployment", "app", spec={"template": {"spec": pod}})
    doc("batch/v1", "CronJob", "job", spec={"jobTemplate": {"spec": {"template": {"spec": pod}}}})
    doc("apps/v1", "DaemonSet", "agent", spec={"template": {"spec": pod}})
    documents.sort(key=validate_admission_document)
    ordinary = [dict(zip(("apiVersion", "kind", "namespace", "name"), validate_admission_document(d))) for d in documents]
    prerequisites = [identity("v1", "Namespace", NS, None), identity("v1", "Secret", "retailflow-secrets"),
                     identity("v1", "Secret", "source-ecr-pull")]
    claims = [identity("v1", "PersistentVolumeClaim", "data-postgres-0"),
              identity("v1", "PersistentVolumeClaim", "data-redis-0")]
    draft = {"resources": [{**r, "treatment": "MIGRATE"} for r in ordinary + prerequisites + claims],
             "workflow": "SOURCE_FIRST", "mode": "SELECTED_WORKLOADS", "dataStrategy": "DATA_MIGRATION_HANDLED_SEPARATELY",
             "assessmentVersion": 1, "inventoryDigest": HASH}
    migration = dict(migration_id="MIG-test", customer_id="CUS-test", version=7, target_platform="EKS",
                     target_configuration={"clusterId": "CLU-test"}, source_configuration={"sourceClusterId": "SRC-test"}, planning_draft=draft)
    binding = ValidationBinding(platformInstanceId="DEV", customerId="CUS-test", environmentId="ENV-test",
        migrationId="MIG-test", migrationVersion=7, sourceClusterId="SRC-test", assessmentVersion=1,
        sourceInventoryDigest=HASH, targetClusterId="CLU-test", targetPlatform="EKS", targetIdentityDigest=HASH,
        targetInventoryDigest=HASH, workspaceId="AWS-test", exportId="EXP-test", exportManifestDigest=HASH,
        scopeDigest=digest(draft), mappingDigest=HASH, renderedManifestDigest=digest(documents),
        dataStrategy="DATA_MIGRATION_HANDLED_SEPARATELY")
    inputs = {f"admission-{i}": d for i, d in enumerate(documents, 1)}
    plan = ValidationPlan(planId="VAL-test", version=1, binding=binding,
        tasks=[ValidationTask(taskId=k, capability="KUBERNETES_ADMISSION", inputDigest=digest(d), validationMode="TARGET_CONTEXT")
               for k, d in inputs.items()], createdAt=NOW-timedelta(minutes=2), validUntil=NOW+timedelta(minutes=5))
    context = {field: getattr(binding, field) for field in ("customerId", "sourceClusterId", "assessmentVersion",
        "sourceInventoryDigest", "targetClusterId", "targetPlatform", "targetInventoryDigest", "scopeDigest",
        "workspaceId", "dataStrategy", "migrationVersion")}
    context.update(targetConfigurationDigest=digest(migration["target_configuration"]), sourcePreparation={
        "exportId": binding.exportId, "exportManifestDigest": binding.exportManifestDigest,
        "targetPreview": {"report": {"controllerManagedClaims": claims}}})
    row = dict(plan_id=plan.planId, migration_id="MIG-test", status="COMPLETED", plan_digest=plan.plan_digest(),
        approved_plan_digest=plan.plan_digest(), prepared_plan=plan.model_dump(mode="json"),
        created_by="engineer", submitted_by="engineer", approved_by="architect", context=context, context_digest=digest(context))
    run = {"status": "COMPLETED", "admissionFindings": [
        {"taskId": k, "outcome": "PASSED", "reason": None,
         "resource": dict(zip(("apiVersion", "kind", "namespace", "name"), validate_admission_document(d)))}
        for k, d in inputs.items()]}
    return row, migration, inputs, run


def read_mock(scope):
    exact = {}
    for doc in scope["documents"]:
        api, kind, ns, name = validate_admission_document(doc)
        exact[(NAMESPACED[(api, kind)], name)] = (api, kind)
    for api, kind, ns, name in scope["claims"]:
        exact[(NAMESPACED[(api, kind)], name)] = (api, kind)
    def fetch(path):
        if path == f"/api/v1/namespaces/{NS}":
            return 200, {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NS, "uid": "namespace-uid"},
                         "status": {"phase": "Active"}}
        plural, name = path.split("/")[-2:]
        api, kind = exact[(plural, name)]
        return 404, {"apiVersion": "v1", "kind": "Status", "status": "Failure", "code": 404,
                     "reason": "NotFound", "details": {"kind": plural, "name": name, "group": "" if api == "v1" else api.split("/")[0]}}
    return Mock(side_effect=fetch)


class StagingReadinessTests(TestCase):
    def test_22_resources_and_no_private_content(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        self.assertEqual((scope["selectedCount"], len(scope["documents"]), len(scope["claims"]), len(scope["prerequisites"])), (22, 17, 2, 3))
        self.assertFalse(any("/secrets/" in p for p in scope["paths"]))
        report = pending_report(scope, run, now=NOW)
        self.assertTrue(report["admissionCurrent"])
        self.assertFalse(report["executionReady"])
        self.assertNotIn("PRIVATE_CONFIG_NOT_FOR_REPORT", repr(report))
        self.assertNotIn("do-not-report-key", repr(report))
        self.assertEqual({r["name"]: r["purposes"] for r in report["secretReferences"]},
                         {"retailflow-secrets": ["APPLICATION"], "source-ecr-pull": ["IMAGE_PULL"]})

    def test_drift_and_tampering_fail_closed(self):
        row, migration, inputs, run = fixture()
        migration["version"] += 1
        with self.assertRaisesRegex(PreparationError, "STAGING_CONTEXT_CHANGED"):
            build_scope(row, migration, inputs)
        row, migration, inputs, run = fixture()
        next(iter(inputs.values()))["metadata"]["name"] = "tampered"
        with self.assertRaisesRegex(PreparationError, "STAGING_ADMISSION_INPUTS_MISMATCH"):
            build_scope(row, migration, inputs)
        row, migration, inputs, run = fixture()
        row["context"]["sourcePreparation"]["targetPreview"]["report"]["controllerManagedClaims"].pop()
        row["context_digest"] = digest(row["context"])
        with self.assertRaisesRegex(PreparationError, "STAGING_SCOPE_COVERAGE_MISMATCH"):
            build_scope(row, migration, inputs)

    def test_independent_admission_approval_required(self):
        row, migration, inputs, run = fixture()
        row["approved_by"] = row["submitted_by"]
        with self.assertRaisesRegex(PreparationError, "STAGING_ADMISSION_APPROVAL_INVALID"):
            build_scope(row, migration, inputs)

    def test_current_exact_full_admission_required(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        self.assertTrue(admission_current(scope, run, NOW))
        self.assertFalse(admission_current(scope, run, NOW+timedelta(minutes=6)))
        bad = deepcopy(run)
        bad["admissionFindings"][0] = bad["admissionFindings"][1]
        self.assertFalse(admission_current(scope, bad, NOW))
        bad = deepcopy(run)
        bad["admissionFindings"][0]["outcome"] = "REMEDIATION_REQUIRED"
        self.assertFalse(admission_current(scope, bad, NOW))

    def test_live_exact_get_and_digest_checks_never_authorize_deploy(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        reads = read_mock(scope)
        ecr = Mock()
        ecr.batch_get_image.return_value = {"images": [{"registryId": "123456789012", "repositoryName": "retailflow/example",
            "imageId": {"imageDigest": IMAGE_DIGEST}, "imageManifest": MANIFEST}], "failures": []}
        authorize = Mock()
        result = collect_preflight(scope, run, exact_get=reads, ecr_client=lambda region: ecr,
                    allowed_repositories={REPOSITORY}, authorize=authorize, clock=lambda: NOW)
        self.assertEqual(reads.call_count, 20)
        self.assertTrue(all(f["action"] == "CREATE_CANDIDATE" for f in result["targetResources"]))
        self.assertTrue(all(f["status"] == "ABSENT" for f in result["controllerManagedClaims"]))
        self.assertEqual(result["images"][0]["status"], "DIGEST_OBSERVED")
        self.assertEqual(ecr.batch_get_image.call_count, 1)
        self.assertEqual(authorize.call_count, 22)
        self.assertIn("TARGET_PREREQUISITES_REQUIRED", result["blockers"])
        self.assertIn("STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED", result["blockers"])
        self.assertFalse(result["executionReady"])

    def test_wrong_manifest_digest_and_registry_allowlist(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        ecr = Mock()
        ecr.batch_get_image.return_value = {"images": [{"registryId": "123456789012", "repositoryName": "retailflow/example",
            "imageId": {"imageDigest": IMAGE_DIGEST}, "imageManifest": "different"}]}
        result = collect_preflight(scope, run, exact_get=read_mock(scope), ecr_client=lambda region: ecr,
                allowed_repositories={REPOSITORY}, authorize=lambda: None, clock=lambda: NOW)
        self.assertEqual(result["images"][0]["status"], "DIGEST_UNVERIFIED")
        ecr.reset_mock()
        result = collect_preflight(scope, run, exact_get=read_mock(scope), ecr_client=lambda region: ecr,
                allowed_repositories=set(), authorize=lambda: None, clock=lambda: NOW)
        self.assertEqual(result["images"][0]["status"], "REGISTRY_DESTINATION_NOT_AUTHORIZED")
        ecr.batch_get_image.assert_not_called()

    def test_expiry_and_authorization_fail_without_target_call(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        reads = Mock(); ecr = Mock()
        report = collect_preflight(scope, run, exact_get=reads, ecr_client=ecr, allowed_repositories={REPOSITORY},
            authorize=Mock(), clock=lambda: NOW+timedelta(minutes=10))
        reads.assert_not_called(); ecr.assert_not_called()
        self.assertIn("ADMISSION_EVIDENCE_NOT_CURRENT", report["blockers"])
        with self.assertRaisesRegex(PreparationError, "LEASE_REVOKED"):
            collect_preflight(scope, run, exact_get=reads, ecr_client=ecr, allowed_repositories={REPOSITORY},
                authorize=Mock(side_effect=PreparationError("LEASE_REVOKED")), clock=lambda: NOW)
        reads.assert_not_called()

    def test_inactive_namespace_never_reads_namespaced_objects(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        reads = Mock(return_value=(403, {}))
        report = collect_preflight(scope, run, exact_get=reads, ecr_client=Mock(), allowed_repositories=set(),
                                  authorize=lambda: None, clock=lambda: NOW)
        reads.assert_called_once_with("/api/v1/namespaces/retailflow")
        self.assertTrue(all(f["action"] == "PENDING_EVIDENCE" for f in report["targetResources"]))
        self.assertIn("TARGET_PREREQUISITES_REQUIRED", report["blockers"])
        self.assertFalse(report["executionReady"])

    def test_exact_get_conflict_and_pvc_presence_require_review(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        original = read_mock(scope)
        def reads(path):
            if path.endswith("/configmaps/config-0"):
                return 200, {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"namespace": NS, "name": "config-0",
                   "uid": "different", "resourceVersion": "1"}, "data": {"k": "DO_NOT_REPORT_ACTUAL"}}
            if path.endswith("/persistentvolumeclaims/data-postgres-0"):
                return 200, {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                    "metadata": {"namespace": NS, "name": "data-postgres-0", "uid": "existing", "resourceVersion": "1"}}
            return original(path)
        report = collect_preflight(scope, run, exact_get=reads, ecr_client=Mock(), allowed_repositories=set(),
                                  authorize=lambda: None, clock=lambda: NOW)
        self.assertEqual(next(f for f in report["targetResources"] if f["name"] == "config-0")["action"], "CONFLICT")
        self.assertEqual(report["controllerManagedClaims"][0]["status"], "EXISTS_REVIEW_REQUIRED")
        self.assertIn("TARGET_RESOURCE_REVIEW_REQUIRED", report["blockers"])
        self.assertIn("CONTROLLER_MANAGED_CLAIM_REVIEW_REQUIRED", report["blockers"])
        self.assertNotIn("DO_NOT_REPORT_ACTUAL", repr(report))

    def test_transport_denies_any_unapproved_path_without_credentials(self):
        row, migration, inputs, run = fixture()
        scope = build_scope(row, migration, inputs)
        transport = object.__new__(EksStagingReadTransport)
        transport.paths = scope["paths"]
        transport.token_provider = Mock()
        for path in ("/api/v1/namespaces", "/api/v1/namespaces/retailflow/secrets/retailflow-secrets",
                     "/api/v1/namespaces/default/configmaps/config-0", "/api/v1/namespaces/retailflow/configmaps/config-0?watch=true"):
            with self.assertRaisesRegex(PreparationError, "STAGING_TARGET_READ_DENIED"):
                transport.get(path)
        transport.token_provider.assert_not_called()


if __name__ == "__main__":
    main()
