import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from navigan.modules.cluster_management.connector_installation import ConnectorInstaller
from navigan.shared.errors import ApiError


def test_installer_preflights_capacity_before_rotating_connector_credentials():
    buildspec = Path(
        "infrastructure/bootstrap/aws-connector-installer-v1.0.0/buildspec.yml"
    ).read_text()
    preflight = buildspec.index("At least two Ready protected system nodes")
    coredns = buildspec.index("rollout status deployment/coredns")
    token_fetch = buildspec.index("get-secret-value --secret-id")
    helm_checksum = buildspec.index('sha256sum --check "${HELM_ARCHIVE}.sha256sum"')
    argocd = buildspec.index(
        "/tmp/helm --kubeconfig /tmp/navigan-kubeconfig upgrade --install argocd"
    )
    root_application = buildspec.index("name: navigan-system")

    chart_access = buildspec.index('BOOTSTRAP_SECRET_AND_CHART_ACCESS_OK')
    assert helm_checksum < preflight < token_fetch < chart_access < coredns < argocd < root_application
    assert "navigan.io/platform-services=true" in buildspec
    assert "navigan-system-repository" in buildspec
    assert "jq -erj '.connectorToken | select(type==\"string\" and length>0)'" in buildspec
    assert "jq -erj '.githubToken | select(type==\"string\" and length>0)'" in buildspec
    assert "did not create the connector deployment within 10 minutes" in buildspec
    assert "rollout status deployment/navigan-cluster-connector" in buildspec
    assert "kind: Deployment" not in buildspec


def test_customer_installer_configures_private_tools_for_shared_gateway():
    buildspec = Path(
        "infrastructure/bootstrap/aws-customer-v1.2.0/"
        "connector-installer-buildspec.yml"
    ).read_text()

    assert "CLUSTER_ID=" in buildspec
    assert "jq -r '.clusterId'" in buildspec
    assert 'server.basehref: "/tools/clusters/${CLUSTER_ID}/argocd"' in buildspec
    assert 'users.anonymous.enabled: "true"' in buildspec
    assert "policy.default: role:readonly" in buildspec


def cluster():
    return {
        "cluster_id": "CLU-test",
        "cluster_name": "private-cluster",
        "provisioning_role_arn": (
            "arn:aws:iam::123456789012:role/NaviganProvisioningRole"
        ),
        "external_id_secret_arn": (
            "arn:aws:secretsmanager:ap-south-1:905418045935:"
            "secret:navigan/provisioning/test"
        ),
    }


def snapshot(installer=True):
    configuration = {"location": {"region": "ap-south-1"}}
    if installer:
        configuration["connectorInstaller"] = {
            "projectName": "NaviganClusterInstaller",
            "serviceRoleArn": (
                "arn:aws:iam::123456789012:role/NaviganClusterInstallerRole"
            ),
            "connectorImage": "123456789012.dkr.ecr.ap-south-1.amazonaws.com/connector@sha256:abc",
            "apiBaseUrl": "https://api.example.test/api/v1",
        }
    return {"configuration": configuration}


def test_installation_requires_platform_deployment_artifacts(monkeypatch):
    monkeypatch.delenv("CONNECTOR_IMAGE_URI", raising=False)
    monkeypatch.delenv("CONNECTOR_API_BASE_URL", raising=False)
    installer = ConnectorInstaller(sts=MagicMock(), secrets=MagicMock())
    with pytest.raises(ApiError) as error:
        installer.start(
            cluster(),
            snapshot(False),
            "KCC-test",
            "secret-token",
            {
                "url": "https://github.com/customer/system",
                "revision": "main",
                "commit": "abc",
                "token": "github-token",
                "tokenExpiresAt": "2026-09-19T12:00:00Z",
            },
        )
    assert error.value.code == "CONNECTOR_INSTALLER_NOT_CONFIGURED"


