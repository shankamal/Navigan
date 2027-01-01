import json
import os
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock, patch
from pathlib import Path

from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError
from navigan.modules.environment_management.bootstrap_control import (
    GovernedBootstrap, PlatformArtifacts, frozen_release, dispatch_from, verify_role_inventory,
)
import test_governed_bootstrap_contract as fixture
import test_governed_bootstrap_dispatch as attempts


class ControlTests(unittest.TestCase):
    def setUp(self):
        f = fixture.GovernedBootstrapContractTests()
        f.setUp()
        self.request, self.connection, self.binding = f.request, f.connection, f.binding
        self.now = f.now
        self.aws = Mock()
        self.db = Mock()
        self.principal = Mock(user_id="ce", roles={"CLOUD_ENGINEER"}, platform_scope=False)
        self.release = {"owner": "900000000000", "bucket": "private-bootstrap",
                        "kms": "arn:aws:kms:ap-south-1:900000000000:key/test",
                        "moduleSha256": "a" * 64, "principals": {}}
        for phase in ("PLAN", "APPLY"):
            self.release[phase] = {"projectArn": f"arn:aws:codebuild:ap-south-1:900000000000:project/bootstrap-{phase.lower()}",
                                   "workerRoleArn": f"arn:aws:iam::900000000000:role/bootstrap-{phase.lower()}",
                                   "imageUri": "900000000000.dkr.ecr.ap-south-1.amazonaws.com/navigan/bootstrap-runner@sha256:" + "e"*64}
        self.tx_events = []
        @contextmanager
        def tx():
            self.tx_events.append("BEGIN")
            yield self.db
            self.tx_events.append("COMMIT")
        self.controller = GovernedBootstrap(tx, self.principal, "correlation", aws=self.aws,
                                            release=self.release, clock=lambda: self.now)

    def test_historical_account_stops_before_aws_or_secret_creation(self):
        self.db.execute.return_value.fetchone.side_effect = [None, {"n": 1, "verified": True}, None, None]
        with patch.object(self.controller, "inventory") as inventory, \
                patch.object(self.controller.artifacts, "new_secret") as create:
            with self.assertRaisesRegex(BootstrapContractError, "OWNERSHIP_RECONCILIATION_REQUIRED"):
                self.controller.initialize(self.db, Mock(), self.request, self.connection,
                                           {"version": 2, "kmsKeyArn": "key"})
            inventory.assert_not_called()
            create.assert_not_called()

    def test_unknown_fields_never_dispatch_browser_code(self):
        with self.assertRaisesRegex(BootstrapContractError, "INVALID_BOOTSTRAP_ACTION"):
            self.controller.post(self.request["requestId"], {"action": "start", "version": 2,
                                                           "buildspec": "unreviewed"})
        self.assertEqual(self.tx_events, [])

    def test_dispatch_only_after_committed_intent_and_uncertain_not_retried(self):
        fixture = attempts.DispatchTests()
        fixture.setUp()
        dispatch = fixture.dispatch
        self.controller.scope = Mock(return_value=(Mock(), Mock(), self.request, self.connection))
        self.controller.context = Mock(return_value=(dispatch.binding, {}, {}))
        self.controller.stage = Mock(return_value=(dispatch, 3))
        self.controller.get = Mock(return_value={"status": "RECONCILIATION_REQUIRED"})
        row = {"status": "READY_TO_PLAN", "version": 2}
        def provider(*args):
            self.assertEqual(self.tx_events, ["BEGIN", "COMMIT"])
            raise TimeoutError()
        with patch("navigan.modules.environment_management.bootstrap_control.run_row", return_value=row), \
            patch("navigan.modules.environment_management.bootstrap_control.BootstrapLedger") as ledger, \
            patch("navigan.modules.environment_management.bootstrap_control.start", side_effect=provider) as start:
            self.controller.post(self.request["requestId"], {"action": "start", "version": 2})
            start.assert_called_once()
            ledger.return_value.uncertain.assert_called_once_with(dispatch, 3)
            ledger.return_value.bind_provider.assert_not_called()

    def test_renewal_checks_exact_roles_even_if_discovery_filtered_their_trust(self):
        from navigan.modules.environment_management.bootstrap_control import require_absent_roles

        class MissingRole(Exception):
            pass

        iam = Mock()
        iam.exceptions.NoSuchEntityException = MissingRole
        iam.get_role.side_effect = [MissingRole(), {"Role": {"RoleName": "unrelated"}}]
        with self.assertRaisesRegex(BootstrapContractError, "SHARED_INVENTORY_CHANGED"):
            require_absent_roles(iam, ["absent", "unrelated"])
        iam.get_role.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            require_absent_roles(iam, ["unknown"])
        iam.get_role.side_effect = MissingRole()
        require_absent_roles(iam, ["missing"])

    def test_live_role_verification_rejects_replaced_role_and_extra_policy(self):
        name = "test-role"
        arn = f"arn:aws:iam::{self.binding.account_id}:role/{name}"
        boundary = "arn:aws:iam::aws:policy/ReadOnlyAccess"
        trust = {"Version": "2012-10-17", "Statement": []}
        role_id = "AROA" + "A" * 16
        document = {"resource": {"aws_iam_role": {"role": {
            "name": name, "permissions_boundary": boundary,
            "assume_role_policy": json.dumps(trust), "tags": {"ManagedBy": "Navigan"}}},
            "aws_iam_role_policy_attachment": {}}}
        evidence = [{"roleArn": arn, "roleId": role_id, "boundaryArn": boundary}]
        iam = Mock()
        role = {"Arn": arn, "RoleId": role_id, "Path": "/", "MaxSessionDuration": 3600,
                "PermissionsBoundary": {"PermissionsBoundaryArn": boundary},
                "AssumeRolePolicyDocument": trust, "Tags": [{"Key": "ManagedBy", "Value": "Navigan"}]}
        iam.get_role.return_value = {"Role": role}
        iam.list_attached_role_policies.return_value = {"IsTruncated": False, "AttachedPolicies": []}
        verify_role_inventory(iam, self.binding, document, evidence)
        role["RoleId"] = "AROA" + "B" * 16
        with self.assertRaisesRegex(BootstrapContractError, "CREATED_ROLE_MISMATCH"):
            verify_role_inventory(iam, self.binding, document, evidence)
        role["RoleId"] = role_id
        iam.list_attached_role_policies.return_value["AttachedPolicies"] = [{"PolicyArn": boundary}]
        with self.assertRaisesRegex(BootstrapContractError, "CREATED_ROLE_POLICY_SET_MISMATCH"):
            verify_role_inventory(iam, self.binding, document, evidence)

    def test_storage_version_and_digest_pinned(self):
        storage = PlatformArtifacts(self.aws, self.release)
        storage.s3 = Mock()
        raw = b'{"safe":true}'
        checksum = sha256(raw).hexdigest()
        response = {"VersionId": "v1", "ServerSideEncryption": "aws:kms", "SSEKMSKeyId": storage.kms,
                    "Metadata": {"sha256": checksum}, "ContentLength": len(raw)}
        storage.s3.head_object.return_value = response
        storage.s3.get_object.return_value = response | {"Body": BytesIO(raw)}
        self.assertEqual(storage.read("private/result.json"), ({"safe": True}, "v1", checksum))
        self.assertEqual(storage.s3.get_object.call_args.kwargs["VersionId"], "v1")
        storage.s3.get_object.return_value = response | {"Body": BytesIO(b'{"safe":null}')}
        with self.assertRaisesRegex(BootstrapContractError, "ARTIFACT_DIGEST"):
            storage.read("private/result.json")

    def test_release_buildspec_pinned_and_no_browser_override(self):
        with patch.dict(os.environ, {"NAVIGAN_BOOTSTRAP_RELEASE": json.dumps(self.release)}):
            release = frozen_release()
        spec = ("version: 0.2\nphases:\n  build:\n    commands:\n"
                "      - /opt/venv/bin/python /opt/navigan/runner/main.py "
                "--bucket 'private-bootstrap' --kms-key 'arn:aws:kms:ap-south-1:900000000000:key/test' "
                "--owner '900000000000'\n")
        self.assertEqual(release["PLAN"]["buildspecSha256"], sha256(spec.encode()).hexdigest())
        self.assertEqual(release["PLAN"]["buildspecSha256"], release["APPLY"]["buildspecSha256"])


