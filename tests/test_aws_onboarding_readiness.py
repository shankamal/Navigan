import json
from unittest.mock import MagicMock

import pytest

from navigan.modules.environment_management.discovery import discover_aws, _discover_service_quotas
from navigan.modules.environment_management.onboarding_readiness import (
    assess_onboarding,
    verify_discovery_identity,
    SERVICE_LINKED_ROLES,
    FARGATE_ROLE_NAMES,
)
from navigan.shared.errors import ApiError

ACCOUNT = "123456789012"
TENANT = "CUS-test"
PREFIX = f"arn:aws:iam::{ACCOUNT}:role/"
ROLE = PREFIX + "NaviganDiscoveryRole"
SESSION = f"navigan-{TENANT}"
IDENTITY = {"Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/NaviganDiscoveryRole/{SESSION}"}
FETCHED = "2026-12-27T09:00:00+00:00"


def request():
    return {
        "customerId": TENANT,
        "accountId": ACCOUNT,
        "roleArn": ROLE,
        "externalId": "sensitive-external-id",
        "regions": ["ap-south-1"],
    }


def quota(value):
    return {"serviceCode": "fargate", "quotaName": "Fargate On-Demand vCPU resource count", "value": value}


def region(name="ap-south-1", quotas=None):
    return {
        "region": name,
        "serviceQuotas": [] if quotas is None else quotas,
        "kmsKeys": [{"eligibility": "READY"}],
        "vpcs": [{"vpcId": "vpc-test"}],
        "subnets": [],
    }


def snapshot(regions):
    return {
        "account": {"accountId": ACCOUNT, "principalArn": IDENTITY["Arn"]},
        "roleArn": ROLE,
        "fetchedAt": FETCHED,
        "regions": regions,
        "iamRoles": [{"roleType": "NODE", "eligibility": "READY", "roleArn": PREFIX + "Node"}],
        "provisioningSecrets": [{"arn": "sensitive-secret-arn"}],
    }


def plan_session(account=ACCOUNT, kind="FREE", status="ACTIVE"):
    session = MagicMock()
    session.client.return_value.get_account_plan_state.return_value = {
        "accountId": account,
        "accountPlanType": kind,
        "accountPlanStatus": status,
        "accountPlanRemainingCredits": {"amount": 70},
    }
    return session


def findings(report):
    return {
        (check["code"], check.get("region")) + ((check["vpcId"],) if "vpcId" in check else ()): check
        for check in report["checks"]
    }


def test_aggregates_account_and_independent_region_findings_without_codebuild_dependency():
    report = assess_onboarding(
        snapshot(
            [
                region(quotas=[quota(0), {"serviceCode": "ec2", "value": 10}]),
                region("us-east-1", [quota(8), {"serviceCode": "codebuild", "value": 0}]),
            ]
        ),
        [
            {"Arn": PREFIX + SERVICE_LINKED_ROLES["EKS"]},
            *[{"Arn": PREFIX + name + "-us-east-1"} for name in FARGATE_ROLE_NAMES],
        ],
        plan_session(status="EXPIRED"),
        TENANT,
    )
    checks = findings(report)
    assert report["status"] == "BLOCKED"
    assert report["customerId"] == TENANT and report["accountId"] == ACCOUNT
    assert report["roleArn"] == ROLE and report["fetchedAt"] == FETCHED
    assert checks["ACCOUNT_PLAN", None]["status"] == "BLOCKED"
    assert checks["FARGATE_ON_DEMAND_QUOTA", "ap-south-1"]["status"] == "BLOCKED"
    assert checks["FARGATE_ON_DEMAND_QUOTA", "us-east-1"]["status"] == "OBSERVED"
    assert checks["EKS_QUOTA_INVENTORY", "ap-south-1"]["status"] == "UNKNOWN"
    assert checks["EC2_QUOTA_INVENTORY", "ap-south-1"]["status"] == "OBSERVED"
    assert checks["FARGATE_ROLE_INVENTORY", "us-east-1"]["status"] == "OBSERVED"
    assert checks["SERVICE_LINKED_ROLE_EKS", None]["status"] == "OBSERVED"
    assert checks["SERVICE_LINKED_ROLE_AUTOSCALING", None]["status"] == "UNKNOWN"
    assert checks["SECRET_NETWORK_ACCESS", "us-east-1"]["status"] == "UNKNOWN"
    assert checks["REGISTRY_GITOPS_ACCESS", "ap-south-1"]["status"] == "UNKNOWN"
    assert "sensitive-secret-arn" not in json.dumps(report)
    assert "accountPlanRemainingCredits" not in json.dumps(report)
    assert len(checks) == len(report["checks"])


@pytest.mark.parametrize("value", [None, True, -1, "8", float("nan"), float("inf")])
def test_missing_or_invalid_quota_is_unknown_not_zero(value):
    report = assess_onboarding(snapshot([region(quotas=[quota(value)])]), [], plan_session(), TENANT)
    assert findings(report)["FARGATE_ON_DEMAND_QUOTA", "ap-south-1"]["status"] == "UNKNOWN"
    assert report["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize(
    "value,expected", [(0, "BLOCKED"), (1.5, "BLOCKED"), (2, "OBSERVED"), (8, "OBSERVED")]
)
def test_quota_boundary(value, expected):
    report = assess_onboarding(snapshot([region(quotas=[quota(value)])]), [], plan_session(), TENANT)
    assert findings(report)["FARGATE_ON_DEMAND_QUOTA", "ap-south-1"]["status"] == expected