@pytest.mark.parametrize("start_error", [None, "AccountLimitExceededException", "AccessDeniedException"])
def test_token_is_written_to_customer_secret_and_not_build_metadata(monkeypatch, start_error):
    monkeypatch.setenv(
        "CONNECTOR_IMAGE_URI",
        "123456789012.dkr.ecr.ap-south-1.amazonaws.com/connector@sha256:abc",
    )
    monkeypatch.setenv(
        "CONNECTOR_API_BASE_URL", "https://api.example.test/api/v1"
    )
    sts = MagicMock()
    sts.assume_role.return_value = {
        "Credentials": {
            "AccessKeyId": "access",
            "SecretAccessKey": "secret",
            "SessionToken": "session",
        }
    }
    platform_secrets = MagicMock()
    platform_secrets.get_secret_value.return_value = {"SecretString": "external-id"}
    customer_secrets = MagicMock()
    customer_secrets.create_secret.return_value = {
        "ARN": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:connector"
    }
    codebuild = MagicMock()
    codebuild.start_build.return_value = {"build": {"id": "build:123"}}
    eks = MagicMock()
    eks.exceptions.ResourceNotFoundException = type(
        "ResourceNotFoundException", (Exception,), {}
    )
    eks.list_associated_access_policies.return_value = {
        "associatedAccessPolicies": []
    }
    eks.describe_cluster.return_value = {
        "cluster": {
            "resourcesVpcConfig": {
                "vpcId": "vpc-test",
                "clusterSecurityGroupId": "sg-cluster",
            }
        }
    }
    ec2 = MagicMock()
    ec2.describe_security_groups.return_value = {
        "SecurityGroups": [
            {
                "GroupId": "sg-installer",
                "VpcId": "vpc-test",
                "Tags": [
                    {"Key": "ManagedBy", "Value": "Navigan"},
                    {
                        "Key": "Purpose",
                        "Value": "PrivateClusterGitOpsBootstrap",
                    },
                ],
            }
        ]
    }

    def clients(name, **_options):
        return {
            "secretsmanager": customer_secrets,
            "codebuild": codebuild,
            "eks": eks,
            "ec2": ec2,
        }[name]

    if start_error:
        from botocore.exceptions import ClientError
        codebuild.start_build.side_effect = ClientError(
            {"Error": {"Code": start_error, "Message": "private-provider-detail"}}, "StartBuild"
        )

    def start():
        return ConnectorInstaller(
            sts=sts, secrets=platform_secrets, client_factory=clients
        ).start(
            cluster(),
            snapshot(),
            "KCC-test",
            "one-time-secret",
            {
                "url": "https://github.com/customer/system",
                "revision": "main",
                "commit": "abc",
                "token": "github-token",
                "tokenExpiresAt": "2026-09-19T12:00:00Z",
            },
        )

    if start_error:
        with pytest.raises(ApiError if start_error == "AccountLimitExceededException" else ClientError) as caught:
            start()
        customer_secrets.delete_secret.assert_called_once_with(
            SecretId=customer_secrets.create_secret.return_value["ARN"],
            ForceDeleteWithoutRecovery=True,
        )
        if start_error == "AccountLimitExceededException":
            assert caught.value.code == "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED"
            assert caught.value.status == 409
            assert "private-provider-detail" not in json.dumps(caught.value.payload("test"))
        return
    result = start()
    assert result["executionId"] == "build:123"
    secret_value = json.loads(
        customer_secrets.create_secret.call_args.kwargs["SecretString"]
    )
    assert secret_value["connectorToken"] == "one-time-secret"
    assert secret_value["githubToken"] == "github-token"
    environment = codebuild.start_build.call_args.kwargs[
        "environmentVariablesOverride"
    ][0]
    assert "one-time-secret" not in environment["value"]
    payload = json.loads(environment["value"])
    assert payload["connectorSecretArn"].endswith(":secret:connector")
    assert payload["systemRepositoryUrl"] == "https://github.com/customer/system"
    assert "token" not in payload
    eks.describe_access_entry.assert_called_once()
    eks.associate_access_policy.assert_called_once()
    ingress = ec2.authorize_security_group_ingress.call_args.kwargs
    assert ingress["GroupId"] == "sg-cluster"
    assert ingress["IpPermissions"] == [
        {
            "IpProtocol": "tcp",
            "FromPort": 443,
            "ToPort": 443,
            "UserIdGroupPairs": [
                {
                    "GroupId": "sg-installer",
                    "Description": (
                        "Allow dedicated Navigan installer "
                        "to reach private EKS API"
                    ),
                }
            ],
        }
    ]
    assert "IpRanges" not in ingress["IpPermissions"][0]

