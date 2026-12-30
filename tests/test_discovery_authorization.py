import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock

import pytest

from navigan.modules.environment_management.discovery_authorization import authorization
from navigan.modules.environment_management.cloud_connections import CloudConnections

PRINCIPAL = "arn:aws:iam::111111111111:role/EnvironmentFunctionRole"
ROW = {
    "customer_id": "CUS-test", "connection_id": "CAC-" + "a" * 32,
    "account_id": "123456789012", "default_region": "ap-south-1",
    "status": "PENDING", "discovery_role_arn": "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
    "verified_at": None,
}
EXTERNAL = "private-fixture-discovery-id"


def test_template_only_grants_exact_discovery_policy(monkeypatch):
    monkeypatch.delenv("NAVIGAN_DISCOVERY_AUTHORIZATION_BUCKET", raising=False)
    aws = MagicMock()
    result = authorization(aws, ROW, PRINCIPAL, EXTERNAL)
    assert "launchUrl" not in result
    aws.client.assert_not_called()
    template = json.loads(result["template"])
    assert set(template["Resources"]) == {"NaviganDiscoveryRole"}
    resource = template["Resources"]["NaviganDiscoveryRole"]
    assert resource["Type"] == "AWS::IAM::Role"
    assert resource["Condition"] == "ExpectedCustomerAccountAndRegion"
    assert template["Conditions"][resource["Condition"]]["Fn::And"] == [
        {"Fn::Equals": [{"Ref": "AWS::AccountId"}, ROW["account_id"]]},
        {"Fn::Equals": [{"Ref": "AWS::Region"}, ROW["default_region"]]},
    ]
    properties = resource["Properties"]
    assert properties["RoleName"] == "NaviganDiscoveryRole"
    assert properties["AssumeRolePolicyDocument"]["Statement"] == [{
        "Sid": "AssumeTenantDiscoveryRole", "Effect": "Allow", "Principal": {"AWS": PRINCIPAL},
        "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"sts:ExternalId": EXTERNAL}},
    }]
    statements = properties["Policies"][0]["PolicyDocument"]["Statement"]
    # Exact action parity with the approved Terraform discovery template.
    tf = (Path(__file__).resolve().parents[1] / "infrastructure/bootstrap/aws-customer-v1.1.9/main.tf").read_text()
    import re
    approved = tf.split('data "aws_iam_policy_document" "discovery" {', 1)[1].split('resource "aws_iam_role_policy" "discovery"', 1)[0]
    assert {a for s in statements for a in s["Action"]} == set(re.findall(r'"([a-z0-9]+:[A-Za-z]+)"', approved)) - {"aws:RequestedRegion"}
    assert statements[0]["Condition"] == {"StringEquals": {"aws:RequestedRegion": "us-east-1"}}
    assert all(s["Effect"] == "Allow" and s["Resource"] == "*" for s in statements)


def test_private_link_scoped_short_lived_and_no_external_id_in_url(monkeypatch):
    monkeypatch.setenv("NAVIGAN_DISCOVERY_AUTHORIZATION_BUCKET", "private-bucket")
    aws = MagicMock()
    s3 = aws.client.return_value
    signed = "https://private-bucket.s3.amazonaws.com/discovery/file.json?X-Amz-Signature=fixture&X-Amz-Expires=600"
    s3.generate_presigned_url.return_value = signed
    result = authorization(aws, ROW, PRINCIPAL, EXTERNAL)
    kwargs = s3.put_object.call_args.kwargs
    assert kwargs["Key"].startswith(f"discovery/{ROW['customer_id']}/{ROW['connection_id']}/")
    assert kwargs["ServerSideEncryption"] == "AES256"
    assert kwargs["ExpectedBucketOwner"] == "111111111111"
    assert kwargs["CacheControl"] == "no-store"
    assert kwargs["Body"].decode() == result["template"]
    s3.generate_presigned_url.assert_called_once_with("get_object", Params={"Bucket": "private-bucket", "Key": kwargs["Key"]}, ExpiresIn=600)
    assert result["expiresInSeconds"] == 600
    url = urlparse(result["launchUrl"])
    assert url.hostname == "ap-south-1.console.aws.amazon.com"
    assert parse_qs(url.fragment.split("?", 1)[1]) == {"templateURL": [signed], "stackName": [result["stackName"]]}
    assert EXTERNAL not in result["launchUrl"]


@pytest.mark.parametrize("failure", ["put", "long-url"])
def test_browser_upload_survives_link_failure(monkeypatch, failure):
    monkeypatch.setenv("NAVIGAN_DISCOVERY_AUTHORIZATION_BUCKET", "private-bucket")
    aws = MagicMock()
    if failure == "put":
        aws.client.return_value.put_object.side_effect = RuntimeError("private-error")
    else:
        aws.client.return_value.generate_presigned_url.return_value = "https://example.com/" + "x" * 1024
    result = authorization(aws, ROW, PRINCIPAL, EXTERNAL)
    assert "launchUrl" not in result and "private-error" not in str(result)
    assert EXTERNAL in result["template"]


@pytest.mark.parametrize("update", [{"status": "VERIFIED"}, {"customer_id": "CUS-../other"},
                                       {"discovery_role_arn": "arn:aws:iam::000000000000:role/NaviganDiscoveryRole"}])
def test_no_template_for_unbound_or_verified_row(update):
    aws = MagicMock()
    assert authorization(aws, {**ROW, **update}, PRINCIPAL, EXTERNAL) is None
    aws.client.assert_not_called()


def test_setup_response_only_not_public_register_data(monkeypatch):
    monkeypatch.setenv("NAVIGAN_DISCOVERY_PRINCIPAL_ARN", PRINCIPAL)
    monkeypatch.delenv("NAVIGAN_DISCOVERY_AUTHORIZATION_BUCKET", raising=False)
    service = CloudConnections(MagicMock(), aws=MagicMock())
    result = service._setup(ROW, EXTERNAL)
    assert "authorization" in result["setup"]
    assert EXTERNAL not in json.dumps(service.public(ROW))


def test_bucket_security_and_environment_scope():
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("generator", root / "scripts/generate-sam-contract.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    resources = generator.load_template(root / "infrastructure/modules/environment-management/template.yaml")["Resources"]
    bucket = resources["DiscoveryAuthorizationBucket"]["Properties"]
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    assert bucket["OwnershipControls"]["Rules"] == [{"ObjectOwnership": "BucketOwnerEnforced"}]
    assert bucket["LifecycleConfiguration"]["Rules"][0]["ExpirationInDays"] == 1
    assert bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"
    assert resources["DiscoveryAuthorizationBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"][0]["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
    function = resources["EnvironmentFunction"]["Properties"]
    assert function["Environment"]["Variables"]["NAVIGAN_DISCOVERY_AUTHORIZATION_BUCKET"] == {"Ref": "DiscoveryAuthorizationBucket"}
    s3 = [s for p in function["Policies"] if isinstance(p, dict) for s in p["Statement"] if "s3:PutObject" in s["Action"]]
    assert s3 == [{"Action": ["s3:PutObject", "s3:GetObject"], "Effect": "Allow", "Resource": {"Fn::Sub": "${DiscoveryAuthorizationBucket.Arn}/discovery/*"}}]