def test_actual_role_inventory_not_name_or_other_account_and_no_false_readiness():
    roles = [
        {"Arn": "arn:aws:iam::999999999999:role/" + SERVICE_LINKED_ROLES["EKS"]},
        {"Arn": PREFIX + "fake/" + FARGATE_ROLE_NAMES[0] + "-ap-south-1"},
    ]
    session = plan_session(account="999999999999")
    report = assess_onboarding(snapshot([region(quotas=[quota(8)])]), roles, session, TENANT)
    checks = findings(report)
    assert checks["ACCOUNT_PLAN", None]["status"] == "UNKNOWN"
    assert checks["SERVICE_LINKED_ROLE_EKS", None]["status"] == "UNKNOWN"
    assert checks["FARGATE_ROLE_INVENTORY", "ap-south-1"]["status"] == "UNKNOWN"
    assert checks["CLUSTER_PLATFORM_HEALTH", "ap-south-1"]["status"] == "UNKNOWN"
    assert report["status"] == "REVIEW_REQUIRED"
    session.client.assert_called_once()
    assert session.client.call_args.args == ("freetier",)


def test_account_plan_denial_does_not_leak_aws_error_or_block_other_evidence():
    session = plan_session()
    session.client.return_value.get_account_plan_state.side_effect = RuntimeError("private-error")
    report = assess_onboarding(snapshot([region(quotas=[quota(0)])]), [], session, TENANT)
    assert findings(report)["ACCOUNT_PLAN", None]["status"] == "UNKNOWN"
    assert findings(report)["FARGATE_ON_DEMAND_QUOTA", "ap-south-1"]["status"] == "BLOCKED"
    assert "private-error" not in json.dumps(report)


@pytest.mark.parametrize(
    "changed,code",
    [
        ({"Account": "999999999999"}, "AWS_ACCOUNT_MISMATCH"),
        (
            {"Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/OtherRole/{SESSION}"},
            "AWS_DISCOVERY_IDENTITY_MISMATCH",
        ),
        (
            {"Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/NaviganDiscoveryRole/other"},
            "AWS_DISCOVERY_IDENTITY_MISMATCH",
        ),
        ({"Arn": ""}, "AWS_DISCOVERY_IDENTITY_MISMATCH"),
    ],
)
def test_discovery_identity_exact_session(changed, code):
    verify_discovery_identity(request(), IDENTITY, SESSION)
    with pytest.raises(ApiError) as exc:
        verify_discovery_identity(request(), {**IDENTITY, **changed}, SESSION)
    assert exc.value.code == code


def test_quota_service_denials_do_not_hide_other_results():
    client = MagicMock()
    client.get_paginator.side_effect = AttributeError()

    def read(ServiceCode):
        if ServiceCode in {"eks", "codebuild"}:
            raise RuntimeError("Access denied")
        if ServiceCode == "ec2":
            return {"Quotas": [{"QuotaCode": "ec2", "Value": 10}]}
        return {
            "Quotas": [
                {"QuotaCode": "fargate", "QuotaName": "Fargate On-Demand vCPU resource count", "Value": 8}
            ]
        }

    client.list_service_quotas.side_effect = read
    assert [q["serviceCode"] for q in _discover_service_quotas(client)] == ["ec2", "fargate"]


