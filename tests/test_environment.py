import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from jsonschema import Draft202012Validator
from navigan.shared.auth import Principal
from navigan.shared.errors import ApiError
from navigan.modules.environment_management.configuration import schema, validate
from navigan.modules.environment_management.handler import resource_path, query_params, lambda_handler
from navigan.modules.environment_management.service import Service, TRANSITIONS
from navigan.modules.environment_management.models import (
    AwsDiscoveryRequest,
    CreateBootstrapRemediation,
)
from navigan.modules.environment_management.discovery import _route_profile, _subnet_routes
from navigan.modules.environment_management.readiness import assess_eks_blueprints
from navigan.modules.environment_management.remediation import BootstrapRemediationService


def example(distribution):
    def fill(node):
        if "const" in node:
            return node["const"]
        if "enum" in node:
            return node["enum"][0]
        if node["type"] == "object":
            return {k: fill(v) for k, v in node["properties"].items() if k in node.get("required", [])}
        if node["type"] == "array":
            return [fill(node["items"]) for _ in range(node.get("minItems", 1))]
        if node["type"] in ("integer", "number"):
            return node.get("minimum", 0)
        pattern = node.get("pattern", "")
        mappings = {
            "Account ID": "123456789012",
            "Tenant ID": "11111111-1111-1111-1111-111111111111",
            "Subscription ID": "11111111-1111-1111-1111-111111111111",
            "Project ID": "navigan-test",
            "Network resource name": "projects/navigan-test/global/networks/main",
            "Subnetwork resource name": "projects/navigan-test/regions/us-central1/subnetworks/main",
            "Node service account": "nodes@navigan-test.iam.gserviceaccount.com",
            "VPC ID": "vpc-123abc",
            "Subnet ID": "subnet-123abc",
            "Security group ID": "sg-123abc",
            "Role ARN": "arn:aws:iam::123456789012:role/example",
            "KMS key ARN": "arn:aws:kms:ap-south-1:123456789012:key/abc",
            "Kubernetes version": "1.33",
            "Provisioning role ARN": "arn:aws:iam::123456789012:role/NaviganProvisioningRole",
            "External ID secret ARN": (
                "arn:aws:secretsmanager:ap-south-1:123456789012:secret:navigan/provisioning/example"
            ),
        }
        if node.get("title") in mappings:
            return mappings[node["title"]]
        if pattern.startswith("^/subscriptions"):
            return "/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/demo/providers/Microsoft.Network/example/main"
        if pattern.startswith("^ocid1"):
            return "ocid1." + pattern.split("\\.")[1] + ".oc1..example"
        return "example"

    config = fill(schema(distribution, "1.0"))
    if distribution == "EKS":
        config["location"]["region"] = "ap-south-1"
        for key in ["clusterSubnets", "nodeSubnets"]:
            config["network"][key] = [
                {"subnetId": "subnet-123abc", "availabilityZone": "ap-south-1a"},
                {"subnetId": "subnet-456def", "availabilityZone": "ap-south-1b"},
            ]
    return config


@pytest.mark.parametrize("dist", ["EKS", "AKS", "GKE", "OKE"])
def test_valid_provider_configuration_and_drafts(dist):
    Draft202012Validator.check_schema(schema(dist, "1.0"))
    validate({}, dist, "1.0")
    validate(example(dist), dist, "1.0", True)
    with pytest.raises(ApiError):
        validate({}, dist, "1.0", True)


@pytest.mark.parametrize(
    "config",
    [
        {"extensions": {"password": "hidden"}},
        {"extensions": {"nested": [{"private_key": "hidden"}]}},
        {"proxy": {"url": "https://user:password@host"}},
    ],
)
def test_secrets_rejected_in_drafts(config):
    with pytest.raises(ApiError) as error:
        validate(config, "EKS", "1.0")
    assert "hidden" not in str(error.value)


@pytest.mark.parametrize(
    "dist,key", [("AKS", "diskEncryptionSetResourceId"), ("GKE", "kmsKeyResourceName"), ("OKE", "kmsKeyOcid")]
)
def test_customer_managed_encryption_requires_reference(dist, key):
    config = example(dist)
    config["encryption"]["mode"] = "CUSTOMER_MANAGED"
    with pytest.raises(ApiError):
        validate(config, dist, "1.0", True)


def test_eks_az_rule_and_distribution_schema():
    config = example("EKS")
    config["network"]["nodeSubnets"][1]["availabilityZone"] = "ap-south-1a"
    with pytest.raises(ApiError):
        validate(config, "EKS", "1.0", True)
    with pytest.raises(ApiError):
        validate(example("GKE"), "AKS", "1.0", True)
    with pytest.raises(ApiError):
        schema("../../etc", "1.0")


