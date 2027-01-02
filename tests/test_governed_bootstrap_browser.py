import unittest
from unittest.mock import Mock
from io import BytesIO
from botocore.exceptions import ClientError
import json
from urllib.parse import parse_qs, urlencode, urlsplit

import boto3

import test_governed_bootstrap_contract as fixture
from navigan.modules.environment_management.bootstrap_browser import authorization_response
from navigan.modules.environment_management.bootstrap_control import PlatformArtifacts
from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError, digest


class BrowserTests(unittest.TestCase):
    def setUp(self):
        base = fixture.GovernedBootstrapContractTests()
        base.setUp()
        self.binding, self.template = base.binding, base.template()
        self.s3 = Mock()
        self.kms = "arn:aws:kms:ap-south-1:900000000000:key/uuid"
        self.s3.put_object.return_value = {"VersionId": "version-1", "ServerSideEncryption": "aws:kms",
                                          "SSEKMSKeyId": self.kms}
        self.s3.generate_presigned_url.side_effect = self.sign

    @staticmethod
    def sign(operation, *, Params, ExpiresIn, length=None):
        query = urlencode({"versionId": Params["VersionId"], "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
                           "X-Amz-Credential": "test", "X-Amz-Date": "20270102T000000Z",
                           "X-Amz-Expires": ExpiresIn, "X-Amz-SignedHeaders": "host",
                           "X-Amz-Signature": "a"*64, "X-Amz-Security-Token": "a+/="})
        url = f"https://{Params['Bucket']}.s3.ap-south-1.amazonaws.com/{Params['Key']}?{query}"
        return url.ljust(length, "t") if length else url

    @staticmethod
    def inner(result):
        return parse_qs(urlsplit(result["launchUrl"]).fragment.split("?", 1)[1])["templateURL"][0]

    def render(self, **changes):
        kwargs = dict(binding=self.binding, phase="PLAN", template=self.template,
                      expected_digest=digest(self.template), bucket="private-templates",
                      bucket_owner="900000000000", kms_key_arn=self.kms)
        return authorization_response(self.s3, **(kwargs | changes))

    def test_browser_launch_uses_exact_version_and_owner(self):
        r = self.render()
        self.assertIn("cloudformation/home?region=ap-south-1", r["launchUrl"])
        self.assertEqual(r["launchStatus"], "READY")
        self.assertEqual(self.inner(r), self.sign(*self.s3.generate_presigned_url.call_args.args,
                                                  **self.s3.generate_presigned_url.call_args.kwargs))
        self.assertEqual(json.loads(r["template"]), self.template)
        self.assertEqual(self.s3.put_object.call_args.kwargs["ExpectedBucketOwner"], "900000000000")
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfNoneMatch"], "*")
        self.assertEqual(self.s3.generate_presigned_url.call_args.kwargs["Params"]["VersionId"], "version-1")

    def test_long_url_or_failed_write_returns_template_only(self):
        self.s3.generate_presigned_url.side_effect = lambda *a, **kw: self.sign(*a, **kw, length=1025)
        self.assertNotIn("launchUrl", self.render())
        self.s3.put_object.side_effect = RuntimeError("private AWS error")
        r = self.render()
        self.assertNotIn("launchUrl", r)
        self.assertEqual(r["launchStatus"], "PUBLISH_FAILED")
        self.assertNotIn("private", json.dumps(r))
        self.assertEqual(json.loads(r["template"]), self.template)

    def retry(self, **overrides):
        self.s3.put_object.side_effect = ClientError(
            {"Error": {"Code": "PreconditionFailed", "Message": "private"}}, "PutObject"
        )
        body = (json.dumps(self.template, indent=2) + "\n").encode()
        obj = {**self.s3.put_object.return_value, "Body": BytesIO(body), "ContentLength": len(body),
               "Metadata": {"template-sha256": digest(self.template)}, **overrides}
        self.s3.get_object.return_value = obj
        result = self.render()
        self.assertTrue(obj["Body"].closed)
        return result

    def test_refresh_signs_verified_existing_version_without_overwrite(self):
        r = self.retry(VersionId="stored-version")
        self.assertIn("#/stacks/create/review?", r["launchUrl"])
        self.assertEqual(r["expiresInSeconds"], 600)
        target = self.s3.get_object.call_args.kwargs
        for key in ("Bucket", "Key", "ExpectedBucketOwner"):
            self.assertEqual(target[key], self.s3.put_object.call_args.kwargs[key])
        self.assertEqual(self.s3.generate_presigned_url.call_args.kwargs["Params"]["VersionId"], "stored-version")
        self.s3.put_object.assert_called_once()

    def test_existing_object_must_be_exact_and_encrypted_before_resigning(self):
        for change in ({"VersionId": "null"}, {"ServerSideEncryption": "AES256"},
                       {"SSEKMSKeyId": "wrong-key"}, {"Metadata": {}}, {"ContentLength": 2000000},
                       {"Body": BytesIO(b"wrong")}, {"Body": BytesIO(b"")}):
            with self.subTest(change=change):
                r = self.retry(**change)
                self.assertNotIn("launchUrl", r)
                self.assertEqual(r["launchStatus"], "VERIFICATION_FAILED")
                self.assertEqual(json.loads(r["template"]), self.template)
                self.s3.generate_presigned_url.assert_not_called()

    def test_denied_publish_is_not_treated_as_a_reusable_version(self):
        self.s3.put_object.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject")
        self.assertNotIn("launchUrl", self.render())
        self.s3.get_object.assert_not_called()
        self.s3.generate_presigned_url.assert_not_called()

    def test_dedicated_plan_preserves_encoded_version_and_bounds_extended_urls(self):
        for n, outcome in ((1024, "READY"), (1025, "EXTENDED_URL"), (5120, "EXTENDED_URL"), (5121, "URL_TOO_LONG")):
            with self.subTest(size=n):
                version = "v+/=abc"
                self.s3.put_object.return_value["VersionId"] = version
                self.s3.generate_presigned_url.side_effect = lambda *a, **kw: self.sign(*a, **kw, length=n)
                result = self.render(dedicated_plan=True)
                self.assertEqual(result["launchStatus"], outcome)
                if outcome == "URL_TOO_LONG":
                    self.assertNotIn("launchUrl", result)
                    self.assertNotIn("expiresInSeconds", result)
                else:
                    inner = self.inner(result)
                    self.assertEqual(len(inner), n)
                    self.assertEqual(parse_qs(urlsplit(inner).query)["versionId"], [version])
                    self.assertEqual(result["expiresInSeconds"], 600)

    def test_apply_extended_url_is_dedicated_only_with_exact_target(self):
        resources = {"ApplyRole": {"Type": "AWS::IAM::Role", "Condition": "ExpectedAccountAndRegion",
                     "Properties": {"RoleName": self.binding.role_arn("APPLY").split("/")[-1]}},
                     "NodeBoundary": {"Type": "AWS::IAM::ManagedPolicy"}}
        template = {"Resources": resources}

        def render(**changes):
            return self.render(phase="APPLY", template=template, expected_digest=digest(template), **changes)

        for size, outcome in ((1024, "READY"), (1025, "EXTENDED_URL"), (5120, "EXTENDED_URL"), (5121, "URL_TOO_LONG")):
            self.s3.generate_presigned_url.side_effect = lambda *a, **kw: self.sign(*a, **kw, length=size)
            result = render(dedicated_resources=["EKS_NODE_ROLE"])
            self.assertEqual(result["launchStatus"], outcome)
            if outcome == "URL_TOO_LONG":
                self.assertNotIn("launchUrl", result)
            else:
                self.assertIn("/apply/" + digest(template) + ".json", self.inner(result))
                self.assertEqual(len(self.inner(result)), size)
                self.assertEqual(result["stackName"], self.binding.role_arn("APPLY").split("/")[-1])
        self.s3.generate_presigned_url.side_effect = lambda *a, **kw: self.sign(*a, **kw, length=1600).replace(
            "/apply/", "/plan/")
        self.assertEqual(render(dedicated_resources=["EKS_NODE_ROLE"])["launchStatus"], "SIGNING_FAILED")
        resources["ProvisioningBoundary"] = {"Type": "AWS::IAM::ManagedPolicy"}
        self.s3.generate_presigned_url.side_effect = lambda *a, **kw: self.sign(*a, **kw, length=1600)
        self.assertEqual(render()["launchStatus"], "URL_TOO_LONG")
        with self.assertRaisesRegex(BootstrapContractError, "GRANT_RESOURCE_SCOPE_MISMATCH"):
            render(dedicated_resources=["EKS_NODE_ROLE"])

    def test_regional_sdk_presign_with_synthetic_session_and_no_network(self):
        session = boto3.Session(aws_access_key_id="A"*20, aws_secret_access_key="b"*40,
                                aws_session_token="c"*900, region_name="ap-south-1")
        storage = PlatformArtifacts(session, {"kms": self.kms, "owner": "900000000000", "bucket": "private-templates"})
        self.s3.generate_presigned_url.side_effect = storage.s3.generate_presigned_url
        result = self.render(dedicated_plan=True)
        self.assertEqual(result["launchStatus"], "EXTENDED_URL")
        inner = urlsplit(self.inner(result))
        self.assertEqual(inner.hostname, "private-templates.s3.ap-south-1.amazonaws.com")
        self.assertEqual(parse_qs(inner.query)["versionId"], ["version-1"])

    def test_refuse_wrong_signed_target_or_signer_error_without_disclosing_details(self):
        for bad in (lambda s: s.replace("version-1", "other"), lambda s: s + "&versionId=other",
                    lambda s: s.replace("https:", "http:"), lambda s: s.replace("private-templates", "other"),
                    lambda s: s.replace("/plan/", "/apply/"), lambda s: s.replace("Expires=600", "Expires=900"),
                    lambda s: s + "#private", lambda s: "private"):
            self.s3.generate_presigned_url.side_effect = lambda *a, **kw: bad(self.sign(*a, **kw))
            self.assert_no_link("SIGNING_FAILED")
        self.s3.generate_presigned_url.side_effect = RuntimeError("private signer error")
        self.assert_no_link("SIGNING_FAILED")

    def test_retry_read_denied_is_not_a_new_grant_or_a_signing_failure(self):
        self.s3.put_object.side_effect = ClientError({"Error": {"Code": "412"}}, "PutObject")
        self.s3.get_object.side_effect = RuntimeError("private read error")
        self.assert_no_link("VERIFICATION_FAILED")
        self.s3.generate_presigned_url.assert_not_called()

    def assert_no_link(self, reason):
        result = self.render(dedicated_plan=True)
        self.assertEqual(result["launchStatus"], reason)
        self.assertNotIn("launchUrl", result)
        self.assertNotIn("expiresInSeconds", result)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(json.loads(result["template"]), self.template)

    def test_wrong_phase_or_digest_rejected(self):
        for changes in ({"phase": "APPLY"}, {"expected_digest": "0"*64}, {"bucket_owner": self.binding.account_id}):
            with self.subTest(changes=changes), self.assertRaises(BootstrapContractError):
                self.render(**changes)
        self.s3.put_object.assert_not_called()
