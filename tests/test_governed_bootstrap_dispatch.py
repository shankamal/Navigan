import unittest
from hashlib import sha256
from copy import deepcopy
from unittest.mock import Mock
from dataclasses import replace

import test_governed_bootstrap_contract as fixtures
from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError
from navigan.modules.environment_management.bootstrap_dispatch import Dispatch, start, observe, validate_result


class DispatchTests(unittest.TestCase):
    def setUp(self):
        base = fixtures.GovernedBootstrapContractTests()
        base.setUp()
        self.binding = base.binding
        self.dispatch = Dispatch(self.binding, "PLAN", "BBA-" + "1"*32,
                                 "arn:aws:codebuild:ap-south-1:900000000000:project/navigan-bootstrap-plan",
                                 "arn:aws:iam::900000000000:role/BootstrapPlanWorker",
                                 "900000000000.dkr.ecr.ap-south-1.amazonaws.com/navigan/bootstrap@sha256:" +
                                 self.binding.image_sha256, "immutable-version", "a"*64, sha256(b"fixed").hexdigest())
        self.build_arn = self.dispatch.project_arn.replace(":project/", ":build/") + ":12345678-aaaa-bbbb-cccc-123456789abc"
        self.build = {
            "arn": self.build_arn, "id": self.dispatch.project + ":12345678-aaaa-bbbb-cccc-123456789abc",
            "projectName": self.dispatch.project, "serviceRole": self.dispatch.worker_role_arn,
            "environment": {"image": self.dispatch.image_uri, "privilegedMode": False,
                            "imagePullCredentialsType": "SERVICE_ROLE", "type": "LINUX_CONTAINER",
                            "environmentVariables": self.dispatch.overrides +
                            [{"name": "NAVIGAN_BOOTSTRAP_PHASE", "type": "PLAINTEXT", "value": "PLAN"}]},
            "source": {"type": "NO_SOURCE", "buildspec": "fixed"}, "artifacts": {},
            "buildStatus": "SUCCEEDED", "buildComplete": True,
        }
        self.codebuild = Mock()
        self.codebuild.start_build.return_value = {"build": self.build}
        self.codebuild.batch_get_projects.return_value = {"projects": [{"arn": self.dispatch.project_arn,
            "artifacts": {"type": "NO_ARTIFACTS"}, "autoRetryLimit": 0,
            "source": {"type": "NO_SOURCE", "buildspec": "fixed"},
            "serviceRole": self.dispatch.worker_role_arn,
            "environment": self.build["environment"] | {"environmentVariables": [
                {"name": "NAVIGAN_BOOTSTRAP_PHASE", "value": "PLAN", "type": "PLAINTEXT"}]}}]}
        self.codebuild.batch_get_builds.return_value = {"builds": [self.build]}

    def test_start_only_committed_input_overrides(self):
        proof = start(self.codebuild, self.dispatch)
        self.assertEqual(proof["buildArn"], self.build_arn)
        self.codebuild.start_build.assert_called_once_with(
            projectName=self.dispatch.project, idempotencyToken=self.dispatch.attempt_id,
            environmentVariablesOverride=self.dispatch.overrides)

    def test_drifted_project_is_rejected_before_start(self):
        project = self.codebuild.batch_get_projects.return_value["projects"][0]
        project["environment"]["image"] = "untrusted:latest"
        with self.assertRaisesRegex(BootstrapContractError, "PROJECT_CONFIGURATION_MISMATCH"):
            start(self.codebuild, self.dispatch)
        self.codebuild.start_build.assert_not_called()

    def test_mismatch_or_unknown_build_does_not_advance(self):
        for key, value in (("serviceRole", "forged"), ("projectName", "other"), ("arn", "wrong")):
            self.codebuild.batch_get_builds.return_value = {"builds": [self.build | {key: value}]}
            with self.subTest(key=key), self.assertRaises(BootstrapContractError):
                observe(self.codebuild, self.dispatch, self.build_arn)
        self.codebuild.batch_get_builds.return_value = {"builds": [], "buildsNotFound": [self.build_arn]}
        with self.assertRaises(BootstrapContractError):
            observe(self.codebuild, self.dispatch, self.build_arn)

    def test_build_image_and_env_overrides_fail_closed(self):
        for key, value in (("privilegedMode", True), ("image", "untrusted:latest"),
                           ("environmentVariables", self.dispatch.overrides)):
            bad = deepcopy(self.build)
            bad["environment"][key] = value
            with self.subTest(key=key), self.assertRaises(BootstrapContractError):
                self.dispatch.validate_build(bad)

    def test_result_requires_success_and_exact_attempt(self):
        proof = observe(self.codebuild, self.dispatch, self.build_arn)
        result = {"schemaVersion": 1, "attemptId": self.dispatch.attempt_id,
                  "bindingSha256": self.binding.identity, "dispatchSha256": self.dispatch.identity,
                  "buildArn": self.build_arn, "phase": "PLAN", "outcome": "PLAN_READY",
                  "evidence": {"synthetic": True}}
        self.assertEqual(validate_result(self.dispatch, proof, result), {"synthetic": True})
        with self.assertRaises(BootstrapContractError):
            validate_result(self.dispatch, proof | {"status": "IN_PROGRESS"}, result)
        for field in ("attemptId", "buildArn", "bindingSha256", "dispatchSha256", "phase"):
            with self.subTest(field=field), self.assertRaises(BootstrapContractError):
                validate_result(self.dispatch, proof, result | {field: "unrelated"})

    def test_image_must_match_pinned_digest_and_project_phase(self):
        for change in ({"image_uri": self.dispatch.image_uri.split("@")[0]+":latest"},
                       {"phase": "APPLY"}, {"input_version": "null"}):
            with self.subTest(change=change), self.assertRaises(BootstrapContractError):
                replace(self.dispatch, **change)
