"""Provision the dedicated DEV validator publishing role using the existing AWS profile."""
import argparse
import json

import boto3
from botocore.exceptions import ClientError

import release_common as common

ACCOUNT = "905418045935"
REGION = "ap-south-1"
ISSUER = "token.actions.githubusercontent.com"
AUDIENCE = "sts.amazonaws.com"
SUBJECT = "repo:shankamal@32197732/Navigan@1358289391:ref:refs/heads/main"
ROLE = "navigan-dev-validator-gha"
POLICY_NAME = "PublishDevValidator"
REPOSITORY = "navigan/dev-migration-validator"


def trust_policy(provider):
    return {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow", "Principal": {"Federated": provider},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {"StringEquals": {
                f"{ISSUER}:aud": AUDIENCE, f"{ISSUER}:sub": SUBJECT,
            }},
        }],
    }


def build_policy(bucket):
    bucket_arn = f"arn:aws:s3:::{bucket}"
    registry = f"{bucket_arn}/registry/validation-worker/*"
    locks = f"{bucket_arn}/build-locks/validation-worker/*"
    releases = f"{bucket_arn}/releases/validation-worker/*"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
            {"Effect": "Allow", "Action": [
                "ecr:DescribeRepositories", "ecr:DescribeImages", "ecr:BatchGetImage",
                "ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload",
                "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
            ], "Resource": f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/{REPOSITORY}"},
            {"Effect": "Allow", "Action": [
                "s3:GetBucketLocation", "s3:GetBucketVersioning", "s3:GetBucketPublicAccessBlock",
            ], "Resource": bucket_arn},
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": bucket_arn,
             "Condition": {"StringLike": {"s3:prefix": "registry/validation-worker/*"}}},
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": registry},
            {"Effect": "Allow", "Action": "s3:PutObject", "Resource": [registry, locks, releases]},
            {"Effect": "Allow", "Action": "s3:DeleteObjectVersion", "Resource": locks},
        ],
    }


def provision(session, bucket):
    common.verify_registry(session, bucket, ACCOUNT, REGION)
    ecr = session.client("ecr")
    repository = ecr.describe_repositories(repositoryNames=[REPOSITORY])["repositories"][0]
    common.require(repository["repositoryUri"] == f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{REPOSITORY}"
                   and repository["imageTagMutability"] == "IMMUTABLE", "Unexpected DEV validator repository.")

    iam = session.client("iam")
    provider_arn = f"arn:aws:iam::{ACCOUNT}:oidc-provider/{ISSUER}"
    try:
        provider = iam.get_open_id_connect_provider(OpenIDConnectProviderArn=provider_arn)
    except ClientError as error:
        if error.response["Error"]["Code"] != "NoSuchEntity":
            raise
        provider = None
    if provider is None:
        created = iam.create_open_id_connect_provider(Url=f"https://{ISSUER}", ClientIDList=[AUDIENCE])
        common.require(created["OpenIDConnectProviderArn"] == provider_arn, "Unexpected OIDC provider.")
    else:
        common.require(AUDIENCE in provider.get("ClientIDList", []), "Existing GitHub provider lacks the STS audience.")

    trust = trust_policy(provider_arn)
    policy = build_policy(bucket)
    try:
        role = iam.get_role(RoleName=ROLE)["Role"]
    except ClientError as error:
        if error.response["Error"]["Code"] != "NoSuchEntity":
            raise
        iam.create_role(
            RoleName=ROLE, AssumeRolePolicyDocument=json.dumps(trust),
            Description="Publishes the Navigan DEV validator image and its private build records",
            Tags=[{"Key": "NaviganPurpose", "Value": "dev-validator-build"}],
        )
        iam.get_waiter("role_exists").wait(RoleName=ROLE)
        role = iam.get_role(RoleName=ROLE)["Role"]
    common.require(role["Arn"] == f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
                   and role["AssumeRolePolicyDocument"] == trust
                   and {"Key": "NaviganPurpose", "Value": "dev-validator-build"} in role.get("Tags", []),
                   "Existing role ownership or trust differs.")
    inline = common.pages(iam, "list_role_policies", "PolicyNames", RoleName=ROLE)
    managed = common.pages(iam, "list_attached_role_policies", "AttachedPolicies", RoleName=ROLE)
    common.require(not managed and set(inline) <= {POLICY_NAME}, "Existing role has unexpected policies.")
    if not inline:
        iam.put_role_policy(RoleName=ROLE, PolicyName=POLICY_NAME, PolicyDocument=json.dumps(policy))
    existing = iam.get_role_policy(RoleName=ROLE, PolicyName=POLICY_NAME)["PolicyDocument"]
    common.require(existing == policy, "Validator policy readback differs from the reviewed policy.")
    return {"roleArn": role["Arn"], "artifactBucket": bucket, "trustSubject": SUBJECT}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Existing private DEV validator build config")
    parser.add_argument("--profile", default="navigan")
    args = parser.parse_args()
    config = common.read(args.config)
    common.require(config["account"] == ACCOUNT and config["region"] == REGION, "Unexpected DEV build config.")
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    print(json.dumps(provision(session, config["artifactBucket"]), indent=2))


if __name__ == "__main__":
    main()
