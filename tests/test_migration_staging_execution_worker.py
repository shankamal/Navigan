"""Staging worker unit contract. Never contacts AWS or a cluster."""
from contextlib import contextmanager
from copy import deepcopy
import json
from threading import Event
from unittest import TestCase, main
from unittest.mock import Mock

from navigan.modules.migration_management.staging_execution import guard_documents, ordered_tasks
from navigan.modules.migration_management.staging_execution_worker import run_once
from navigan.modules.migration_management.staging_readiness import _identity, _path
from navigan.modules.migration_management.validation_preparation import PreparationError
import test_migration_staging_preflight_worker as preflight_tests
from test_migration_staging_preflight_worker import CLUSTER, ROLE, worker_fixture
from test_migration_staging_readiness import NOW, read_mock


class WriterDB:
    def __init__(self, initial, *, deny_intent=False, revoke_at=None):
        self.initial = initial
        self.deny_intent = deny_intent
        self.revoke_at = revoke_at
        self.calls = 0
        self.intents = []
        self.receipts = []
        self.report = None
        self.failed = False

    @contextmanager
    def transaction(self, secret):
        assert secret == "STAGING_WRITER_DB_SECRET_ARN"
        yield self

    def execute(self, sql, args=None):
        if "staging_writer_claim" in sql:
            result = {"stage_id": self.initial["stage_id"], "lease_token": "mock"}
        elif "staging_writer_inputs" in sql:
            self.calls += 1
            result = {"inputs": self.initial if self.revoke_at != self.calls else None}
        elif "staging_writer_intent" in sql:
            self.intents.append(args[2])
            result = {"done": not self.deny_intent}
        elif "staging_writer_receipt" in sql:
            self.receipts.append(args[2])
            result = {"done": True}
        elif "staging_writer_complete" in sql:
            self.report = json.loads(args[2])
            result = {"done": True}
        elif "staging_writer_fail" in sql:
            self.failed = True
            result = {"done": True}
        else:
            raise AssertionError(sql)
        return Mock(fetchone=lambda: result)


class StagingExecutionWorkerTests(TestCase):
    def setUp(self):
        self.scope, self.initial = worker_fixture()
        preflight, _, result = preflight_tests.StagingPreflightWorkerTests().execute_worker(self.initial, self.scope)
        self.assertEqual(result["status"], "COMPLETED")
        self.initial.update(stage_id="STG-test", stage_digest="a"*64, approved_digest="a"*64,
                            submitted_by="maker", approved_by="reviewer", preflight_report=preflight.completed)
        self.tasks = {t.taskId: (key, doc) for t, key, doc in ordered_tasks(self.scope, self.initial["task_inputs"])}

    def execute(self, *, fail_create=False, collision=False, **options):
        db = WriterDB(self.initial, **options)
        objects = {}
        absent = read_mock(self.scope)
        def get(path):
            if path in objects:
                return 200, objects[path]
            if collision and path == _path(next(iter(self.tasks.values()))[0]):
                return 200, {}
            return absent(path)
        def create(task_id):
            self.assertEqual(db.intents[-1], task_id)
            if fail_create:
                raise PreparationError("STAGING_CREATE_OUTCOME_UNCERTAIN")
            key, document = self.tasks[task_id]
            obj = deepcopy(document)
            obj["metadata"].update(uid="uid-"+task_id, resourceVersion="1", generation=1)
            obj["status"] = {"observedGeneration":1, "readyReplicas":1, "updatedReplicas":1,
                             "availableReplicas":1, "currentRevision":"rev", "updateRevision":"rev",
                             "desiredNumberScheduled":1, "numberReady":1, "numberAvailable":1,
                             "updatedNumberScheduled":1}
            objects[_path(key)] = obj
            if key[1] == "StatefulSet":
                for claim in self.scope["claims"]:
                    if claim[3] == "data-"+key[3]+"-0":
                        objects[_path(claim)] = {"apiVersion":"v1","kind":"PersistentVolumeClaim",
                            "metadata":{"name":claim[3],"namespace":claim[2],"uid":"claim-"+key[3],
                                        "resourceVersion":"2"}, "status":{"phase":"Bound"}}
            return obj["metadata"]["uid"], "1"
        transport = Mock(get=Mock(side_effect=get), create=Mock(side_effect=create))
        result = run_once(Mock(), Event(), target_id="CLU-test", cluster_arn=CLUSTER,
                          role_arn=ROLE, region="ap-south-1", transaction=db.transaction,
                          verify_registration=lambda *args, **kwargs: {"binding": self.scope["plan"].binding},
                          transport_factory=lambda **kwargs: transport, clock=lambda: NOW)
        return db, transport, result

    def test_all_creates_journaled_and_verified(self):
        db, transport, result = self.execute()
        self.assertEqual(result["status"], "STAGED")
        self.assertEqual(transport.create.call_count, 17)
        self.assertEqual(db.intents, db.receipts)
        self.assertEqual(len(db.report["controllerManagedClaims"]), 2)
        self.assertEqual(db.report["applicationFunctionalHealth"], "NOT_TESTED")
        self.assertNotIn("PRIVATE_CONFIG_NOT_FOR_REPORT", repr(db.report))

    def test_ambiguous_create_never_retried(self):
        db, transport, result = self.execute(fail_create=True)
        self.assertEqual(result["status"], "RECONCILE_STATUS")
        self.assertTrue(db.failed)
        self.assertEqual(transport.create.call_count, 1)
        self.assertEqual(len(db.intents), 1)
        self.assertEqual(db.receipts, [])

    def test_denied_intent_blocks_create(self):
        db, transport, _ = self.execute(deny_intent=True)
        self.assertTrue(db.failed)
        transport.create.assert_not_called()

    def test_target_collision_blocks_all_creates(self):
        db, transport, _ = self.execute(collision=True)
        self.assertTrue(db.failed)
        transport.create.assert_not_called()

    def test_revoked_before_target_reads(self):
        db, transport, _ = self.execute(revoke_at=2)
        self.assertTrue(db.failed)
        transport.get.assert_not_called()
        transport.create.assert_not_called()

    def test_self_approval_is_rejected(self):
        self.initial["approved_by"] = self.initial["submitted_by"]
        db, transport, _ = self.execute()
        self.assertTrue(db.failed)
        transport.get.assert_not_called()

    def test_exact_scope_guard(self):
        identities = [_identity(key) for key, _ in self.tasks.values()]
        policy, binding = guard_documents(identities)
        self.assertEqual(policy["spec"]["failurePolicy"], "Fail")
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        expression = policy["spec"]["validations"][0]["expression"]
        self.assertIn("request.operation == 'CREATE'", expression)
        self.assertIn("retailflow/apps/v1/statefulsets/postgres", expression)
        self.assertNotIn("/secrets/", expression)
        with self.assertRaises(PreparationError):
            guard_documents([{"apiVersion":"v1","kind":"Secret","namespace":"retailflow","name":"private"}])


if __name__ == "__main__":
    main()