def test_installer_network_discovery_fails_closed_when_ambiguous():
    eks = MagicMock()
    eks.describe_cluster.return_value = {
        "cluster": {
            "resourcesVpcConfig": {
                "vpcId": "vpc-test",
                "clusterSecurityGroupId": "sg-cluster",
            }
        }
    }
    tags = [
        {"Key": "ManagedBy", "Value": "Navigan"},
        {
            "Key": "Purpose",
            "Value": "PrivateClusterGitOpsBootstrap",
        },
    ]
    ec2 = MagicMock()
    ec2.describe_security_groups.return_value = {
        "SecurityGroups": [
            {
                "GroupId": "sg-installer-a",
                "VpcId": "vpc-test",
                "Tags": tags,
            },
            {
                "GroupId": "sg-installer-b",
                "VpcId": "vpc-test",
                "Tags": tags,
            },
        ]
    }

    with pytest.raises(ApiError) as error:
        ConnectorInstaller._ensure_cluster_network(
            eks, ec2, "private-cluster", None
        )

    assert (
        error.value.code
        == "CONNECTOR_INSTALLER_SECURITY_GROUP_INVALID"
    )
    ec2.authorize_security_group_ingress.assert_not_called()


def test_installer_projects_reject_worker_security_group_overrides():
    focused = Path(
        "infrastructure/bootstrap/"
        "aws-connector-installer-v1.0.0/main.tf"
    ).read_text()
    customer = Path(
        "infrastructure/bootstrap/aws-customer-v1.2.0/main.tf"
    ).read_text()

    assert (
        "security_group_ids = [aws_security_group.installer.id]"
        in focused
    )
    assert (
        "security_group_ids = "
        "[aws_security_group.connector_installer[0].id]"
        in customer
    )


@pytest.mark.parametrize("code", ["AccessDenied", "AccessDeniedException", "Throttling"])
def test_start_classifies_only_provisioning_role_denials(monkeypatch, code):
    from botocore.exceptions import ClientError

    monkeypatch.setenv("CONNECTOR_IMAGE_URI", "example.invalid/image")
    monkeypatch.setenv("CONNECTOR_API_BASE_URL", "https://example.invalid")
    sts, secrets, factory = MagicMock(), MagicMock(), MagicMock()
    secrets.get_secret_value.return_value = {"SecretString": "private-external-id"}
    sts.assume_role.side_effect = ClientError(
        {"Error": {"Code": code, "Message": "private-provider-detail"}}, "AssumeRole"
    )
    instance = ConnectorInstaller(sts=sts, secrets=secrets, client_factory=factory)
    with pytest.raises(ClientError if code == "Throttling" else ApiError) as caught:
        instance.start(cluster(), snapshot(), "KCC-test", "private-token", {})
    factory.assert_not_called()
    assert sts.assume_role.call_args.kwargs["ExternalId"] == "private-external-id"
    if code != "Throttling":
        assert caught.value.status == 409
        assert caught.value.code == "CONNECTOR_ROLE_ACCESS_DENIED"
        assert "private" not in json.dumps(caught.value.payload("test"))


def test_secret_access_denial_is_not_a_provisioning_role_denial(monkeypatch):
    from botocore.exceptions import ClientError

    monkeypatch.setenv("CONNECTOR_IMAGE_URI", "example.invalid/image")
    monkeypatch.setenv("CONNECTOR_API_BASE_URL", "https://example.invalid")
    sts, secrets = MagicMock(), MagicMock()
    secrets.get_secret_value.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied"}}, "GetSecretValue"
    )
    with pytest.raises(ClientError):
        ConnectorInstaller(sts=sts, secrets=secrets).start(cluster(), snapshot(), "id", "token", {})
    sts.assume_role.assert_not_called()
