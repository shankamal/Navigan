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
