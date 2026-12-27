import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from navigan.modules.cluster_management import fargate_executor as f
from navigan.modules.cluster_management.connector_installation import ConnectorInstaller
from navigan.shared.errors import ApiError


CLUSTER = {
    "cluster_id": "CLU-" + "1" * 32, "cluster_name": "test-eks",
    "provisioning_role_arn": "arn:aws:iam::123456789012:role/NaviganProvisioningRole",
    "external_id_secret_arn": "private-external-id-reference",
}
CONFIG = {
    "location": {"region": "ap-south-1"},
    "network": {"nodeSubnets": [{"subnetId": "subnet-abcd", "type": "PRIVATE"}]},
    "connectorInstaller": {"executor": "FARGATE", "securityGroupId": "sg-abcd"},
}
BINDING = f.customer_binding(CLUSTER, CONFIG)
TASK_ARN = BINDING["task_prefix"] + "a" * 32
DEF_ARN = BINDING["definition_prefix"] + "1"
CREDS = {"AccessKeyId": "access", "SecretAccessKey": "secret", "SessionToken": "session"}


def make_installer(monkeypatch):
    monkeypatch.setenv("CONNECTOR_IMAGE_URI", "test-connector")
    monkeypatch.setenv("CONNECTOR_API_BASE_URL", "https://api.example.test")
    clients = {name: MagicMock() for name in ("ecs", "eks", "ec2", "secretsmanager", "codebuild")}
    sts, secrets = MagicMock(), MagicMock()
    sts.assume_role.return_value = {"Credentials": CREDS}
    secrets.get_secret_value.return_value = {"SecretString": "external-id"}
    clients["ecs"].describe_task_definition.return_value = {"taskDefinition": {
        "taskDefinitionArn": DEF_ARN, "status": "ACTIVE",
        "requiresCompatibilities": ["FARGATE"], "networkMode": "awsvpc",
        "taskRoleArn": BINDING["task_role"], "executionRoleArn": BINDING["execution_role"],
        "containerDefinitions": [{"name": "bootstrap", "image": "registry/image@sha256:" + "a" * 64}],
    }}
    clients["ecs"].run_task.return_value = {"tasks": [{"taskArn": TASK_ARN}], "failures": []}
    clients["secretsmanager"].create_secret.return_value = {"ARN": "arn:secret"}
    installer = ConnectorInstaller(sts=sts, secrets=secrets, client_factory=lambda name, **kw: clients[name])
    installer._ensure_cluster_network = MagicMock(return_value="sg-abcd")
    installer._ensure_cluster_access = MagicMock()
    return installer, clients


def start(installer, config=CONFIG):
    return installer.start(CLUSTER, {"configuration": config}, "KCC-" + "2" * 32,
                           "connector-token", {"token": "github-token", "url": "https://github.com/customer/repo",
                                               "revision": "main", "commit": "abc"}, prepared=CREDS)


