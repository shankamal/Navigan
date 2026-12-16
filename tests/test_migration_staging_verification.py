"""Historical stage verification without AWS credentials or Kubernetes writes."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from threading import Event
from unittest import TestCase, main
from unittest.mock import Mock
import json

from navigan.modules.migration_management.staging_readiness import _identity, _path
from navigan.modules.migration_management.staging_verification import historical_scope, run_verification_once
from navigan.modules.migration_management.validation_contracts import ValidationPlan
from navigan.modules.migration_management.validation_preparation import digest, validate_admission_document, PreparationError
from test_migration_staging_readiness import fixture, NOW

CLUSTER = "arn:aws:eks:ap-south-1:123456789012:cluster/target"
ROLE = "arn:aws:iam::123456789012:role/staging-reader"
LATER = NOW + timedelta(hours=2)


def historical_fixture():
    plan_row, _, inputs, _ = fixture()
    for doc in inputs.values():
        if doc["kind"] == "StatefulSet":
            doc["spec"]["volumeClaimTemplates"][0]["spec"].update(
                resources={"requests": {"storage": "4Gi"}}, accessModes=["ReadWriteOnce"])
    plan = ValidationPlan.model_validate_json(json.dumps(plan_row["prepared_plan"]))
    plan = plan.model_copy(update={
        "binding": plan.binding.model_copy(update={"renderedManifestDigest":
            digest(sorted(inputs.values(), key=validate_admission_document))}),
        "tasks": [t.model_copy(update={"inputDigest": digest(inputs[t.taskId])}) for t in plan.tasks],
    })
    plan_row.update(prepared_plan=plan.model_dump(mode="json"), plan_digest=plan.plan_digest(),
                    approved_plan_digest=plan.plan_digest())
    receipts = [{"task_id": task.taskId, "input_digest": task.inputDigest,
                 "identity": _identity(validate_admission_document(inputs[task.taskId])),
                 "object_uid": "uid-"+task.taskId, "confirmed_at": NOW.isoformat(), "status": "CREATED"}
                for task in plan.tasks]
    return {"plan": plan_row, "task_inputs": inputs, "receipts": receipts,
            "stage_id": "STG-test", "stage_digest": "a"*64,
            "original_deadline": (NOW+timedelta(minutes=1)).isoformat(),
            "deadline": (LATER+timedelta(minutes=5)).isoformat(),
            "registration": {"target_cluster_id": "CLU-test", "cluster_arn": CLUSTER,
                             "worker_role_arn": ROLE, "allowed_namespaces": ["retailflow"]}}


class DB:
    def __init__(self, row, revoke_at=None, change_at=None):
        self.row, self.revoke_at, self.change_at = row, revoke_at, change_at
        self.reads = 0
        self.completed = None
        self.failed = False

    @contextmanager
    def transaction(self, secret):
        assert secret == "STAGING_DB_SECRET_ARN"
        yield self

    def execute(self, command, args=None):
        if "staging_verification_claim()" in command:
            result = {"job_id": "VRF-test", "lease_token": "lease"}
        elif "staging_verification_inputs" in command:
            self.reads += 1
            if self.change_at == self.reads:
                self.row["stage_digest"] = "b"*64
            result = {"inputs": None if self.revoke_at == self.reads else self.row}
        elif "staging_verification_complete" in command:
            self.completed = json.loads(args[2])
            result = {"done": True}
        elif "staging_verification_fail" in command:
            self.failed = True
            result = {"done": True}
        else:
            raise AssertionError(command)
        return Mock(fetchone=lambda: result)


def objects_for(row):
    scope, tasks, receipts, claims = historical_scope(row)
    objects = {}
    for task, key, source in tasks:
        obj = deepcopy(source)
        obj["metadata"].update(uid=receipts[task.taskId], resourceVersion="3", generation=1)
        obj["status"] = {"observedGeneration":1, "readyReplicas":1, "updatedReplicas":1,
            "availableReplicas":1, "currentRevision":"rev", "updateRevision":"rev",
            "desiredNumberScheduled":1, "numberReady":1, "numberAvailable":1,
            "updatedNumberScheduled":1, "phase":"Bound"}
        objects[_path(key)] = obj
    for key, spec in claims.items():
        objects[_path(key)] = {**_identity(key), "metadata": {"namespace":key[2], "name":key[3],
            "uid":"claim-"+key[3], "resourceVersion":"2"}, "spec": {**spec, "volumeName":"pv"},
            "status":{"phase":"Bound","capacity":{"storage":"4Gi"}}}
    return scope, objects


class VerificationTests(TestCase):
    def setUp(self):
        self.row = historical_fixture()
        self.scope, self.objects = objects_for(self.row)

    def run_probe(self, **options):
        db = DB(self.row, **options)
        transport = Mock(spec=["get"])
        transport.get.side_effect = lambda path: (200, self.objects[path]) if path in self.objects else (404,{})
        status = run_verification_once(Mock(), Event(), target_id="CLU-test", cluster_arn=CLUSTER,
            role_arn=ROLE, region="ap-south-1", transaction=db.transaction,
            transport_factory=lambda **kwargs: transport, clock=lambda: LATER)
        return db, transport, status

    def test_expired_admission_read_only_passes(self):
        self.assertLess(self.scope["plan"].validUntil, LATER)
        db, reader, result = self.run_probe()
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual(reader.get.call_count, 19)
        self.assertEqual(len(db.completed["resources"]), 17)
        self.assertEqual(len(db.completed["controllerManagedClaims"]), 2)
        self.assertNotIn("PRIVATE_CONFIG_NOT_FOR_REPORT", repr(db.completed))
        self.assertEqual(db.completed["dataMigration"], "NOT_PERFORMED")
        self.assertEqual(db.completed["applicationFunctionalHealth"], "NOT_TESTED")
        self.assertFalse(any("/secrets/" in c.args[0] for c in reader.get.call_args_list))

    def test_replaced_uid_cannot_pass(self):
        next(iter(self.objects.values()))["metadata"]["uid"] = "replacement"
        db, _, result = self.run_probe()
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("IDENTITY_MISMATCH", {r["status"] for r in db.completed["resources"]})

    def test_missing_object_cannot_pass(self):
        self.objects.pop(next(iter(self.objects)))
        db, _, result = self.run_probe()
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("MISSING", {r["status"] for r in db.completed["resources"]})

    def test_pending_controller_cannot_pass(self):
        key = next(k for k in self.objects if "/daemonsets/" in k)
        self.objects[key]["status"]["numberReady"] = 0
        db, _, result = self.run_probe()
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("PENDING", {r["status"] for r in db.completed["resources"]})

    def test_claim_capacity_is_not_inferred_from_bound(self):
        key = next(k for k in self.objects if "/persistentvolumeclaims/" in k)
        self.objects[key]["status"]["capacity"]["storage"] = "1Gi"
        db, _, result = self.run_probe()
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("INCONCLUSIVE", {r["status"] for r in db.completed["controllerManagedClaims"]})

    def test_partial_receipts_denied_before_reads(self):
        self.row["receipts"].pop()
        db, reader, result = self.run_probe()
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(db.failed)
        reader.get.assert_not_called()

    def test_late_receipt_denied_before_reads(self):
        self.row["receipts"][0]["confirmed_at"] = LATER.isoformat()
        db, reader, _ = self.run_probe()
        self.assertTrue(db.failed)
        reader.get.assert_not_called()

    def test_duplicate_uid_denied(self):
        self.row["receipts"][1]["object_uid"] = self.row["receipts"][0]["object_uid"]
        with self.assertRaises(PreparationError):
            historical_scope(self.row)

    def test_document_digest_drift_denied(self):
        next(iter(self.row["task_inputs"].values()))["metadata"]["name"] = "different"
        db, reader, _ = self.run_probe()
        self.assertTrue(db.failed)
        reader.get.assert_not_called()

    def test_revoked_lease_denied(self):
        db, reader, result = self.run_probe(revoke_at=2)
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(db.failed)
        reader.get.assert_not_called()

    def test_changed_binding_denied(self):
        db, reader, _ = self.run_probe(change_at=2)
        self.assertTrue(db.failed)
        reader.get.assert_not_called()

    def test_wrong_worker_denied(self):
        self.row["registration"]["worker_role_arn"] = ROLE + "-foreign"
        db, reader, _ = self.run_probe()
        self.assertTrue(db.failed)
        reader.get.assert_not_called()


if __name__ == "__main__":
    main()
