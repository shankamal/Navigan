"""Customer-account, on-demand ECS installer adapter.

The separate customer controller role avoids altering existing provisioning
policies. Only the secret reference and nonsecret install metadata enter ECS.
"""
import json
import re

from botocore.config import Config

from navigan.shared.errors import ApiError


CLUSTER = "NaviganBootstrap"
FAMILY = "NaviganPlatformBootstrap"
CONTAINER = "bootstrap"
# Reserved exit codes emitted by the shared installer body. Only these fixed
# codes (not AWS reason strings, task overrides or logs) are exposed.
STAGE_FAILURES = {
    41: "BOOTSTRAP_TOOL_DOWNLOAD_FAILED",
    42: "BOOTSTRAP_EKS_ACCESS_FAILED",
    43: "BOOTSTRAP_SYSTEM_NODES_NOT_READY",
    44: "BOOTSTRAP_SECRET_ACCESS_FAILED",
    45: "BOOTSTRAP_CHART_ACCESS_FAILED",
    46: "BOOTSTRAP_PLATFORM_INSTALL_FAILED",
    47: "BOOTSTRAP_CONNECTOR_ROLLOUT_FAILED",
    48: "BOOTSTRAP_SECRET_CLEANUP_FAILED",
}
START_UNVERIFIED = "BOOTSTRAP_EXECUTOR_START_UNVERIFIED"


class StartUnverified(RuntimeError):
    """The launch may have succeeded; preserve the attempt and its credential."""


def customer_binding(cluster, configuration):
    partition, account = (cluster["provisioning_role_arn"].split(":")[i] for i in (1, 4))
    region = configuration["location"]["region"]
    prefix = f"arn:{partition}:ecs:{region}:{account}"
    return {
        "cluster": f"{prefix}:cluster/{CLUSTER}",
        "task_prefix": f"{prefix}:task/{CLUSTER}/",
        "definition_prefix": f"{prefix}:task-definition/{FAMILY}:",
        "controller": f"arn:{partition}:iam::{account}:role/NaviganBootstrapExecutorRole-{region}",
        "task_role": f"arn:{partition}:iam::{account}:role/NaviganBootstrapTaskRole-{region}",
        "execution_role": f"arn:{partition}:iam::{account}:role/NaviganBootstrapExecutionRole-{region}",
    }


def assume_executor(installer, cluster, configuration, *, poll=False):
    binding = customer_binding(cluster, configuration)
    external_id = installer.secrets.get_secret_value(
        SecretId=cluster["external_id_secret_arn"]
    )["SecretString"]
    return installer.sts.assume_role(
        RoleArn=binding["controller"],
        RoleSessionName=("NaviganStatus-" if poll else "NaviganConnector-") + cluster["cluster_id"][-20:],
        ExternalId=external_id,
        DurationSeconds=900,
    )["Credentials"]


def client_options(configuration, credentials, *, poll=False):
    return {
        "region_name": configuration["location"]["region"],
        "aws_access_key_id": credentials["AccessKeyId"],
        "aws_secret_access_key": credentials["SecretAccessKey"],
        "aws_session_token": credentials["SessionToken"],
        "config": Config(
            connect_timeout=3 if poll else 5, read_timeout=4 if poll else 10,
            retries={"mode": "standard", "total_max_attempts": 1 if poll else 3},
        ),
    }


def prepare(client, binding, configuration):
    """Resolve the active customer-owned task revision before any secret is created."""
    definition = client.describe_task_definition(taskDefinition=FAMILY)["taskDefinition"]
    definition_arn = definition.get("taskDefinitionArn", "")
    containers = definition.get("containerDefinitions", [])
    if (
        not re.fullmatch(re.escape(binding["definition_prefix"]) + r"[1-9][0-9]*", definition_arn)
        or definition.get("status") != "ACTIVE"
        or "FARGATE" not in definition.get("requiresCompatibilities", [])
        or definition.get("networkMode") != "awsvpc"
        or definition.get("taskRoleArn") != binding["task_role"]
        or definition.get("executionRoleArn") != binding["execution_role"]
        or len(containers) != 1
        or containers[0].get("name") != CONTAINER
        or not re.search(r"@sha256:[a-f0-9]{64}$", containers[0].get("image", ""))
    ):
        raise ApiError(409, "BOOTSTRAP_EXECUTOR_INVALID",
                       "The customer Fargate installer task definition is not ready.")
    network = configuration.get("network") or {}
    subnets = list(dict.fromkeys(
        entry["subnetId"] for entry in network.get("nodeSubnets", [])
        if isinstance(entry, dict) and entry.get("subnetId") and entry.get("type") != "PUBLIC"
    ))
    if not subnets or len(subnets) > 16 or any(not re.fullmatch(r"subnet-[a-f0-9]+", s) for s in subnets):
        raise ApiError(409, "CONNECTOR_INSTALLER_NETWORK_NOT_CONFIGURED",
                       "Select approved private node subnets for the Fargate installer.")
    return definition_arn, subnets


