import json

import pytest

from navigan.modules.environment_management.onboarding_dependencies import vpc_dependency_evidence


REGION = "ap-south-1"
ACCOUNT = "123456789012"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/NaviganBootstrapTaskRole-{REGION}"
RESOURCE = f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:navigan/connectors/CLU-*/KCC-*"


def fixture():
    groups = [
        {
            "VpcId": "vpc-1",
            "GroupId": "sg-task",
            "Tags": [
                {"Key": "ManagedBy", "Value": "Navigan"},
                {"Key": "Purpose", "Value": "PrivateClusterGitOpsBootstrap"},
            ],
            "IpPermissionsEgress": [
                {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}
            ],
        },
        {
            "VpcId": "vpc-1",
            "GroupId": "sg-endpoint",
            "IpPermissions": [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "UserIdGroupPairs": [{"GroupId": "sg-task"}],
                }
            ],
        },
    ]
    endpoint = {
        "VpcId": "vpc-1",
        "VpcEndpointId": "vpce-1",
        "State": "available",
        "ServiceName": f"com.amazonaws.{REGION}.secretsmanager",
        "PrivateDnsEnabled": True,
        "Groups": [{"GroupId": "sg-endpoint"}],
        "PolicyDocument": json.dumps(
            {
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"AWS": ROLE},
                        "Resource": RESOURCE,
                        "Action": ["secretsmanager:GetSecretValue", "secretsmanager:DeleteSecret"],
                    }
                ]
            }
        ),
    }
    subnets = [{"vpcId": "vpc-1", "type": "PRIVATE", "egressTarget": "nat-1", "egressRouteActive": True}]
    return groups, [endpoint], subnets


def assess(groups, endpoints, subnets):
    return {
        code: observed
        for code, observed, _, _ in vpc_dependency_evidence(
            "vpc-1", REGION, ACCOUNT, "aws", groups, endpoints, subnets
        )
    }


def test_exact_endpoint_and_candidate_network_evidence():
    assert all(assess(*fixture()).values())


@pytest.mark.parametrize(
    "case",
    [
        "wrong_vpc",
        "wrong_group",
        "wrong_port",
        "wrong_role",
        "deny",
        "condition",
        "unavailable",
        "blackhole",
        "ambiguous",
    ],
)
def test_independent_network_findings(case):
    groups, endpoints, subnets = fixture()
    policy = json.loads(endpoints[0]["PolicyDocument"])
    if case == "wrong_vpc":
        endpoints[0]["VpcId"] = "vpc-other"
    elif case == "wrong_group":
        groups[1]["IpPermissions"][0]["UserIdGroupPairs"] = [{"GroupId": "sg-other"}]
    elif case == "wrong_port":
        groups[1]["IpPermissions"][0]["ToPort"] = 442
    elif case == "wrong_role":
        policy["Statement"][0]["Principal"]["AWS"] = ROLE + "-wrong"
    elif case == "deny":
        policy["Statement"].append({"Effect": "Deny", "Action": "*"})
    elif case == "condition":
        policy["Statement"][0]["Condition"] = {"StringEquals": {"aws:SourceVpc": "vpc-other"}}
    elif case == "unavailable":
        endpoints[0]["State"] = "pending"
    elif case == "blackhole":
        subnets[0]["egressRouteActive"] = False
    elif case == "ambiguous":
        groups.append(dict(groups[0], GroupId="sg-other"))
    endpoints[0]["PolicyDocument"] = json.dumps(policy)
    checks = assess(groups, endpoints, subnets)
    key = (
        "VPC_PRIVATE_EGRESS_ROUTES"
        if case == "blackhole"
        else "VPC_SECRETS_ENDPOINT_POLICY"
        if case in {"wrong_role", "deny", "condition"}
        else "VPC_SECRETS_ENDPOINT_INGRESS"
    )
    assert not checks[key]


def test_report_does_not_publish_raw_policy_or_security_group_tags():
    groups, endpoints, subnets = fixture()
    groups[0]["Tags"].append({"Key": "private", "Value": "PRIVATE-SENTINEL"})
    endpoints[0]["PolicyDocument"] += "PRIVATE-POLICY"
    result = json.dumps(vpc_dependency_evidence("vpc-1", REGION, ACCOUNT, "aws", groups, endpoints, subnets))
    assert "PRIVATE-SENTINEL" not in result and "PRIVATE-POLICY" not in result
