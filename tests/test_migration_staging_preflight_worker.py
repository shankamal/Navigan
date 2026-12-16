"""Run the integrated preflight poller without cloud credentials or DB changes."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from threading import Event
from unittest import TestCase, main
from unittest.mock import Mock

from navigan.modules.migration_management.staging_preflight import verify_admission, validate_report
from navigan.modules.migration_management.staging_preflight_worker import run_once
from navigan.modules.migration_management.staging_readiness import build_scope
from navigan.modules.migration_management.validation_preparation import PreparationError
from navigan.modules.migration_management.validation_results import admission_evidence_record
from navigan.modules.migration_management.validation_preparation import digest
from test_migration_staging_readiness import fixture, read_mock, NOW, REPOSITORY, IMAGE_DIGEST, MANIFEST

ROLE = "arn:aws:iam::123456789012:role/staging-reader"
ADMISSION_ROLE = "arn:aws:iam::123456789012:role/admission-only"
CLUSTER = "arn:aws:eks:ap-south-1:123456789012:cluster/target"
RUN = "RUN-test"


def worker_fixture():
    row, migration, inputs, _ = fixture()
    scope = build_scope(row, migration, inputs)
    plan = scope["plan"]
    records = []
    for task in plan.tasks:
        evidence, report = admission_evidence_record(
            plan, task, inputs[task.taskId],
            {"mode": "TARGET_CONTEXT", "inputDigest": task.inputDigest,
             "check": "DRY_RUN_CREATE", "outcome": "PASSED"},
            run_id=RUN, executor_id="EXEC-" + digest(ADMISSION_ROLE)[:32],
            observed_at=NOW-timedelta(seconds=20), expires_at=plan.validUntil,
        )
        records.append({"evidence": evidence.model_dump(mode="json"), "report": report})
    initial = {"plan": row, "migration": migration, "task_inputs": inputs,
        "registration": {"target_cluster_id": "CLU-test", "cluster_arn": CLUSTER, "worker_role_arn": ROLE,
                         "allowed_namespaces": ["retailflow"], "allowed_repositories": [REPOSITORY]},
        "admission_job_id": RUN, "admission_role_arn": ADMISSION_ROLE,
        "admission_started_at": (NOW-timedelta(minutes=1)).isoformat(), "evidence": records,
        "deadline": (NOW+timedelta(minutes=4)).isoformat(), "worker_context": {}, "artifact_records": []}
    return scope, initial


class FakeDB:
    def __init__(self, initial, *, revoke_after=None, complete=True):
        self.initial = initial
        self.revoke_after = revoke_after
        self.reads = 0
        self.completed = None
        self.failed = False
        self.complete = complete

    @contextmanager
    def transaction(self, secret):
        assert secret == "STAGING_DB_SECRET_ARN"
        yield self

    def execute(self, sql, args=None):
        if "staging_preflight_claim()" in sql:
            result = {"job_id": "PRE-test", "lease_token": "lease"}
        elif "staging_preflight_inputs" in sql:
            self.reads += 1
            result = {"inputs": self.initial if not self.revoke_after or self.reads < self.revoke_after else None}
        elif "staging_preflight_complete" in sql:
            import json
            self.completed = json.loads(args[2])
            result = {"done": self.complete}
        elif "staging_preflight_fail" in sql:
            self.failed = True
            result = {"done": True}
        else:
            raise AssertionError(sql)
        return Mock(fetchone=lambda: result)


class StagingPreflightWorkerTests(TestCase):
    def execute_worker(self, initial, scope, **options):
        db = FakeDB(initial, **options)
        transport = Mock()
        transport.get = read_mock(scope)
        session = Mock()
        session.client.return_value.batch_get_image.return_value = {
            "images": [{"registryId": "123456789012", "repositoryName": "retailflow/example",
                        "imageId": {"imageDigest": IMAGE_DIGEST}, "imageManifest": MANIFEST}]}
        result = run_once(session, Event(), target_id="CLU-test", cluster_arn=CLUSTER,
                          role_arn=ROLE, region="ap-south-1", transaction=db.transaction,
                          verify_registration=lambda *args, **kwargs: {"binding": scope["plan"].binding},
                          transport_factory=lambda **kwargs: transport, clock=lambda: NOW)
        return db, transport, result

    def test_worker_persists_complete_redacted_report(self):
        scope, initial = worker_fixture()
        db, transport, result = self.execute_worker(initial, scope)
        self.assertEqual(result, {"processed": True, "status": "COMPLETED"})
        self.assertEqual(transport.get.call_count, 20)
        self.assertGreaterEqual(db.reads, 23)
        self.assertTrue(all(item["action"] == "CREATE_CANDIDATE" for item in db.completed["targetResources"]))
        self.assertFalse(db.completed["executionReady"])
        self.assertNotIn("PRIVATE_CONFIG_NOT_FOR_REPORT", repr(db.completed))

    def test_lease_loss_before_first_get(self):
        scope, initial = worker_fixture()
        db, transport, result = self.execute_worker(initial, scope, revoke_after=2)
        self.assertEqual(result["status"], "FAILED")
        transport.get.assert_not_called()
        self.assertIsNone(db.completed)
        self.assertTrue(db.failed)

    def test_role_mismatch_denied_before_reads(self):
        scope, initial = worker_fixture()
        initial["registration"]["worker_role_arn"] = ADMISSION_ROLE
        db, transport, result = self.execute_worker(initial, scope)
        self.assertEqual(result["status"], "FAILED")
        transport.get.assert_not_called()

    def test_evidence_tampering_is_not_completed(self):
        scope, initial = worker_fixture()
        initial["evidence"][0]["report"]["resource"]["name"] = "changed"
        db, transport, result = self.execute_worker(initial, scope)
        self.assertEqual(result["status"], "FAILED")
        transport.get.assert_not_called()
        self.assertIsNone(db.completed)

    def test_fenced_completion_rejected(self):
        scope, initial = worker_fixture()
        db, _, result = self.execute_worker(initial, scope, complete=False)
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(db.failed)

    def test_report_rejects_extra_data_and_execution_ready(self):
        scope, initial = worker_fixture()
        db, _, result = self.execute_worker(initial, scope)
        self.assertEqual(result["status"], "COMPLETED")
        run = verify_admission(scope, initial["task_inputs"], initial["evidence"],
            run_id=RUN, role_arn=ADMISSION_ROLE, started_at=NOW-timedelta(minutes=1), now=NOW)
        for field, value in (("executionReady", True), ("extra", "secret-data")):
            report = deepcopy(db.completed)
            report[field] = value
            with self.assertRaises(PreparationError):
                validate_report(scope, run, report, now=NOW)
        report = deepcopy(db.completed)
        report["targetResources"][0]["reason"] = "raw API response"
        with self.assertRaises(PreparationError):
            validate_report(scope, run, report, now=NOW)


if __name__ == "__main__":
    main()
