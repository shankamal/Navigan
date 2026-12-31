from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import Mock, patch

from navigan.modules.environment_management.bootstrap_authorization import plan_authorization_template, verify_plan_grant
from navigan.modules.environment_management.bootstrap_contract import (
    Binding, BootstrapContractError, ExecutionConsent, certify_plan, digest,
    transition, validate_fresh_scope, verify_saved_plan,
)


class GovernedBootstrapContractTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 31, 6, tzinfo=timezone.utc)
        self.expiry = self.now + timedelta(minutes=30)
        self.account = "123456789012"
        self.customer = "CUS-example"
        self.request = {
            "requestId": "BRQ-" + "a" * 32, "version": 2,
            "customerId": self.customer, "accountId": self.account, "region": "ap-south-1",
            "discoveryRoleArn": f"arn:aws:iam::{self.account}:role/NaviganDiscoveryRole",
            "status": "APPROVED", "requestedBy": "ce", "decidedBy": "pa",
            "missingResources": [
                "EKS_CLUSTER_ROLE", "EKS_NODE_ROLE", "PROVISIONING_ROLE", "EXTERNAL_ID_SECRET",
            ],
            "requestedActions": [
                "CREATE_EKS_CLUSTER_ROLE", "CREATE_EKS_NODE_ROLE", "CREATE_PROVISIONING_ROLE",
                "REGISTER_EXTERNAL_ID_SECRET",
            ],
            "desiredResources": {
                "EKS_CLUSTER_ROLE": "NaviganEksClusterRole-example",
                "EKS_NODE_ROLE": "NaviganEksNodeRole-example",
                "PROVISIONING_ROLE": "NaviganProvisioningRole",
                "EXTERNAL_ID_SECRET": f"navigan/provisioning/{self.customer}/{self.account}/external-id",
            },
        }
        self.connection = {
            "connection_id": "CAC-" + "b" * 32, "customer_id": self.customer,
            "account_id": self.account, "status": "VERIFIED",
            "discovery_role_arn": self.request["discoveryRoleArn"],
        }
        # Stand-in fixture for one resource's Terraform JSON shape. It does
        # not certify a real module or represent a complete AWS bootstrap.
        self.address = "aws_iam_role.eks_cluster[0]"
        self.expected = {self.address: {
            "type": "aws_iam_role",
            "after": {
                "name": "NaviganEksClusterRole-example",
                "permissions_boundary": f"arn:aws:iam::{self.account}:policy/example-cluster-boundary",
                "assume_role_policy": '{"approved":"fixture"}',
                "tags": {"NaviganCustomerId": self.customer}, "force_detach_policies": False,
            },
            "after_unknown": {"id": True, "arn": True},
        }}
        self.binding = Binding(self.request["requestId"], 2, self.customer, self.account,
                               "ap-south-1", self.connection["connection_id"], "BBL-" + "c" * 32,
                               "d" * 64, "e" * 64, digest(self.expected), "1.17.0")
        self.plan = {
            "format_version": "1.2", "terraform_version": "1.17.0", "complete": True,
            "applyable": True, "errored": False, "resource_changes": [{
                "address": self.address, "mode": "managed", "type": "aws_iam_role",
                "provider_name": "registry.terraform.io/hashicorp/aws",
                "change": {"actions": ["create"], "before": None,
                           "after": deepcopy(self.expected[self.address]["after"]),
                           "after_unknown": deepcopy(self.expected[self.address]["after_unknown"])},
            }],
        }
        self.scope = {
            "historical_ownership": False, "approved_lineage_exists": False, "mandatory_names_present": False,
        }

    def cert(self, plan=None, expected=None, artifact_version="version-1", binding=None):
        return certify_plan(binding or self.binding, b"saved-plan-fixture",
                            self.plan if plan is None else plan,
                            self.expected if expected is None else expected,
                            artifact_version, now=self.now, expiry=self.expiry)

    def consent(self, cert):
        return ExecutionConsent(self.binding.identity, cert.identity, self.binding.role_arn("APPLY"),
                                "AROA" + "Q" * 20, "f" * 64, self.expiry.isoformat(), "pa")

    def test_fresh_scope(self):
        validate_fresh_scope(self.request, self.connection, **self.scope)

    def test_approved_request_must_be_independently_reviewed(self):
        for status, decided_by in [("REQUESTED", "pa"), ("APPROVED", "ce"), ("APPROVED", None)]:
            with self.subTest(status=status, reviewer=decided_by), self.assertRaises(BootstrapContractError):
                validate_fresh_scope(dict(self.request, status=status, decidedBy=decided_by),
                                     self.connection, **self.scope)

    def test_historical_account_and_existing_names_fail_closed(self):
        for flag in self.scope:
            with self.subTest(flag=flag), self.assertRaisesRegex(BootstrapContractError, "OWNERSHIP"):
                validate_fresh_scope(self.request, self.connection, **(self.scope | {flag: True}))
        with self.assertRaisesRegex(BootstrapContractError, "OWNERSHIP"):
            validate_fresh_scope(self.request, dict(self.connection, reconnect_after="CAC-old"), **self.scope)

    def test_cross_customer_account_and_discovery_role_rejected(self):
        for field, value in (("account_id", "999999999999"), ("customer_id", "CUS-other"),
                             ("status", "OFFBOARDED"), ("discovery_role_arn", "wrong")):
            with self.subTest(field=field), self.assertRaisesRegex(BootstrapContractError, "CONNECTION"):
                validate_fresh_scope(self.request, dict(self.connection, **{field: value}), **self.scope)

    def test_arbitrary_role_and_secret_names_rejected(self):
        for name in self.request["desiredResources"]:
            changed = deepcopy(self.request)
            changed["desiredResources"][name] = "unrelated-resource"
            with self.subTest(name=name), self.assertRaisesRegex(BootstrapContractError, "NAMES"):
                validate_fresh_scope(changed, self.connection, **self.scope)

    def test_unsupported_scope_rejected(self):
        changed = deepcopy(self.request)
        changed["missingResources"].append("KMS_KEY")
        changed["requestedActions"].append("CREATE_KMS_KEY")
        with self.assertRaisesRegex(BootstrapContractError, "SCOPE"):
            validate_fresh_scope(changed, self.connection, **self.scope)

    def test_account_global_state_identity(self):
        self.assertEqual(self.binding.state_key, replace(self.binding, region="us-east-1").state_key)
        self.assertNotEqual(self.binding.identity, replace(self.binding, region="us-east-1").identity)
        self.assertNotEqual(self.binding.role_arn("PLAN"), self.binding.role_arn("APPLY"))
        with self.assertRaises(BootstrapContractError):
            replace(self.binding, account_id="123*")

    def test_create_plan_certificate(self):
        cert = self.cert()
        self.assertEqual(cert.resource_count, 1)
        self.assertEqual(cert.binding_sha256, self.binding.identity)
        self.assertNotIn("assume_role_policy", str(cert))
        self.assertNotIn("saved-plan-fixture", str(cert))

    def test_partial_and_drifted_plans_rejected(self):
        for field, value in (("applyable", False), ("complete", False), ("errored", True),
                             ("resource_drift", [1]), ("deferred_changes", [1]),
                             ("action_invocations", [1]), ("format_version", "2.0"),
                             ("terraform_version", "0.0.1")):
            with self.subTest(field=field), self.assertRaises(BootstrapContractError):
                self.cert(dict(self.plan, **{field: value}))

    def test_non_create_plan_actions_rejected(self):
        for actions in (["update"], ["delete"], ["delete", "create"], ["no-op"], ["read"]):
            plan = deepcopy(self.plan)
            plan["resource_changes"][0]["change"]["actions"] = actions
            with self.subTest(actions=actions), self.assertRaisesRegex(BootstrapContractError, "NON_CREATE"):
                self.cert(plan)

    def test_unexpected_before_import_move_and_provider_rejected(self):
        for path, field, value in (
            ("change", "before", {}), ("change", "importing", {"id": "existing"}),
            ("resource", "previous_address", "old"), ("resource", "deposed", "old"),
            ("resource", "module_address", "module.other"), ("resource", "provider_name", "untrusted"),
        ):
            plan = deepcopy(self.plan)
            resource = plan["resource_changes"][0]
            (resource["change"] if path == "change" else resource)[field] = value
            with self.subTest(field=field), self.assertRaises(BootstrapContractError):
                self.cert(plan)

    def test_unapproved_policy_boundary_tags_and_unknown_values_rejected(self):
        for key, value in (
            ("assume_role_policy", '{"untrusted":"fixture"}'), ("permissions_boundary", None),
            ("tags", {}), ("force_detach_policies", 0), ("name", "OtherRole"),
        ):
            plan = deepcopy(self.plan)
            plan["resource_changes"][0]["change"]["after"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(BootstrapContractError, "VALUES"):
                self.cert(plan)
        plan = deepcopy(self.plan)
        plan["resource_changes"][0]["change"]["after_unknown"]["assume_role_policy"] = True
        with self.assertRaisesRegex(BootstrapContractError, "VALUES"):
            self.cert(plan)

    def test_missing_extra_duplicate_resource_and_spec_rejected(self):
        for changes in ([], [self.plan["resource_changes"][0]] * 2,
                        [dict(self.plan["resource_changes"][0], address="aws_s3_bucket.other")]):
            with self.subTest(changes=len(changes)), self.assertRaisesRegex(BootstrapContractError, "SCOPE"):
                self.cert(dict(self.plan, resource_changes=changes))
        changed = deepcopy(self.expected)
        changed[self.address]["after"]["name"] = "changed"
        with self.assertRaisesRegex(BootstrapContractError, "SPEC"):
            self.cert(expected=changed)

    def test_no_unversioned_artifact(self):
        for version in ("", "null", None):
            with self.subTest(version=version), self.assertRaisesRegex(BootstrapContractError, "VERSION"):
                self.cert(artifact_version=version)

    def test_exact_saved_plan_and_independent_approval(self):
        cert = self.cert()
        verify_saved_plan(self.binding, cert, self.consent(cert), b"saved-plan-fixture", "version-1",
                          requester="ce", plan_actor="ce", executor="ce", now=self.now)

    def test_tampered_plan_and_s3_version_rejected(self):
        cert = self.cert()
        for data, version in ((b"tampered", "version-1"), (b"saved-plan-fixture", "version-2")):
            with self.subTest(version=version), self.assertRaisesRegex(BootstrapContractError, "CHANGED"):
                verify_saved_plan(self.binding, cert, self.consent(cert), data, version,
                                  requester="ce", plan_actor="ce", executor="ce", now=self.now)

    def test_reviewer_cannot_execute_or_prepare_own_plan(self):
        cert = self.cert()
        for requester, planner, executor in (("pa", "ce", "ce"), ("ce", "pa", "ce"), ("ce", "ce", "pa")):
            with self.subTest(actors=(requester, planner, executor)), self.assertRaisesRegex(
                BootstrapContractError, "INDEPENDENT"
            ):
                self.consent(cert).validate(self.binding, cert, requester=requester, plan_actor=planner,
                                            executor=executor, now=self.now)

    def test_expired_plan_or_grant_and_scope_drift_rejected(self):
        cert = self.cert()
        for binding in (replace(self.binding, region="us-east-1"), replace(self.binding, request_version=3),
                        replace(self.binding, image_sha256="1" * 64)):
            with self.assertRaisesRegex(BootstrapContractError, "BINDING"):
                cert.validate(binding, now=self.now)
        with self.assertRaisesRegex(BootstrapContractError, "EXPIRED"):
            cert.validate(self.binding, now=self.expiry)
        with self.assertRaisesRegex(BootstrapContractError, "GRANT_EXPIRED"):
            replace(self.consent(cert), expires_at=self.now.isoformat()).validate(
                self.binding, cert, requester="ce", plan_actor="ce", executor="ce", now=self.now)
        with self.assertRaisesRegex(BootstrapContractError, "GRANT_BINDING"):
            replace(self.consent(cert), grant_role_arn=self.binding.role_arn("PLAN")).validate(
                self.binding, cert, requester="ce", plan_actor="ce", executor="ce", now=self.now)

    def test_state_progress_requires_all_gates(self):
        events = ("PLAN_AUTHORIZATION_CONFIRMED", "PLAN_DISPATCH_INTENT", "PLAN_BUILD_BOUND", "PLAN_CERTIFIED",
                  "EXECUTION_APPROVED", "APPLY_AUTHORIZATION_CONFIRMED", "APPLY_DISPATCH_INTENT",
                  "APPLY_BUILD_BOUND", "APPLY_SUCCEEDED", "VERIFIED")
        state, version = "AWAITING_PLAN_AUTHORIZATION", 1
        for event in events:
            state, version = transition(state, event, version=version, expected_version=version)
        self.assertEqual((state, version), ("COMPLETED", 11))

    def test_no_skip_no_replay_no_automatic_retry(self):
        for state, event in (("PLAN_READY", "APPLY_DISPATCH_INTENT"), ("READY_TO_APPLY", "VERIFIED"),
                             ("PLAN_RUNNING", "PLAN_DISPATCH_INTENT"),
                             ("RECONCILIATION_REQUIRED", "APPLY_DISPATCH_INTENT"),
                             ("COMPLETED", "APPLY_SUCCEEDED")):
            with self.subTest(state=state, event=event), self.assertRaises(BootstrapContractError):
                transition(state, event, version=2, expected_version=2)
        with self.assertRaisesRegex(BootstrapContractError, "CONCURRENT"):
            transition("READY_TO_PLAN", "PLAN_DISPATCH_INTENT", version=2, expected_version=1)
        self.assertEqual(transition("APPLY_STARTING", "OUTCOME_UNKNOWN", version=2, expected_version=2),
                         ("RECONCILIATION_REQUIRED", 3))

    def template(self, **kwargs):
        options = dict(
            platform_plan_principal="arn:aws:iam::900000000000:role/DedicatedBootstrapPlanWorker",
            external_id="synthetic-external-id-" + "x" * 32,
            existing_kms_key_arn=f"arn:aws:kms:ap-south-1:{self.account}:key/12345678-aaaa-bbbb-cccc-123456789abc",
            now=self.now, expires_at=self.expiry, **self.scope,
        )
        return plan_authorization_template(
            self.binding, self.request, self.connection, **(options | kwargs))

    def test_browser_plan_grant_has_only_one_named_read_only_role(self):
        template = self.template()
        self.assertEqual(set(template["Resources"]), {"PlanningRole"})
        props = template["Resources"]["PlanningRole"]["Properties"]
        self.assertEqual(props["RoleName"], self.binding.role_arn("PLAN").rsplit("/", 1)[1])
        statements = props["Policies"][0]["PolicyDocument"]["Statement"]
        allows = [s for s in statements if s["Effect"] == "Allow"]
        self.assertTrue(all(s["Resource"] != "*" for s in allows))
        self.assertEqual({action for s in allows for action in s["Action"]}, {
            "iam:GetRole", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies",
            "iam:ListRolePolicies", "iam:ListRoleTags", "kms:DescribeKey", "kms:GetKeyPolicy",
            "iam:GetPolicy", "iam:GetPolicyVersion",
        })
        self.assertTrue(any(s.get("NotAction") and s["Effect"] == "Deny" for s in statements))
        trust = props["AssumeRolePolicyDocument"]["Statement"][0]
        self.assertEqual(trust["Principal"]["AWS"],
                         "arn:aws:iam::900000000000:role/DedicatedBootstrapPlanWorker")
        self.assertIn("DateLessThan", trust["Condition"])
        self.assertIn("sts:RoleSessionName", trust["Condition"]["StringEquals"])
        self.assertEqual(template["Resources"]["PlanningRole"]["Condition"], "ExpectedAccountAndRegion")

    def test_browser_grant_invalid_scope_or_expiry_rejected(self):
        for overrides in (
            {"platform_plan_principal": f"arn:aws:iam::{self.account}:role/AnyRole"},
            {"platform_plan_principal": "arn:aws:iam::900000000000:root"},
            {"existing_kms_key_arn": "arn:aws:kms:ap-south-1:111111111111:key/*"},
            {"expires_at": self.now + timedelta(hours=24)}, {"external_id": "short"},
            {"historical_ownership": True},
        ):
            with self.subTest(keys=list(overrides)), self.assertRaises(BootstrapContractError):
                self.template(**overrides)

    def grant_fixture(self):
        template = self.template()
        props = template["Resources"]["PlanningRole"]["Properties"]
        name = props["RoleName"]
        role_id = "AROA" + "Q" * 20
        session_name = "NaviganBootstrapPlan-" + self.binding.request_id[4:]
        sts, iam, session = Mock(), Mock(), Mock()
        session.client.side_effect = lambda service: {"sts": sts, "iam": iam}[service]
        sts.get_caller_identity.return_value = {
            "Account": self.account, "Arn": f"arn:aws:sts::{self.account}:assumed-role/{name}/{session_name}",
            "UserId": f"{role_id}:{session_name}",
        }
        iam.get_role.return_value = {"Role": {
            "Arn": self.binding.role_arn("PLAN"), "RoleName": name, "RoleId": role_id,
            "MaxSessionDuration": 3600, "AssumeRolePolicyDocument": deepcopy(props["AssumeRolePolicyDocument"]),
            "Tags": deepcopy(props["Tags"]),
        }}
        iam.list_role_policies.return_value = {"IsTruncated": False, "PolicyNames": ["NaviganGovernedBootstrapPlan"]}
        iam.list_attached_role_policies.return_value = {"IsTruncated": False, "AttachedPolicies": []}
        iam.get_role_policy.return_value = {"RoleName": name, "PolicyName": "NaviganGovernedBootstrapPlan",
                                            "PolicyDocument": deepcopy(props["Policies"][0]["PolicyDocument"])}
        return template, session, sts, iam

    def test_plan_authorization_verified_exactly(self):
        template, session, _, _ = self.grant_fixture()
        proof = verify_plan_grant(self.binding, template, session, now=self.now)
        self.assertEqual(proof["bindingSha256"], self.binding.identity)
        self.assertEqual(proof["roleArn"], self.binding.role_arn("PLAN"))
        self.assertNotIn("synthetic-external-id", str(proof))

    def test_plan_authorization_rejects_wrong_identity_and_trust(self):
        template, session, sts, iam = self.grant_fixture()
        sts.get_caller_identity.return_value["Account"] = "999999999999"
        with self.assertRaisesRegex(BootstrapContractError, "IDENTITY"):
            verify_plan_grant(self.binding, template, session, now=self.now)
        template, session, sts, iam = self.grant_fixture()
        iam.get_role.return_value["Role"]["AssumeRolePolicyDocument"]["Statement"][0]["Principal"] = {"AWS": "*"}
        with self.assertRaisesRegex(BootstrapContractError, "TRUST"):
            verify_plan_grant(self.binding, template, session, now=self.now)

    def test_plan_authorization_rejects_extra_or_changed_policy_and_expiry(self):
        template, session, sts, iam = self.grant_fixture()
        iam.list_attached_role_policies.return_value["AttachedPolicies"] = [{"PolicyName": "extra"}]
        with self.assertRaisesRegex(BootstrapContractError, "POLICY_SET"):
            verify_plan_grant(self.binding, template, session, now=self.now)
        template, session, sts, iam = self.grant_fixture()
        iam.get_role_policy.return_value["PolicyDocument"]["Statement"][0]["Action"].append("iam:CreateRole")
        with self.assertRaisesRegex(BootstrapContractError, "POLICY_MISMATCH"):
            verify_plan_grant(self.binding, template, session, now=self.now)
        with self.assertRaisesRegex(BootstrapContractError, "EXPIRED"):
            verify_plan_grant(self.binding, template, session, now=self.expiry)

    def test_worker_decodes_saved_binary_and_never_accepts_caller_json(self):
        runner_file = Path(__file__).resolve().parents[1] / "provisioning/bootstrap_runner/certificate.py"
        spec = importlib.util.spec_from_file_location("bootstrap_worker_certificate", runner_file)
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            binary = directory / "terraform"
            binary.touch()
            def process(args, **kwargs):
                self.assertEqual(args[:3], [str(binary), "show", "-json"])
                self.assertEqual(Path(args[3]).read_bytes(), b"saved-plan-fixture")
                self.assertEqual(kwargs["cwd"], directory)
                self.assertNotIn("AWS_ACCESS_KEY_ID", kwargs["env"])
                self.assertNotIn("TF_CLI_ARGS", kwargs["env"])
                return subprocess.CompletedProcess(args, 0, json.dumps(self.plan).encode(), b"")
            with patch.object(worker.subprocess, "run", side_effect=process):
                cert = worker.certify_saved_artifact(
                    self.binding, b"saved-plan-fixture", self.expected, "v1",
                    terraform_path=binary, initialized_module=directory, now=self.now, expiry=self.expiry)
                self.assertEqual(cert.plan_sha256, self.cert().plan_sha256)
            with patch.object(worker.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, b'{"a":1,"a":2}', b"")):
                with self.assertRaisesRegex(BootstrapContractError, "DUPLICATE_PLAN_JSON_KEY"):
                    worker.certify_saved_artifact(
                        self.binding, b"saved-plan-fixture", self.expected, "v1",
                        terraform_path=binary, initialized_module=directory, now=self.now, expiry=self.expiry)
            with patch.object(worker.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 1, b"", b"synthetic-sensitive-value")):
                with self.assertRaisesRegex(BootstrapContractError, "^PLAN_DECODE_FAILED$"):
                    worker.certify_saved_artifact(
                        self.binding, b"saved-plan-fixture", self.expected, "v1",
                        terraform_path=binary, initialized_module=directory, now=self.now, expiry=self.expiry)


if __name__ == "__main__":
    unittest.main()
