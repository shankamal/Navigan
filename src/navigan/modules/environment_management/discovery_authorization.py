"""Browser-only customer authorization; never create roles in customer accounts."""
import json
import os
import re
import uuid
from urllib.parse import urlencode

from botocore.config import Config

LINK_SECONDS = 600

# Keep in sync with the discovery policy in aws-customer-v1.1.9.
READ_STATEMENTS = (
    ("ReadAccountPlanForNodeEligibility", ["freetier:GetAccountPlanState"]),
    ("ReadNetworkInventory", [
        "ec2:DescribeAvailabilityZones", "ec2:DescribeVpcs", "ec2:DescribeSubnets",
        "ec2:DescribeRouteTables", "ec2:DescribeSecurityGroups", "ec2:DescribeVpcEndpoints",
        "ec2:DescribeNatGateways", "ec2:GetEbsEncryptionByDefault",
        "ec2:DescribeInstanceTypeOfferings", "ec2:DescribeInstanceTypes",
    ]),
    ("ReadEksAndRegistryInventory", ["eks:ListClusters", "eks:DescribeClusterVersions", "ecr:DescribeRepositories"]),
    ("VerifyIamRoles", ["iam:ListRoles", "iam:GetRole", "iam:ListAttachedRolePolicies"]),
    ("VerifyEncryptionKeys", ["kms:ListAliases", "kms:DescribeKey", "kms:GetKeyPolicy"]),
    ("ReadServiceQuotas", ["servicequotas:ListServiceQuotas"]),
    ("ReadIdentity", ["sts:GetCallerIdentity"]),
)


def authorization(aws, row, principal, external_id):
    """Generate only the existing exact discovery grant, scoped to a pending registration.

    A private short-lived S3 URL enables Quick Create. If publishing fails,
    the identical template remains available for browser-only console upload.
    Neither the template nor its URL belongs in registration history or logs.
    """
    customer, connection, account, region = (
        row["customer_id"], row["connection_id"], row["account_id"], row["default_region"]
    )
    if (row["status"] != "PENDING"
            or not re.fullmatch(r"CUS-[A-Za-z0-9-]{1,46}", customer)
            or not re.fullmatch(r"CAC-[a-f0-9]{32}", connection)
            or not re.fullmatch(r"[0-9]{12}", account)
            or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", region)
            or not re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+", principal)
            or row["discovery_role_arn"] != f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"):
        return None
    statements = [
        {"Sid": sid, "Effect": "Allow", "Action": actions, "Resource": "*",
         **({"Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}}}
            if sid == "ReadAccountPlanForNodeEligibility" else {})}
        for sid, actions in READ_STATEMENTS
    ]
    template = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": f"Navigan read-only discovery authorization for AWS account {account} in {region}. No workload resources.",
        "Conditions": {
            "ExpectedCustomerAccountAndRegion": {"Fn::And": [
                {"Fn::Equals": [{"Ref": "AWS::AccountId"}, account]},
                {"Fn::Equals": [{"Ref": "AWS::Region"}, region]},
            ]}
        },
        "Resources": {
            "NaviganDiscoveryRole": {
                "Type": "AWS::IAM::Role",
                "Condition": "ExpectedCustomerAccountAndRegion",
                "Properties": {
                    "RoleName": "NaviganDiscoveryRole",
                    "AssumeRolePolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [{
                            "Sid": "AssumeTenantDiscoveryRole", "Effect": "Allow",
                            "Principal": {"AWS": principal}, "Action": "sts:AssumeRole",
                            "Condition": {"StringEquals": {"sts:ExternalId": external_id}},
                        }],
                    },
                    "Policies": [{
                        "PolicyName": "NaviganReadOnlyDiscovery",
                        "PolicyDocument": {"Version": "2012-10-17", "Statement": statements},
                    }],
                    "Tags": [
                        {"Key": "ManagedBy", "Value": "Navigan"},
                        {"Key": "Purpose", "Value": "ReadOnlyDiscovery"},
                        {"Key": "NaviganCustomerId", "Value": customer},
                    ],
                },
            }
        },
    }
    stack_name = f"NaviganDiscovery-{connection[4:]}"
    result = {"template": json.dumps(template, indent=2) + "\n", "stackName": stack_name}
    bucket = os.environ.get("NAVIGAN_DISCOVERY_AUTHORIZATION_BUCKET")
    if not bucket:
        return result
    try:
        s3 = aws.client("s3", config=Config(signature_version="s3v4", connect_timeout=2,
                                             read_timeout=3, retries={"total_max_attempts": 1}))
        key = f"discovery/{customer}/{connection}/{uuid.uuid4().hex}.json"
        s3.put_object(Bucket=bucket, Key=key, Body=result["template"].encode(),
                      ContentType="application/json", ServerSideEncryption="AES256",
                      CacheControl="no-store", ExpectedBucketOwner=principal.split(":")[4])
        signed_url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key},
                                                ExpiresIn=LINK_SECONDS)
        # CloudFormation Quick Create accepts template URLs of at most 1024
        # characters. Temporary STS tokens can exceed that limit.
        if len(signed_url) > 1024:
            return result
        result["launchUrl"] = (
            f"https://{region}.console.aws.amazon.com/cloudformation/home?region={region}"
            "#/stacks/quickcreate?" + urlencode({"templateURL": signed_url, "stackName": stack_name})
        )
        result["expiresInSeconds"] = LINK_SECONDS
    except Exception:
        # Do not expose AWS errors, credentials, the template or the signed URL.
        # Registration remains PENDING and the administrator can upload locally.
        pass
    return result