if __name__ == "__main__":
    unittest.main()

class ExpiredPlanRecoveryTests(unittest.TestCase):
    def setUp(self):
        from datetime import timedelta
        from dataclasses import asdict
        from navigan.modules.environment_management.bootstrap_contract import PlanCertificate, digest
        f = attempts.DispatchTests()
        f.setUp()
        self.dispatch, self.binding = f.dispatch, f.binding
        self.now = datetime(2027, 1, 1, 6, tzinfo=timezone.utc)
        self.issued = self.now - timedelta(hours=12)
        self.grant = {"issued_at": self.issued, "expires_at": self.issued + timedelta(minutes=55)}
        # Real PR126 timing: plan starts 24 minutes after the grant was issued.
        self.intent_at = self.issued + timedelta(minutes=24)
        self.certificate = PlanCertificate(self.binding.identity, "a"*64, "b"*64, "plan-v1", 8,
            (self.intent_at + timedelta(minutes=50)).isoformat(), digest({}))
        self.evidence = {"certificate": asdict(self.certificate),
                         "certificateSha256": self.certificate.identity, "managedPolicyRecords": {},
                         "resources": [{"action": "create"} for _ in range(8)],
                         "grant": {"bindingSha256": self.binding.identity,
                                   "roleArn": self.binding.role_arn("PLAN"), "roleId": "AROA"+"A"*16,
                                   "policySha256": "c"*64, "expiresAt": self.grant["expires_at"].isoformat()}}
        self.proof = {"buildArn": f.build_arn, "dispatchSha256": f.dispatch.identity,
                      "complete": True, "status": "SUCCEEDED"}
        self.result = {"schemaVersion": 1, "phase": "PLAN", "outcome": "PLAN_READY",
                       "attemptId": self.dispatch.attempt_id, "bindingSha256": self.binding.identity,
                       "dispatchSha256": self.dispatch.identity, "buildArn": f.build_arn,
                       "evidence": self.evidence}
        self.attempt = {"phase": "PLAN", "attempt_id": f.dispatch.attempt_id, "project_arn": f.dispatch.project_arn,
                        "worker_role_arn": f.dispatch.worker_role_arn, "image_uri": f.dispatch.image_uri,
                        "input_version": f.dispatch.input_version, "input_sha256": f.dispatch.input_sha256,
                        "buildspec_sha256": f.dispatch.buildspec_sha256, "dispatch_sha256": f.dispatch.identity,
                        "intent_at": self.intent_at, "plan_generation": 1}
        self.db = Mock()
        self.db.execute.return_value.fetchone.side_effect = [{"build_arn": f.build_arn}, None, None]
        self.ledger = Mock()
        self.controller = GovernedBootstrap(Mock(), Mock(), "correlation", aws=Mock(),
            release={"owner":"900000000000","bucket":"private","kms":"arn:aws:kms:ap-south-1:900000000000:key/x"},
            clock=lambda: self.now)
        self.controller.artifacts = Mock()
        self.controller.artifacts.read.return_value = self.result, "result-v1", "d"*64
        self.controller.artifacts.verify_empty_state_for_recovery.return_value = "e"*64

    def record(self, db, table, request_id, **where):
        if table == "bootstrap_execution_attempts":
            return self.attempt
        if table == "bootstrap_execution_authorizations" and where["phase"] == "PLAN":
            return self.grant
        return None

    def refresh(self):
        with patch("navigan.modules.environment_management.bootstrap_control.observe", return_value=self.proof), \
             patch("navigan.modules.environment_management.bootstrap_control.record", side_effect=self.record):
            self.controller.refresh(self.db, {"status": "PLAN_RUNNING", "version": 4, "plan_generation": 1},
                                    self.ledger, self.binding)

    def test_successful_expired_plan_retires_without_accepting_or_dispatching(self):
        self.refresh()
        self.ledger.recover_expired_plan.assert_called_once_with(
            self.dispatch, self.proof, self.certificate, "result-v1", "d"*64, 4,
            self.grant["expires_at"], "e"*64, now=self.now)
        self.ledger.accept_plan.assert_not_called()
        self.ledger.accept_apply.assert_not_called()
        self.controller.artifacts.new_secret.assert_not_called()
        self.controller.artifacts.build.start_build.assert_not_called()

    def test_current_plan_is_accepted_normally(self):
        from datetime import timedelta
        self.now = self.intent_at + timedelta(minutes=1)
        self.refresh()
        self.ledger.accept_plan.assert_called_once()
        self.ledger.recover_expired_plan.assert_not_called()
        self.controller.artifacts.verify_empty_state_for_recovery.assert_not_called()

    def test_only_one_expired_never_recovers(self):
        from datetime import timedelta
        self.now = self.grant["expires_at"] + timedelta(minutes=1)
        self.refresh()
        self.ledger.recover_expired_plan.assert_not_called()

    def test_wrong_scope_never_recovers(self):
        self.result["attemptId"] = "BBA-"+"f"*32
        with self.assertRaisesRegex(BootstrapContractError, "RESULT_SCOPE_MISMATCH"):
            self.refresh()
        self.ledger.recover_expired_plan.assert_not_called()

    def test_existing_apply_attempt_never_recovers(self):
        self.db.execute.return_value.fetchone.side_effect = [{"build_arn": self.proof["buildArn"]}, {"exists": 1}]
        with self.assertRaisesRegex(BootstrapContractError, "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED"):
            self.refresh()
        self.controller.artifacts.verify_empty_state_for_recovery.assert_not_called()
        self.ledger.recover_expired_plan.assert_not_called()

    def test_existing_state_or_lock_never_recovers(self):
        self.controller.artifacts.verify_empty_state_for_recovery.side_effect = BootstrapContractError("BOOTSTRAP_STATE_LOCKED")
        with self.assertRaisesRegex(BootstrapContractError, "STATE_LOCKED"):
            self.refresh()
        self.ledger.recover_expired_plan.assert_not_called()

    def test_unfinished_build_does_not_recognize_expired_result(self):
        self.proof.update(complete=False, status="IN_PROGRESS")
        self.refresh()
        self.controller.artifacts.read.assert_not_called()
        self.ledger.recover_expired_plan.assert_not_called()

    def test_invalid_certificate_digest_never_recovers(self):
        self.evidence["certificateSha256"] = "f"*64
        with self.assertRaisesRegex(BootstrapContractError, "EXPIRED_PLAN_RECOVERY_EVIDENCE_MISMATCH"):
            self.refresh()
        self.ledger.recover_expired_plan.assert_not_called()

    def test_state_history_detected_even_on_later_page(self):
        storage = PlatformArtifacts(Mock(), self.controller.release)
        key = self.binding.state_key
        listing = storage.s3.get_paginator.return_value.paginate
        listing.return_value = [{"IsTruncated":False,"Versions":[{"Key":key+".tflock","VersionId":"v1","IsLatest":False}],
                                 "DeleteMarkers":[{"Key":key+".tflock","VersionId":"v2","IsLatest":True}]}]
        self.assertEqual(len(storage.verify_empty_state_for_recovery(self.binding)), 64)
        listing.assert_called_with(Bucket="private", Prefix=key, ExpectedBucketOwner="900000000000")
        for kind,item in [
            ("Versions",{"Key":key,"VersionId":"past","IsLatest":False}),
            ("DeleteMarkers",{"Key":key,"VersionId":"deleted","IsLatest":True}),
            ("Versions",{"Key":key+".tflock","VersionId":"lock","IsLatest":True}),
        ]:
            listing.return_value = [{"IsTruncated":True}, {"IsTruncated":False,kind:[item]}]
            with self.assertRaises(BootstrapContractError):
                storage.verify_empty_state_for_recovery(self.binding)

    def test_incomplete_or_invalid_state_listing_fails_closed(self):
        storage = PlatformArtifacts(Mock(), self.controller.release)
        listing = storage.s3.get_paginator.return_value.paginate
        for pages in ([], [{}], [{"IsTruncated":True}],
                      [{"IsTruncated":False}, {"IsTruncated":False}],
                      [{"IsTruncated":False,"Versions":[{}]}]):
            listing.return_value = pages
            with self.assertRaisesRegex(BootstrapContractError, "STATE_EVIDENCE_INVALID"):
                storage.verify_empty_state_for_recovery(self.binding)

    def test_new_grant_secret_version_is_same_exact_arn_and_not_current_stage(self):
        storage = PlatformArtifacts(Mock(), self.controller.release)
        arn = (f"arn:aws:secretsmanager:ap-south-1:900000000000:secret:navigan/bootstrap/"
               f"{self.binding.account_id}/{self.binding.lineage_id}/plan-authorization-ABC123")
        old = {"arn":arn,"version":"a"*32}
        def put(**kw):
            self.assertEqual(kw["SecretId"], arn)
            self.assertEqual(kw["VersionStages"], ["navigan-plan-generation-2"])
            self.assertNotEqual(kw["ClientRequestToken"], old["version"])
            return {"ARN":arn,"VersionId":kw["ClientRequestToken"]}
        storage.secrets.put_secret_value.side_effect = put
        new = storage.renew_plan_secret(self.binding, old, 2)
        self.assertEqual(new["arn"], old["arn"])
        self.assertNotEqual(new["version"], old["version"])
        with self.assertRaisesRegex(BootstrapContractError, "SECRET_MISMATCH"):
            storage.renew_plan_secret(self.binding, {"arn":arn.replace("plan-authorization", "apply-authorization"),"version":"a"*32}, 2)

    def test_recovered_authorization_uses_old_consent_reference_and_same_stack(self):
        from navigan.modules.environment_management.bootstrap_contract import digest
        old = {"arn":"old-plan-arn","version":"old-plan-version"}
        current = {"arn":"old-plan-arn","version":"new-plan-version"}
        self.db.execute.return_value.fetchone.side_effect = [self.grant | {"grant_secret":old}]
        self.controller.artifacts.renew_plan_secret.return_value = current
        self.controller.template = Mock(return_value={"Resources":{"PlanningRole":{
            "Type":"AWS::IAM::Role","Condition":"ExpectedAccountAndRegion",
            "Properties":{"RoleName":self.binding.role_arn("PLAN").rsplit("/",1)[-1]}}}})
        row = {"status":"AWAITING_PLAN_AUTHORIZATION","plan_generation":2}
        with patch("navigan.modules.environment_management.bootstrap_control.record", return_value=None):
            response = self.controller.authorize(self.db, {}, {}, row, self.binding, {}, {})
        self.controller.artifacts.renew_plan_secret.assert_called_once_with(self.binding, old, 2)
        self.controller.artifacts.new_secret.assert_not_called()
        self.assertTrue(response["stackUpdateRequired"])
        self.assertNotIn("launchUrl", response)
        self.assertEqual(response["stackName"], "NaviganBootstrapPlan-"+self.binding.request_id[4:])
        self.assertEqual(response["templateSha256"], digest(self.controller.template.return_value))
        insert = self.db.execute.call_args_list[-1]
        self.assertIn("plan_generation", insert.args[0])
        self.assertEqual(insert.args[1][2], 2)
        self.assertEqual(json.loads(insert.args[1][3]), current)
        self.assertGreater(insert.args[1][5], self.now)