def test_eks_rejects_cross_vpc_account_and_region_references():
    config = example("EKS")
    config["network"]["clusterSubnets"][0]["vpcId"] = "vpc-other"
    config["security"]["clusterSecurityGroups"][0]["vpcId"] = "vpc-other"
    config["iam"]["clusterRole"]["roleArn"] = "arn:aws:iam::210987654321:role/cluster"
    config["encryption"]["nodeVolumeKmsKey"]["keyArn"] = "arn:aws:kms:us-east-1:123456789012:key/abc"
    with pytest.raises(ApiError) as error:
        validate(config, "EKS", "1.0", True)
    fields = {item["field"] for item in error.value.details["fields"]}
    assert "configuration.network.clusterSubnets" in fields
    assert "configuration.security.clusterSecurityGroups" in fields
    assert "configuration.iam.clusterRole.roleArn" in fields
    assert "configuration.encryption.nodeVolumeKmsKey.keyArn" in fields


def test_eks_environment_submission_does_not_require_cluster_blueprints():
    config = example("EKS")
    config.pop("clusters", None)
    validate(config, "EKS", "1.0")
    validate(config, "EKS", "1.0", True)


def test_route_table_classification_uses_effective_default_route():
    tables = [
        {
            "RouteTableId": "rtb-main",
            "VpcId": "vpc-1",
            "Associations": [{"Main": True}],
            "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1"}],
        },
        {
            "RouteTableId": "rtb-public",
            "VpcId": "vpc-1",
            "Associations": [{"SubnetId": "subnet-public"}],
            "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-1"}],
        },
    ]
    explicit, main = _subnet_routes(tables)
    assert _route_profile(main["vpc-1"]) == ("PRIVATE", "nat-1")
    assert _route_profile(explicit["subnet-public"]) == ("PUBLIC", "igw-1")
    assert _route_profile({"Routes": [
        {"DestinationIpv6CidrBlock": "::/0", "GatewayId": "eigw-1"},
        {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1"},
    ]}) == ("PRIVATE", "nat-1")
    assert _route_profile({"Routes": [
        {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1"},
        {"DestinationIpv6CidrBlock": "::/0", "GatewayId": "igw-1"},
    ]}) == ("PUBLIC", "igw-1")


@pytest.mark.parametrize(
    "stage,path,expected",
    [
        ("v1", "/v1/api/v1/environments", "/api/v1/environments"),
        ("$default", "/api/v1/environments", "/api/v1/environments"),
        ("v1", "/v1/unrelated", "/v1/unrelated"),
    ],
)
def test_stage_normalization(stage, path, expected):
    assert resource_path({"rawPath": path, "requestContext": {"stage": stage}}) == expected


@pytest.mark.parametrize(
    "query",
    [
        {"sort": "name;drop table,asc"},
        {"page": "-1"},
        {"pageSize": "101"},
        {"createdFrom": "yesterday"},
        {"invalid": "x"},
    ],
)
def test_invalid_query(query):
    with pytest.raises(ApiError):
        query_params(query)


@pytest.mark.parametrize("action", list(TRANSITIONS))
def test_role_and_state_enforced(action):
    repo = MagicMock()
    repo.principal = Principal("test", frozenset({"SERVICE"}), frozenset())
    repo.get.return_value = {"version": 1, "status": "DRAFT"}
    with pytest.raises(ApiError) as error:
        Service(repo, "test").change("ENV-test", action, {"version": 1})
    assert error.value.status == 403
    repo.save.assert_not_called()


def test_stale_version_not_saved():
    repo = MagicMock()
    repo.get.return_value = {"version": 2}
    with pytest.raises(ApiError) as error:
        Service(repo, "test").change("ENV-test", "update", {"version": 1})
    assert error.value.code == "CONCURRENT_UPDATE"
    repo.save.assert_not_called()


def test_aws_discovery_request_requires_matching_fixed_role_and_distinct_regions():
    valid = {
        "customerId": "CUS-test",
        "accountId": "123456789012",
        "roleArn": "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
        "externalId": "navigan-test-123",
        "regions": ["ap-south-1"],
    }
    assert AwsDiscoveryRequest.model_validate(valid).accountId == "123456789012"
    with pytest.raises(Exception):
        AwsDiscoveryRequest.model_validate({**valid, "accountId": "210987654321"})
    with pytest.raises(Exception):
        AwsDiscoveryRequest.model_validate({**valid, "regions": ["ap-south-1", "ap-south-1"]})


def test_resource_fulfilment_request_enforces_action_mapping_and_safe_names():
    valid = {
        "customerId": "CUS-test",
        "accountId": "123456789012",
        "region": "ap-south-1",
        "discoveryRoleArn": "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
        "missingResources": ["EKS_CLUSTER_ROLE", "KMS_KEY"],
        "requestedActions": ["CREATE_EKS_CLUSTER_ROLE", "CREATE_KMS_KEY"],
        "desiredResources": {
            "EKS_CLUSTER_ROLE": "CustomerEksClusterRole",
            "KMS_KEY": "alias/customer-eks",
        },
        "confirmed": True,
    }
    model = CreateBootstrapRemediation.model_validate(valid)
    assert model.desiredResources["KMS_KEY"] == "alias/customer-eks"
    with pytest.raises(Exception):
        CreateBootstrapRemediation.model_validate(
            {**valid, "requestedActions": ["CREATE_KMS_KEY", "CREATE_EKS_CLUSTER_ROLE"]}
        )
    with pytest.raises(Exception):
        CreateBootstrapRemediation.model_validate(
            {
                **valid,
                "missingResources": ["KMS_KEY"],
                "requestedActions": ["CREATE_KMS_KEY"],
            }
        )


def test_resource_fulfilment_verification_requires_exact_ready_resources():
    row = {
        "desiredResources": {
            "EKS_CLUSTER_ROLE": "CustomerEksClusterRole",
            "EKS_NODE_ROLE": "CustomerEksNodeRole",
            "KMS_KEY": "alias/customer-eks",
        },
        "missingResources": [
            "EKS_CLUSTER_ROLE",
            "EKS_NODE_ROLE",
            "KMS_KEY",
            "PROVISIONING_ROLE",
        ],
    }
    discovery = {
        "iamRoles": [
            {
                "roleName": "CustomerEksClusterRole",
                "roleType": "CLUSTER",
                "eligibility": "READY",
            },
            {
                "roleName": "CustomerEksNodeRole",
                "roleType": "NODE",
                "eligibility": "READY",
            },
        ],
        "provisioningRoles": [
            {
                "roleName": "NaviganProvisioningRole",
                "roleArn": "arn:aws:iam::123456789012:role/NaviganProvisioningRole",
            }
        ],
        "provisioningSecrets": [],
        "regions": [
            {
                "kmsKeys": [
                    {
                        "aliasName": "alias/customer-eks",
                        "eligibility": "READY",
                    }
                ],
                "kubernetesVersions": ["1.35"],
            }
        ],
    }
    found, missing = BootstrapRemediationService._verification_result(row, discovery)
    assert not missing
    assert found["PROVISIONING_ROLE"] == "discovered"
    discovery["iamRoles"][1]["eligibility"] = "BLOCKED"
    _, missing = BootstrapRemediationService._verification_result(row, discovery)
    assert missing == ["EKS_NODE_ROLE"]


def test_environment_review_must_be_independent():
    repo = MagicMock()
    repo.principal = Principal("maker", frozenset({"PLATFORM_ARCHITECT"}), frozenset(), True)
    repo.get.return_value = {
        "version": 1,
        "status": "SUBMITTED",
        "created_by": "maker",
        "workflow": {"submitted": {"by": "maker"}},
    }
    with pytest.raises(ApiError) as error:
        Service(repo, "test").change("ENV-test", "review", {"version": 1})
    assert error.value.code == "INDEPENDENT_REVIEW_REQUIRED"
    repo.save.assert_not_called()


def test_platform_architect_cannot_author_environment_request():
    repo = MagicMock()
    repo.principal = Principal("architect", frozenset({"PLATFORM_ARCHITECT"}), frozenset(), True)
    with pytest.raises(ApiError) as error:
        Service(repo, "test").create({})
    assert error.value.status == 403
    repo.insert.assert_not_called()


def test_revision_keeps_active_baseline_until_new_revision_is_activated():
    repo = MagicMock()
    repo.principal = Principal("engineer", frozenset({"CLOUD_ENGINEER"}), frozenset(), True)
    repo.get.return_value = {
        "environment_id": "ENV-test",
        "customer_id": "CUS-test",
        "provider_code": "AWS",
        "kubernetes_distribution": "EKS",
        "version": 8,
        "status": "ACTIVE",
        "approved_status": "ACTIVE",
        "approved_version": 7,
        "pending_approved_version": None,
        "created_by": "engineer",
        "workflow": {},
    }
    revised = Service(repo, "test").change("ENV-test", "revise", {"version": 8})
    assert revised["status"] == "DRAFT"
    assert revised["approvedStatus"] == "ACTIVE"
    assert revised["approvedVersion"] == 7
    assert revised["pendingApprovedVersion"] is None


def test_unauthenticated_metadata():
    result = lambda_handler(
        {"rawPath": "/api/v1/environments/metadata", "requestContext": {"http": {"method": "GET"}}},
        SimpleNamespace(aws_request_id="test"),
    )
    assert result["statusCode"] == 401


def test_gateway_routes_and_scopes():
    import importlib.util

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("environment_sam_contract", root / "scripts/generate-sam-contract.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    template = generator.load_template(root / "infrastructure/modules/environment-management/template.yaml")
    routes = [
        r["Properties"] for r in template["Resources"].values() if r["Type"] == "AWS::ApiGatewayV2::Route"
    ]
    for condition in ("IsDev", "IsProd"):
        active = [r['Properties']['RouteKey'] for r in template['Resources'].values()
                  if r['Type'] == 'AWS::ApiGatewayV2::Route' and r.get('Condition') in (None, condition)]
        assert len(active) == len(set(active)) == 38
        assert "GET /api/v1/environments/bootstrap-remediations/{requestId}/execution" in active
        assert "POST /api/v1/environments/bootstrap-remediations/{requestId}/execution" in active
    assert all(
        r["AuthorizationType"] == "JWT" and r["AuthorizationScopes"] == [{"Ref": "JwtScope"}] for r in routes
    )
    assert (
        template["Resources"]["EnvironmentFunction"]["Properties"]["Handler"]
        == "navigan.modules.environment_management.handler.lambda_handler"
    )
    policies = template["Resources"]["EnvironmentFunction"]["Properties"]["Policies"]
    assume_resources = [
        resource
        for policy in policies
        if isinstance(policy, dict)
        for statement in policy.get("Statement", [])
        if (
            statement.get("Action") == "sts:AssumeRole"
            or "sts:AssumeRole" in statement.get("Action", [])
        )
        for resource in (
            statement.get("Resource", [])
            if isinstance(statement.get("Resource"), list)
            else [statement.get("Resource")]
        )
        if isinstance(resource, dict)
    ]
    assert any(
        resource.get("Fn::Sub", "").endswith(":role/NaviganDiscoveryRole")
        for resource in assume_resources
    )


def test_blueprint_readiness_reports_missing_bootstrap_without_exposing_secrets():
    class Secrets:
        def get_secret_value(self, **_):
            raise RuntimeError("missing-sensitive-value")

    class Boto:
        @staticmethod
        def client(name, **_):
            assert name == "secretsmanager"
            return Secrets()

    configuration = example("EKS")
    configuration["clusters"] = [
        {
            "name": "default",
            "provisioning": {
                "roleArn": (
                    "arn:aws:iam::123456789012:role/NaviganProvisioningRole"
                ),
                "externalIdSecretArn": (
                    "arn:aws:secretsmanager:ap-south-1:123456789012:"
                    "secret:navigan/provisioning/example"
                ),
            },
            "nodeGroups": [],
        }
    ]
    report = assess_eks_blueprints(configuration, Boto())
    assert report["status"] == "FAILED"
    assert report["blockingCount"] == 1
    assert report["findings"][0]["code"] == "PROVISIONING_SECRET_NOT_FOUND"
    assert "missing-sensitive-value" not in json.dumps(report)


def test_discovery_reads_applied_installer_quota_and_preserves_other_quotas():
    from unittest.mock import MagicMock
    from navigan.modules.environment_management.discovery import _discover_service_quotas

    quotas = MagicMock()
    quotas.get_paginator.side_effect = AttributeError()
    def list_quotas(ServiceCode):
        items = {
            "eks": [{"QuotaCode": "eks", "Value": 4}],
            "ec2": [{"QuotaCode": "ec2", "Value": 8}],
            "codebuild": [
                {"QuotaCode": "L-9D07B6EF", "Value": 0},
                {"QuotaCode": "other-compute", "Value": 10},
            ],
            "fargate": [
                {"QuotaCode": "fargate-cpu", "QuotaName": "Fargate On-Demand vCPU resource count", "Value": 6},
                {"QuotaCode": "spot-cpu", "QuotaName": "Fargate Spot vCPU resource count", "Value": 6},
            ],
        }
        return {"Quotas": items[ServiceCode]}
    quotas.list_service_quotas.side_effect = list_quotas
    result = _discover_service_quotas(quotas)
    assert [(q["serviceCode"], q["quotaCode"], q["value"]) for q in result] == [
        ("eks", "eks", 4), ("ec2", "ec2", 8), ("codebuild", "L-9D07B6EF", 0), ("fargate", "fargate-cpu", 6),
    ]
    def missing_quota(ServiceCode):
        return {"Quotas": [{"QuotaCode": "L-9D07B6EF"}] if ServiceCode == "codebuild" else []}
    quotas.list_service_quotas.side_effect = missing_quota
    assert _discover_service_quotas(quotas) == []
