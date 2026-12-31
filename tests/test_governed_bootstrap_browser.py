import unittest
from unittest.mock import Mock
import json
from urllib.parse import unquote

import test_governed_bootstrap_contract as fixture
from navigan.modules.environment_management.bootstrap_browser import authorization_response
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
        self.s3.generate_presigned_url.return_value = "https://example.invalid/versioned-template"

    def render(self, **changes):
        kwargs = dict(binding=self.binding, phase="PLAN", template=self.template,
                      expected_digest=digest(self.template), bucket="private-templates",
                      bucket_owner="900000000000", kms_key_arn=self.kms)
        return authorization_response(self.s3, **(kwargs | changes))

    def test_browser_launch_uses_exact_version_and_owner(self):
        r = self.render()
        self.assertIn("cloudformation/home?region=ap-south-1", r["launchUrl"])
        self.assertIn("https://example.invalid/versioned-template", unquote(r["launchUrl"]))
        self.assertEqual(json.loads(r["template"]), self.template)
        self.assertEqual(self.s3.put_object.call_args.kwargs["ExpectedBucketOwner"], "900000000000")
        self.assertEqual(self.s3.put_object.call_args.kwargs["IfNoneMatch"], "*")
        self.assertEqual(self.s3.generate_presigned_url.call_args.kwargs["Params"]["VersionId"], "version-1")

    def test_long_url_or_failed_write_returns_template_only(self):
        self.s3.generate_presigned_url.return_value = "https://example.invalid/" + "x"*1024
        self.assertNotIn("launchUrl", self.render())
        self.s3.put_object.side_effect = RuntimeError("private AWS error")
        r = self.render()
        self.assertNotIn("launchUrl", r)
        self.assertEqual(json.loads(r["template"]), self.template)

    def test_wrong_phase_or_digest_rejected(self):
        for changes in ({"phase": "APPLY"}, {"expected_digest": "0"*64}, {"bucket_owner": self.binding.account_id}):
            with self.subTest(changes=changes), self.assertRaises(BootstrapContractError):
                self.render(**changes)
        self.s3.put_object.assert_not_called()