def test_one_customer_task_no_codebuild_no_token_in_task_overrides(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    result = start(installer)
    assert result == {"executionId": TASK_ARN, "secretArn": "arn:secret", "status": "RUNNING"}
    call = clients["ecs"].run_task.call_args.kwargs
    assert call["cluster"] == BINDING["cluster"] and call["taskDefinition"] == DEF_ARN
    assert call["launchType"] == "FARGATE" and call["count"] == 1
    assert call["networkConfiguration"]["awsvpcConfiguration"] == {
        "subnets": ["subnet-abcd"], "securityGroups": ["sg-abcd"], "assignPublicIp": "DISABLED"}
    assert call["clientToken"] == "KCC-" + "2" * 32
    payload = json.loads(call["overrides"]["containerOverrides"][0]["environment"][0]["value"])
    assert payload["connectorSecretArn"] == "arn:secret"
    assert "connector-token" not in str(call) and "github-token" not in str(call)
    assert installer.sts.assume_role.call_args.kwargs["RoleArn"] == BINDING["controller"]
    assert installer._ensure_cluster_access.call_args.args[2] == BINDING["task_role"]
    clients["codebuild"].start_build.assert_not_called()


def test_existing_pinned_environment_adopts_executor_without_edit(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    monkeypatch.setenv("CONNECTOR_FARGATE_ENABLED", "true")
    config = {**CONFIG, "connectorInstaller": {"securityGroupId": "sg-abcd"}}
    assert start(installer, config)["executionId"] == TASK_ARN
    clients["codebuild"].start_build.assert_not_called()


def test_legacy_fallback_only_before_any_task_start(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    monkeypatch.setenv("CONNECTOR_FARGATE_ENABLED", "true")
    installer.sts.assume_role.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
    clients["codebuild"].start_build.return_value = {"build": {"id": "legacy:123"}}
    assert start(installer, {**CONFIG, "connectorInstaller": {}})["executionId"] == "legacy:123"
    clients["ecs"].run_task.assert_not_called()


def test_explicit_executor_denial_no_fallback(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    installer.sts.assume_role.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
    with pytest.raises(ApiError) as exc:
        start(installer)
    assert exc.value.code == "BOOTSTRAP_EXECUTOR_ACCESS_DENIED"
    clients["codebuild"].start_build.assert_not_called()
    clients["secretsmanager"].create_secret.assert_not_called()


def test_rejected_run_cleans_secret_never_starts_legacy(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    clients["ecs"].run_task.return_value = {"tasks": [], "failures": [{"reason": "RESOURCE:CPU"}]}
    with pytest.raises(ApiError) as exc:
        start(installer)
    assert exc.value.code == "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED"
    clients["secretsmanager"].delete_secret.assert_called_once_with(SecretId="arn:secret", ForceDeleteWithoutRecovery=True)
    clients["codebuild"].start_build.assert_not_called()


def test_uncertain_run_preserves_credential_no_fallback(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    clients["ecs"].run_task.side_effect = TimeoutError()
    assert start(installer) == {
        "executionId": None, "secretArn": "arn:secret", "status": "REQUESTED",
        "failureCode": "BOOTSTRAP_EXECUTOR_START_UNVERIFIED",
    }
    clients["secretsmanager"].delete_secret.assert_not_called()
    clients["codebuild"].start_build.assert_not_called()


def test_invalid_task_definition_before_secret_creation(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    clients["ecs"].describe_task_definition.return_value["taskDefinition"]["taskRoleArn"] = "wrong-role"
    with pytest.raises(ApiError) as exc:
        start(installer)
    assert exc.value.code == "BOOTSTRAP_EXECUTOR_INVALID"
    clients["secretsmanager"].create_secret.assert_not_called()


@pytest.mark.parametrize("status,exit_code,expected", [
    ("PENDING", None, "IN_PROGRESS"), ("RUNNING", None, "IN_PROGRESS"),
    ("STOPPED", 0, "SUCCEEDED"), ("STOPPED", 1, "FAILED"),
    ("STOPPED", None, "FAILED"), ("STOPPED", 124, "FAILED"),
])
def test_status_contract(monkeypatch, status, exit_code, expected):
    installer, clients = make_installer(monkeypatch)
    container = {"name": "bootstrap"}
    if exit_code is not None:
        container["exitCode"] = exit_code
    clients["ecs"].describe_tasks.return_value = {"tasks": [{
        "taskArn": TASK_ARN, "clusterArn": BINDING["cluster"],
        "taskDefinitionArn": DEF_ARN, "lastStatus": status, "containers": [container],
    }]}
    assert installer.inspect_status(CLUSTER, {"configuration": CONFIG}, TASK_ARN) == {
        "executionId": TASK_ARN, "status": expected}
    assert installer.sts.assume_role.call_args.kwargs["RoleSessionName"].startswith("NaviganStatus-")
    clients["codebuild"].batch_get_builds.assert_not_called()


def test_wrong_account_execution_fails_before_access(monkeypatch):
    installer, clients = make_installer(monkeypatch)
    with pytest.raises(ValueError):
        installer.inspect_status(CLUSTER, {"configuration": CONFIG}, TASK_ARN.replace("123456789012", "123456789013"))
    installer.sts.assume_role.assert_not_called()


def test_generated_runtime_is_exact_existing_install_body():
    path = Path("platform/bootstrap-executor/install-connector.sh")
    source = Path("infrastructure/bootstrap/aws-connector-installer-v1.0.0/buildspec.yml").read_text()
    body = source.split('        test "$OPERATION" = "install-connector"\n', 1)[1].split("    finally:", 1)[0]
    expected = "\n".join(line[8:] if line.startswith("        ") else line for line in body.splitlines()) + "\n"
    assert path.read_text().endswith(expected)
    assert "bootstrap-migration-validator" not in path.read_text()


def test_secret_and_chart_real_access_precede_first_kubernetes_mutation():
    script = (Path(__file__).resolve().parents[1] / "platform/bootstrap-executor/install-connector.sh").read_text()
    mutate = script.index("patch deployment coredns")
    assert script.index("aws secretsmanager get-secret-value") < mutate
    assert script.index("/tmp/helm repo update argo") < mutate
    assert script.index("BOOTSTRAP_SECRET_AND_CHART_ACCESS_OK") < mutate
    assert "jq -erj '.connectorToken | select" in script


@pytest.mark.parametrize("response", [{}, {"tasks": []}, {"tasks": [{"taskArn": "wrong-arn"}]}])
def test_indeterminate_task_response_retains_attempt(monkeypatch, response):
    installer, clients = make_installer(monkeypatch)
    clients["ecs"].run_task.return_value = response
    result = start(installer)
    assert result["status"] == "REQUESTED"
    assert result["executionId"] is None
    assert result["failureCode"] == "BOOTSTRAP_EXECUTOR_START_UNVERIFIED"
    clients["secretsmanager"].delete_secret.assert_not_called()
    clients["codebuild"].start_build.assert_not_called()


@pytest.mark.parametrize("exit_code,reason,expected", [
    (44, None, "BOOTSTRAP_SECRET_ACCESS_FAILED"),
    (47, None, "BOOTSTRAP_CONNECTOR_ROLLOUT_FAILED"),
    (None, "CannotPullContainerError: private registry details", "BOOTSTRAP_EXECUTOR_IMAGE_PULL_FAILED"),
    (None, "ResourceInitializationError: private details", "BOOTSTRAP_EXECUTOR_INITIALIZATION_FAILED"),
])
def test_fargate_stage_errors_are_safe(monkeypatch, exit_code, reason, expected):
    installer, clients = make_installer(monkeypatch)
    clients["ecs"].describe_tasks.return_value = {"tasks": [{
        "taskArn": TASK_ARN, "clusterArn": BINDING["cluster"],
        "taskDefinitionArn": DEF_ARN, "lastStatus": "STOPPED",
        "stopCode": "TaskFailedToStart",
        "containers": [{"name": "bootstrap", "exitCode": exit_code, "reason": reason}],
    }]}
    assert installer.inspect_status(CLUSTER, {"configuration": CONFIG}, TASK_ARN) == {
        "executionId": TASK_ARN, "status": "FAILED", "failureCode": expected,
    }


@pytest.mark.parametrize("secret_removed,aws_result,expected,cleanup_count", [
    (0, 0, 44, 1), (0, 255, 44, 1), (1, 0, 44, 0),
])
def test_failure_trap_keeps_stage_and_only_attempt_secret(secret_removed, aws_result, expected, cleanup_count, tmp_path):
    import subprocess
    script = Path("platform/bootstrap-executor/install-connector.sh").read_text()
    trap_body = script.split("finish_bootstrap() {", 1)[1].split("trap finish_bootstrap EXIT", 1)[0]
    marker = tmp_path / "calls"
    secret = "arn:aws:secretsmanager:ap-south-1:123456789012:secret:navigan/connectors/CLU-" + "1"*32 + "/KCC-" + "2"*32 + "-Ab12Cd"
    mocked = f"""
set -eu
BOOTSTRAP_STAGE=44
BOOTSTRAP_SECRET_REMOVED={secret_removed}
SECRET_ARN='{secret}'
aws() {{ printf '%s\\n' "$*" >> '{marker}'; return {aws_result}; }}
rm() {{ :; }}
finish_bootstrap() {{{trap_body}
trap finish_bootstrap EXIT
exit 255
"""
    result = subprocess.run(["bash", "-c", mocked], text=True, capture_output=True)
    assert result.returncode == expected
    calls = marker.read_text().splitlines() if marker.exists() else []
    assert len(calls) == cleanup_count
    if calls:
        assert "delete-secret --secret-id " + secret in calls[0]
    assert secret not in result.stdout + result.stderr