def test_existing_discovery_contract_adds_report_with_same_customer_session(monkeypatch):
    boto = MagicMock()
    customer_session = MagicMock()
    boto.Session.return_value = customer_session
    sts = MagicMock()
    sts.assume_role.return_value = {
        "Credentials": {"AccessKeyId": "fake", "SecretAccessKey": "fake", "SessionToken": "fake"}
    }
    sts.get_caller_identity.return_value = IDENTITY
    clients = {
        name: MagicMock()
        for name in ("iam", "ec2", "kms", "eks", "ecr", "service-quotas", "secretsmanager", "freetier")
    }
    for client in clients.values():
        client.get_paginator.side_effect = AttributeError()
    clients["iam"].list_roles.return_value = {"Roles": []}
    clients["ec2"].describe_availability_zones.return_value = {"AvailabilityZones": []}
    clients["ec2"].get_ebs_encryption_by_default.return_value = {"EbsEncryptionByDefault": False}
    clients["ec2"].describe_vpcs.return_value = {"Vpcs": [{"VpcId": "vpc-test"}]}
    clients["ec2"].describe_security_groups.return_value = {"SecurityGroups": [
        {"GroupId": "sg-task", "VpcId": "vpc-test", "Tags": [
            {"Key": "ManagedBy", "Value": "Navigan"},
            {"Key": "Purpose", "Value": "PrivateClusterGitOpsBootstrap"},
        ]},
        {"GroupId": "sg-endpoint", "VpcId": "vpc-test", "IpPermissions": [
            {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
             "UserIdGroupPairs": [{"GroupId": "sg-other"}]},
        ]},
    ]}
    clients["ec2"].describe_vpc_endpoints.return_value = {"VpcEndpoints": [
        {"VpcEndpointId": "vpce-test", "VpcId": "vpc-test",
         "ServiceName": "com.amazonaws.ap-south-1.secretsmanager", "State": "available",
         "PrivateDnsEnabled": True, "Groups": [{"GroupId": "sg-endpoint"}],
         "PolicyDocument": '{"Statement":[],"Private":"NOT-FOR-UI"}'},
    ]}
    clients["freetier"].get_account_plan_state.return_value = {
        "accountId": ACCOUNT,
        "accountPlanType": "FREE",
        "accountPlanStatus": "ACTIVE",
    }
    clients["service-quotas"].list_service_quotas.side_effect = RuntimeError("denied")
    customer_session.client.side_effect = lambda name, **_: sts if name == "sts" else clients[name]
    boto.client.side_effect = lambda name, **_: sts if name == "sts" else clients[name]
    monkeypatch.delenv("NAVIGAN_STATUS_ROLE_ARN", raising=False)
    monkeypatch.delenv("NAVIGAN_CLUSTER_ROLE_ARN", raising=False)
    response = discover_aws(request(), boto)
    report = response["onboardingReadiness"]
    assert response["account"]["accountId"] == report["accountId"] == ACCOUNT
    assert report["customerId"] == TENANT and report["fetchedAt"] == response["fetchedAt"]
    assert response["regions"][0]["serviceQuotas"] == []
    assert report["status"] == "REVIEW_REQUIRED"
    assert findings(report)["ACCOUNT_PLAN", None]["status"] == "OBSERVED"
    checks = findings(report)
    assert checks["VPC_INSTALLER_GROUP", "ap-south-1", "vpc-test"]["status"] == "OBSERVED"
    assert checks["VPC_SECRETS_ENDPOINT_INGRESS", "ap-south-1", "vpc-test"]["status"] == "UNKNOWN"
    assert checks["VPC_SECRETS_ENDPOINT_POLICY", "ap-south-1", "vpc-test"]["status"] == "UNKNOWN"
    assert "NOT-FOR-UI" not in json.dumps(response)
    assert "IpPermissions" not in json.dumps(response)
    assert "sensitive-external-id" not in json.dumps(response)
    clients["freetier"].get_account_plan_state.assert_called_once_with()
    assert not any(call.args[0] == "freetier" for call in boto.client.call_args_list)
    assert not any(
        "create" in str(call).lower() or "put_" in str(call).lower() for call in customer_session.mock_calls
    )


def test_discovery_mismatched_role_stops_before_inventory():
    boto = MagicMock()
    boto.client.return_value.assume_role.return_value = {
        "Credentials": {"AccessKeyId": "fake", "SecretAccessKey": "fake", "SessionToken": "fake"}
    }
    session = boto.Session.return_value
    session.client.return_value.get_caller_identity.return_value = {**IDENTITY, "Arn": "wrong"}
    with pytest.raises(ApiError) as exc:
        discover_aws(request(), boto)
    assert exc.value.code == "AWS_DISCOVERY_IDENTITY_MISMATCH"
    session.client.assert_called_once_with("sts")


def test_vpc_endpoint_evidence_never_counts_another_vpc_or_unavailable_private_dns():
    data = region(quotas=[quota(8)])
    data["vpcs"] += [{"vpcId": "vpc-other"}]
    data["vpcEndpoints"] = [
        {
            "vpcId": "vpc-other",
            "serviceName": "com.amazonaws.ap-south-1.secretsmanager",
            "state": "available",
            "privateDnsEnabled": True,
        },
        {
            "vpcId": "vpc-test",
            "serviceName": "com.amazonaws.ap-south-1.secretsmanager",
            "state": "available",
            "privateDnsEnabled": False,
        },
    ]
    data["subnets"] = [
        {"vpcId": "vpc-other", "type": "PRIVATE", "availableIpAddressCount": 12, "availabilityZone": "a"},
        {"vpcId": "vpc-other", "type": "PRIVATE", "availableIpAddressCount": 12, "availabilityZone": "b"},
        {"vpcId": "vpc-test", "type": "PRIVATE", "availableIpAddressCount": 0, "availabilityZone": "a"},
    ]
    checks = findings(assess_onboarding(snapshot([data]), [], plan_session(), TENANT))
    assert checks["VPC_SECRETS_ENDPOINT", "ap-south-1", "vpc-other"]["status"] == "OBSERVED"
    assert checks["VPC_SECRETS_ENDPOINT", "ap-south-1", "vpc-test"]["status"] == "UNKNOWN"
    assert checks["VPC_CANDIDATE_SUBNETS", "ap-south-1", "vpc-other"]["status"] == "OBSERVED"
    assert checks["VPC_CANDIDATE_SUBNETS", "ap-south-1", "vpc-test"]["status"] == "UNKNOWN"