def run(client, binding, definition, subnets, group_id, payload):
    result = client.run_task(
        cluster=binding["cluster"],
        taskDefinition=definition,
        launchType="FARGATE",
        count=1,
        clientToken=payload["connectorId"],
        startedBy=payload["connectorId"],
        networkConfiguration={"awsvpcConfiguration": {
            "subnets": subnets, "securityGroups": [group_id],
            "assignPublicIp": "DISABLED",
        }},
        overrides={"containerOverrides": [{
            "name": CONTAINER,
            "environment": [{
                "name": "NAVIGAN_CONNECTOR_INSTALLATION",
                "value": json.dumps(payload, sort_keys=True, separators=(",", ":")),
            }],
        }]},
    )
    tasks = result.get("tasks", [])
    if not tasks and result.get("failures"):
        raise ApiError(409, "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED",
                       "AWS did not launch the Fargate installer. Check Fargate capacity, subnet IPs and task configuration in the customer Region.")
    if not tasks:
        raise StartUnverified("No definitive ECS launch result")
    task_arn = tasks[0].get("taskArn", "")
    if len(tasks) != 1 or not re.fullmatch(re.escape(binding["task_prefix"]) + r"[a-f0-9]{32}", task_arn):
        # An unrecognized response may still have launched a task. Do not delete
        # its credential or fall back to CodeBuild.
        raise StartUnverified("Unexpected ECS task identity")
    return task_arn


def inspect(installer, cluster, configuration, execution_id):
    binding = customer_binding(cluster, configuration)
    if not re.fullmatch(re.escape(binding["task_prefix"]) + r"[a-f0-9]{32}", execution_id):
        raise ValueError("Registered Fargate execution does not match its customer account and cluster.")
    credentials = assume_executor(installer, cluster, configuration, poll=True)
    client = installer.client_factory("ecs", **client_options(configuration, credentials, poll=True))
    response = client.describe_tasks(cluster=binding["cluster"], tasks=[execution_id])
    tasks = response.get("tasks", [])
    if response.get("failures") or len(tasks) != 1:
        raise ValueError("Registered Fargate execution could not be verified.")
    task = tasks[0]
    if (
        task.get("taskArn") != execution_id
        or task.get("clusterArn") != binding["cluster"]
        or not re.fullmatch(re.escape(binding["definition_prefix"]) + r"[1-9][0-9]*", task.get("taskDefinitionArn", ""))
    ):
        raise ValueError("Fargate execution identity could not be verified.")
    status = task.get("lastStatus")
    if status == "STOPPED":
        containers = [c for c in task.get("containers", []) if c.get("name") == CONTAINER]
        state = "SUCCEEDED" if len(containers) == 1 and containers[0].get("exitCode") == 0 else "FAILED"
    elif status in {"PROVISIONING", "PENDING", "ACTIVATING", "RUNNING", "DEACTIVATING", "STOPPING", "DEPROVISIONING"}:
        state = "IN_PROGRESS"
    else:
        raise ValueError("Unknown Fargate execution state.")
    result = {"executionId": execution_id, "status": state}
    if status == "STOPPED" and state == "FAILED" and len(containers) == 1:
        stage = STAGE_FAILURES.get(containers[0].get("exitCode"))
        if stage:
            result["failureCode"] = stage
        elif task.get("stopCode") == "TaskFailedToStart":
            # No raw AWS reason: it can contain environment details.
            reason = str(containers[0].get("reason") or "")
            if reason.startswith("CannotPullContainerError:"):
                result["failureCode"] = "BOOTSTRAP_EXECUTOR_IMAGE_PULL_FAILED"
            elif reason.startswith("ResourceInitializationError:"):
                result["failureCode"] = "BOOTSTRAP_EXECUTOR_INITIALIZATION_FAILED"
            else:
                result["failureCode"] = "BOOTSTRAP_EXECUTOR_START_FAILED"
    return result
