"""Offline contract/worker tests. No real IAM, Terraform or state access."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
import importlib.util
import json
import unittest

import test_governed_bootstrap_contract as fixtures
from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError, digest, PlanCertificate
from navigan.modules.environment_management.bootstrap_spec import (
    CLUSTER_POLICY, NODE_POLICIES, allow, policy, spec, certify_resource_projection, js,
    boundary_arn, provisioning_boundary, node_boundary, ECR_PULL_ONLY,
)
from navigan.modules.environment_management.bootstrap_apply_authorization import apply_template

path = Path(__file__).resolve().parents[1] / "provisioning/bootstrap_runner/executor.py"
loader = importlib.util.spec_from_file_location("governed_bootstrap_executor", path)
worker = importlib.util.module_from_spec(loader)
loader.loader.exec_module(worker)


class FakeAwsError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        base = fixtures.GovernedBootstrapContractTests()
        base.setUp()
        self.__dict__.update(base.__dict__)
        self.principals = {key: f"arn:aws:iam::900000000000:role/{key}"
                           for key in ("execution", "validation", "automatic", "manual")}
        self.kms = f"arn:aws:kms:ap-south-1:{self.account}:key/12345678-aaaa-bbbb-cccc-123456789abc"
        self.external_id = "x" * 64
        self.document = spec(self.request, self.principals, self.external_id, self.kms, worker.PROVIDER_VERSION)
        self.binding = replace(self.binding, expected_spec_sha256=digest(self.document))
        self.managed = {arn: {"version": "v1", "document": policy([allow(action)])}
                        for arn, action in zip((CLUSTER_POLICY, *NODE_POLICIES),
                                               ("eks:DescribeCluster", "eks-auth:AssumeRoleForPodIdentity",
                                                "ecr:GetAuthorizationToken", "ec2:AssignPrivateIpAddresses"))}
        self.attempt = "BBA-" + "f" * 32
        self.raw = b"synthetic-saved-plan"
        self.plan = {"terraform_version": self.binding.terraform_version, "format_version": "1.2",
                     "complete": True, "applyable": True, "errored": False,
                     "resource_changes": [
                         {"address": f"{kind}.{label}", "mode": "managed", "type": kind,
                          "provider_name": "registry.terraform.io/hashicorp/aws",
                          "change": {"actions": ["create"], "before": None,
                                     "after": {k: v for k, v in values.items() if k != "depends_on"},
                                     "after_unknown": {"id": True}}}
                         for kind, labels in self.document["resource"].items()
                         for label, values in labels.items()
                     ]}
        self.certificate = PlanCertificate(self.binding.identity, worker.sha(self.raw), digest(self.plan),
                                           "version-1", 8, self.expiry.isoformat(), digest(self.managed))
        self.grant = {"roleArn": self.binding.role_arn("APPLY"), "roleId": "AROA" + "Q" * 20,
                      "policySha256": "a" * 64, "expiresAt": self.expiry.isoformat()}
        self.session = Mock()
        self.iam = Mock()
        self.kms_client = Mock()
        self.session.client.side_effect = lambda name: {"iam": self.iam, "kms": self.kms_client}[name]
        self.iam.get_role.side_effect = FakeAwsError("NoSuchEntity")
        self.kms_client.describe_key.return_value = {"KeyMetadata": {
            "Arn": self.kms, "KeyManager": "CUSTOMER", "Enabled": True, "KeyState": "Enabled",
            "KeyUsage": "ENCRYPT_DECRYPT", "KeySpec": "SYMMETRIC_DEFAULT",
        }}
        self.artifacts = Mock()
        self.artifacts.get.return_value = self.raw
        self.artifacts.put.return_value = "version-1"
        self.module = Mock()
        self.module.create_plan.return_value = self.raw
        self.module.decode.return_value = self.plan
        self.module_class = Mock(return_value=self.module)

    def template(self):
        return apply_template(self.binding, self.document, self.managed,
                              "arn:aws:iam::900000000000:role/ApplyWorker", "y" * 64,
                              self.now, self.expiry)

    def test_spec_exact_scope_read_only_kms_reference(self):
        self.assertEqual(set(self.document["resource"]), {
            "aws_iam_role", "aws_iam_role_policy", "aws_iam_role_policy_attachment",
        })
        self.assertEqual(len(certify_resource_projection(self.plan, self.document, self.binding.terraform_version)), 8)
        self.assertEqual(self.document["provider"]["aws"]["allowed_account_ids"], [self.account])
        self.assertNotIn("aws_kms_key", self.document["resource"])
        self.assertEqual(self.document["resource"]["aws_iam_role"]["cluster"]["permissions_boundary"], CLUSTER_POLICY)

    def test_every_projection_field_is_checked(self):
        for field, value in (("name", "Other"), ("permissions_boundary", None), ("tags", {})):
            modified = deepcopy(self.plan)
            modified["resource_changes"][0]["change"]["after"][field] = value
            with self.subTest(field=field), self.assertRaises(BootstrapContractError):
                certify_resource_projection(modified, self.document, self.binding.terraform_version)
        for actions in (["delete"], ["update"], ["no-op"], ["create", "delete"]):
            modified = deepcopy(self.plan)
            modified["resource_changes"][0]["change"]["actions"] = actions
            with self.subTest(actions=actions), self.assertRaises(BootstrapContractError):
                certify_resource_projection(modified, self.document, self.binding.terraform_version)

    def test_real_provider_6660_role_projection(self):
        # Exact known/unknown field shape produced by the isolated real
        # Terraform 1.16.2 / AWS 6.66.0 CI saved plan.
        actual = deepcopy(self.plan)
        for item in actual["resource_changes"]:
            change = item["change"]
            if item["type"] == "aws_iam_role":
                change["after"]["description"] = None
                change["after"]["tags_all"] = deepcopy(change["after"]["tags"])
                change["after_unknown"] = {
                    "arn": True, "create_date": True, "id": True, "inline_policy": True,
                    "managed_policy_arns": True, "name_prefix": True, "tags": {},
                    "tags_all": {}, "unique_id": True,
                }
            elif item["type"] == "aws_iam_role_policy":
                change["after_unknown"]["name_prefix"] = True
        self.assertEqual(len(certify_resource_projection(actual, self.document, self.binding.terraform_version)), 8)
        for field, section, value, error in (
            ("name_prefix", "after", "different-", "UNAPPROVED_ROLE_POLICY"),
            ("name_prefix", "after_unknown", {"unexpected": True}, "UNAPPROVED_ROLE_POLICY"),
            ("tags_all", "after_unknown", True, "UNVERIFIED_RESOURCE_VALUE"),
            ("tags", "after_unknown", {"NaviganCustomerId": True}, "UNVERIFIED_RESOURCE_VALUE"),
            ("unexpected_attribute", "after_unknown", True, "UNEXPECTED_UNKNOWN_VALUE"),
            ("name", "after_unknown", True, "UNVERIFIED_RESOURCE_VALUE"),
        ):
            modified = deepcopy(actual)
            modified["resource_changes"][0]["change"][section][field] = value
            with self.subTest(field=field, section=section), self.assertRaisesRegex(BootstrapContractError, error):
                certify_resource_projection(modified, self.document, self.binding.terraform_version)

    def test_apply_grant_scope_and_policy_size(self):
        template = self.template()
        resources = template["Resources"]
        self.assertEqual(set(resources), {"ApplyRole", "NodeBoundary", "ProvisioningBoundary"})
        statement = resources["ApplyRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        for item in statement:
            if item["Effect"] == "Allow":
                self.assertNotEqual(item["Resource"], "*")
        creates = [s for s in statement if s.get("Action") == "iam:CreateRole" and s["Effect"] == "Allow"]
        self.assertEqual(len(creates), 3)
        self.assertEqual({s["Condition"]["StringEquals"]["iam:PermissionsBoundary"] for s in creates},
                         {CLUSTER_POLICY, boundary_arn(self.account, self.binding.request_id, "node"),
                          boundary_arn(self.account, self.binding.request_id, "provisioning")})
        self.assertLess(len(js(resources["ProvisioningBoundary"]["Properties"]["PolicyDocument"])), 6145)
        self.assertLess(len(js(resources["ApplyRole"]["Properties"]["Policies"][0]["PolicyDocument"])), 10241)

    def test_ecr_v2_preserves_effective_node_boundary_and_signed_records(self):
        nodes = {k: self.managed[k] for k in NODE_POLICIES}
        before = node_boundary(nodes)
        target = "arn:aws:signin:*:*:service-principal/ecr.amazonaws.com"
        record = nodes[ECR_PULL_ONLY]
        record["version"] = "v2"
        record["document"]["Statement"].append(allow(["signin:CreateBearerToken"], target))
        original = deepcopy(nodes)
        self.assertEqual(node_boundary(nodes), before)
        boundary = self.template()["Resources"]["NodeBoundary"]["Properties"]["PolicyDocument"]
        self.assertEqual(boundary, before)
        self.assertNotIn("signin:", js(boundary))
        self.assertEqual(nodes, original)
        token = record["document"]["Statement"][-1]
        for statements in ([token], [allow("ecr:GetAuthorizationToken"), token, token]):
            record["document"]["Statement"] = statements
            with self.assertRaisesRegex(BootstrapContractError, "INVALID_MANAGED_POLICY"):
                node_boundary(nodes)

    def test_bearer_token_exception_is_source_version_and_resource_specific(self):
        target = "arn:aws:signin:*:*:service-principal/ecr.amazonaws.com"
        token = "signin:CreateBearerToken"
        for source, version, extra in (
            (ECR_PULL_ONLY, "v1", allow([token], target)),
            (ECR_PULL_ONLY, "v3", allow([token], target)),
            (NODE_POLICIES[0], "v2", allow([token], target)),
            (NODE_POLICIES[2], "v2", allow([token], target)),
            (ECR_PULL_ONLY, "v2", allow([token], "*")),
            (ECR_PULL_ONLY, "v2", allow([token], [target, "*"])),
            (ECR_PULL_ONLY, "v2", allow([token], target + ".other")),
            (ECR_PULL_ONLY, "v2", allow([token, "iam:PassRole"], target)),
            (ECR_PULL_ONLY, "v2", allow(["signin:*"], target)),
            (ECR_PULL_ONLY, "v2", allow([token], target, Condition={})),
            (ECR_PULL_ONLY, "v2", {**allow([token], target), "Effect": "Deny"}),
        ):
            with self.subTest(source=source, version=version, statement=extra):
                nodes = deepcopy({k: self.managed[k] for k in NODE_POLICIES})
                nodes[source]["version"] = version
                nodes[source]["document"]["Statement"].append(extra)
                with self.assertRaises(BootstrapContractError):
                    node_boundary(nodes)

    def test_unapproved_managed_policy_action_rejected(self):
        self.managed[NODE_POLICIES[0]]["document"] = policy([allow("iam:CreateUser")])
        with self.assertRaisesRegex(BootstrapContractError, "UNSUPPORTED_NODE_POLICY_ACTION"):
            self.template()

    def test_absence_discovery_fails_on_denied_or_existing_role(self):
        self.iam.get_role.side_effect = FakeAwsError("AccessDenied")
        with self.assertRaisesRegex(BootstrapContractError, "ROLE_ABSENCE_UNVERIFIED"):
            worker.require_absent_roles(self.iam, self.document)
        self.iam.get_role.side_effect = None
        self.iam.get_role.return_value = {"Role": {"Arn": "existing"}}
        with self.assertRaisesRegex(BootstrapContractError, "ROLE_ALREADY_EXISTS"):
            worker.require_absent_roles(self.iam, self.document)

    def test_negative_assume_role_probes_fail_closed(self):
        sts = Mock()
        sts.assume_role.return_value = {"Credentials": {}}
        with self.assertRaisesRegex(BootstrapContractError, "NEGATIVE_PROBE_ALLOWED"):
            worker.assume_customer(sts, self.binding, "PLAN", self.external_id,
                                   session_factory=Mock(), expires_at=self.expiry, now=self.now)
        sts.assume_role.side_effect = FakeAwsError("Throttling")
        with self.assertRaisesRegex(BootstrapContractError, "NEGATIVE_PROBE_UNVERIFIED"):
            worker.assume_customer(sts, self.binding, "PLAN", self.external_id,
                                   session_factory=Mock(), expires_at=self.expiry, now=self.now)

    def test_versioned_artifact_requires_hash_and_encryption(self):
        s3 = Mock()
        store = worker.ImmutableArtifacts(s3, "private", "arn:aws:kms:ap-south-1:900000000000:key/uuid",
                                          "900000000000")
        s3.put_object.return_value = {"VersionId": "v1", "ServerSideEncryption": "aws:kms",
                                      "SSEKMSKeyId": store.key}
        self.assertEqual(store.put("exact", self.raw), "v1")
        self.assertEqual(s3.put_object.call_args.kwargs["IfNoneMatch"], "*")
        def response():
            return s3.put_object.return_value | {"Body": BytesIO(self.raw), "ContentLength": len(self.raw),
                                                  "Metadata": {"sha256": worker.sha(self.raw)}}
        s3.get_object.return_value = response()
        self.assertEqual(store.get("exact", "v1", worker.sha(self.raw)), self.raw)
        s3.get_object.return_value = response()
        with self.assertRaisesRegex(BootstrapContractError, "ARTIFACT_DIGEST_MISMATCH"):
            store.get("exact", "v1", "a" * 64)
        s3.get_object.return_value = response() | {"ServerSideEncryption": "AES256"}
        with self.assertRaisesRegex(BootstrapContractError, "ARTIFACT_ENCRYPTION_MISMATCH"):
            store.get("exact", "v1", worker.sha(self.raw))

    def test_previous_even_deleted_state_is_rejected(self):
        s3 = Mock()
        store = worker.ImmutableArtifacts(s3, "private", "arn:aws:kms:ap-south-1:900000000000:key/uuid",
                                          "900000000000")
        s3.get_paginator.return_value.paginate.return_value = [
            {"DeleteMarkers": [{"Key": self.binding.state_key, "IsLatest": True}]},
        ]
        with self.assertRaisesRegex(BootstrapContractError, "STATE_ALREADY_EXISTS"):
            store.require_fresh_state(self.binding)

    def test_plan_never_applies(self):
        options = dict(principals=self.principals, external_id=self.external_id, kms_key_arn=self.kms,
                       platform=self.session, customer=self.session, artifacts=self.artifacts, attempt_id=self.attempt,
                       expiry=self.expiry, executable="/not-real", lockfile="unused", now=lambda: self.now,
                       module_class=self.module_class)
        with patch.object(worker, "verify_plan_grant", return_value=self.grant), \
                patch.object(worker, "get_policy_record", side_effect=lambda _, arn: self.managed[arn]):
            result = worker.execute_plan(self.binding, self.request, {}, **options)
        self.module.execute.assert_not_called()
        self.assertEqual(result["certificateSha256"], self.certificate.identity)
        self.assertEqual(result["certificate"]["resource_count"], 8)
        self.artifacts.put.assert_called_once_with(worker.plan_artifact_key(self.binding, self.attempt), self.raw)

    def apply(self, **changes):
        options = dict(principals=self.principals, external_id=self.external_id, kms_key_arn=self.kms,
                       platform=self.session, customer=self.session, artifacts=self.artifacts,
                       plan_attempt_id=self.attempt, certificate=self.certificate, approved_by="pa",
                       requester="ce", plan_actor="ce", executor="ce", managed_documents=self.managed,
                       executable="/not-real", lockfile="unused", now=lambda: self.now,
                       module_class=self.module_class)
        with patch.object(worker, "verify_apply_grant", return_value=self.grant), \
                patch.object(worker, "verify_roles", return_value=[{"roleArn": "synthetic"}]):
            return worker.execute_apply(self.binding, self.request, {}, **(options | changes))

    def test_apply_only_exact_certified_binary(self):
        self.artifacts.verify_state.return_value = {"sha256": "a" * 64, "version": "state-version"}
        result = self.apply()
        self.module.create_plan.assert_not_called()
        self.module.execute.assert_called_once_with(self.raw)
        self.assertEqual(result["outcome"], "VERIFY_REQUIRED")
        self.artifacts.get.assert_called_once_with(worker.plan_artifact_key(self.binding, self.attempt),
                                                   "version-1", worker.sha(self.raw))
        self.artifacts.verify_state.assert_called_once()

    def test_apply_fails_before_terraform_on_approver_and_policy_drift(self):
        for changed in ({"approved_by": "ce"}, {"managed_documents": {}},
                        {"certificate": replace(self.certificate, plan_sha256="b" * 64)}):
            with self.subTest(changed=changed.keys()), self.assertRaises(BootstrapContractError):
                self.apply(**changed)
        self.module.execute.assert_not_called()
        self.module.create_plan.assert_not_called()

    def test_apply_fails_on_binary_json_drift_or_expired_execution_window(self):
        self.module.decode.return_value = deepcopy(self.plan) | {"format_version": "1.1"}
        with self.assertRaisesRegex(BootstrapContractError, "PLAN_JSON_DIGEST_MISMATCH"):
            self.apply()
        self.module.decode.return_value = self.plan
        self.grant["expiresAt"] = (self.now + timedelta(minutes=2)).isoformat()
        with self.assertRaisesRegex(BootstrapContractError, "INSUFFICIENT_EXECUTION_WINDOW"):
            self.apply()
        self.module.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
