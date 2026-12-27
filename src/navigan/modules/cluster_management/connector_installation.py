"""Server-side orchestration for private-cluster connector installation."""
import json
import logging
import os
import re

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from navigan.shared.errors import ApiError
from . import fargate_executor

logger = logging.getLogger(__name__)


class ConnectorInstaller:
    """Place the credential in the customer account and start its private installer.

    The one-time credential is never returned to a UI and is never passed as a
    CodeBuild environment variable. The customer-side build receives only the
    Secrets Manager ARN and fetches the value using its own execution role.
    """

    def __init__(self, sts=None, secrets=None, client_factory=None):
        status_config = Config(connect_timeout=3, read_timeout=4,
                               retries={"mode": "standard", "total_max_attempts": 1})
        self.sts = sts or boto3.client("sts", config=status_config)
        self.secrets = secrets or boto3.client("secretsmanager", config=status_config)
        self.client_factory = client_factory or boto3.client

    def session(self, cluster, *, poll=False):
        external_id = self.secrets.get_secret_value(
            SecretId=cluster["external_id_secret_arn"]
        )["SecretString"]
        try:
            return self.sts.assume_role(
                RoleArn=cluster["provisioning_role_arn"],
                RoleSessionName=("NaviganStatus-" if poll else "NaviganConnector-") + cluster["cluster_id"][-20:],
                ExternalId=external_id,
                DurationSeconds=900 if poll else 1800,
            )["Credentials"]
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in {
                "AccessDenied", "AccessDeniedException",
            }:
                raise
            raise ApiError(
                409,
                "CONNECTOR_ROLE_ACCESS_DENIED",
                "AWS denied access to the customer provisioning role. "
                "Ask your cloud administrator to verify cross-account access before retrying.",
            ) from None

    def inspect_status(self, cluster, environment_snapshot, execution_id):
        """Read one registered installer in its customer account; never start it."""
        configuration = environment_snapshot.get("configuration") or {}
        if execution_id.startswith("arn:") and ":ecs:" in execution_id:
            return fargate_executor.inspect(self, cluster, configuration, execution_id)
        project = (configuration.get("connectorInstaller") or {}).get(
            "projectName"
        ) or "NaviganClusterInstaller"
        if not re.fullmatch(
            re.escape(project) + r":[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
            execution_id,
        ):
            raise ValueError("Registered installer execution does not match its project.")
        region = configuration["location"]["region"]
        role_parts = cluster["provisioning_role_arn"].split(":")
        partition, account = role_parts[1], role_parts[4]
        credentials = self.session(cluster, poll=True)
        codebuild = self.client_factory(
            "codebuild",
            region_name=region,
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"],
            config=Config(
                connect_timeout=3, read_timeout=4,
                retries={"mode": "standard", "total_max_attempts": 1},
            ),
        )
        result = codebuild.batch_get_builds(ids=[execution_id])
        builds = result.get("builds", [])
        if result.get("buildsNotFound") or len(builds) != 1:
            raise ValueError("Registered installer execution could not be verified.")
        build = builds[0]
        if (
            build.get("id") != execution_id
            or build.get("projectName") != project
            or build.get("arn") != f"arn:{partition}:codebuild:{region}:{account}:build/{execution_id}"
            or build.get("buildStatus") not in {
                "IN_PROGRESS", "SUCCEEDED", "FAILED", "FAULT", "STOPPED", "TIMED_OUT"
            }
        ):
            raise ValueError("Installer execution identity or state could not be verified.")
        # Deliberately exclude environment variables, credentials and command output.
        return {"executionId": execution_id, "status": build["buildStatus"]}

    def start(
        self,
        cluster,
        environment_snapshot,
        connector_id,
        token,
        system_repository,
        *, prepared=None,
    ):
        configuration = environment_snapshot.get("configuration") or {}
        account_id = cluster["provisioning_role_arn"].split(":")[4]
        partition = cluster["provisioning_role_arn"].split(":")[1]
        installer = configuration.get("connectorInstaller") or {}
        project_name = installer.get("projectName") or "NaviganClusterInstaller"
        service_role_arn = installer.get("serviceRoleArn") or (
            f"arn:{partition}:iam::{account_id}:role/NaviganClusterInstallerRole"
        )
        connector_image = os.environ.get("CONNECTOR_IMAGE_URI", "")
        api_base_url = os.environ.get("CONNECTOR_API_BASE_URL", "")
        tools_base_url = os.environ.get("PLATFORM_TOOLS_BASE_URL", "")
        if not connector_image or not api_base_url:
            raise ApiError(
                409,
                "CONNECTOR_INSTALLER_NOT_CONFIGURED",
                "Connector deployment artifacts are not configured for this Navigan environment.",
            )

        # A deployed executor is discovered using the account-bound role. Old
        # pinned environments can adopt Fargate without changing their version.
        # Explicit FARGATE installations never fall back to CodeBuild.
        mode = installer.get("executor", "AUTO")
        fargate = None
        if mode == "FARGATE" or (mode == "AUTO" and os.environ.get("CONNECTOR_FARGATE_ENABLED") == "true"):
            try:
                executor_credentials = fargate_executor.assume_executor(self, cluster, configuration)
            except ClientError as error:
                if mode == "FARGATE" or error.response.get("Error", {}).get("Code") not in {"AccessDenied", "AccessDeniedException"}:
                    raise ApiError(409, "BOOTSTRAP_EXECUTOR_ACCESS_DENIED",
                                   "The customer Fargate bootstrap execution role could not be assumed.") from None
                # Legacy environments have no executor role. No task was started.
            else:
                binding = fargate_executor.customer_binding(cluster, configuration)
                ecs = self.client_factory("ecs", **fargate_executor.client_options(configuration, executor_credentials))
                definition, subnets = fargate_executor.prepare(ecs, binding, configuration)
                fargate = (ecs, binding, definition, subnets)
                service_role_arn = binding["task_role"]
        credentials = executor_credentials if fargate else (prepared if prepared is not None else self.session(cluster))
        options = {
            "region_name": configuration["location"]["region"],
            "aws_access_key_id": credentials["AccessKeyId"],
            "aws_secret_access_key": credentials["SecretAccessKey"],
            "aws_session_token": credentials["SessionToken"],
            "config": Config(retries={"mode": "standard", "max_attempts": 8}),
        }
        customer_secrets = self.client_factory("secretsmanager", **options)
        customer_codebuild = None if fargate else self.client_factory("codebuild", **options)
        customer_eks = self.client_factory("eks", **options)
        customer_ec2 = self.client_factory("ec2", **options)
        try:
            installer_group = self._ensure_cluster_network(
                customer_eks,
                customer_ec2,
                cluster["cluster_name"],
                installer.get("securityGroupId"),
            )
            self._ensure_cluster_access(
                customer_eks,
                cluster["cluster_name"],
                service_role_arn,
                partition,
                cluster["cluster_id"],
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"}:
                raise ApiError(409, "BOOTSTRAP_CLUSTER_ACCESS_DENIED",
                               "AWS denied the approved EKS access or installer network setup.") from None
            raise
        secret_name = (
            f"navigan/connectors/{cluster['cluster_id']}/{connector_id}"
        )
        bootstrap_credentials = {
            "connectorToken": token,
            "githubToken": system_repository["token"],
            "githubTokenExpiresAt": system_repository.get("tokenExpiresAt"),
        }
        try:
            secret = customer_secrets.create_secret(
                Name=secret_name,
                Description="Navigan private cluster connector credential",
                SecretString=json.dumps(
                    bootstrap_credentials, sort_keys=True, separators=(",", ":")
                ),
                Tags=[
                    {"Key": "ManagedBy", "Value": "Navigan"},
                    {"Key": "NaviganClusterId", "Value": cluster["cluster_id"]},
                    {"Key": "NaviganConnectorId", "Value": connector_id},
                ],
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"AccessDenied", "AccessDeniedException", "DecryptionFailure", "EncryptionFailure", "KMSAccessDeniedException"}:
                raise ApiError(409, "BOOTSTRAP_SECRET_CREATE_DENIED",
                               "AWS rejected connector secret creation or encryption. Review customer Secrets Manager and KMS permissions.") from None
            raise
        payload = {
            "schemaVersion": "1.0",
            "clusterId": cluster["cluster_id"],
            "clusterName": cluster["cluster_name"],
            "connectorId": connector_id,
            "connectorSecretArn": secret["ARN"],
            "connectorImage": connector_image,
            "apiBaseUrl": api_base_url,
            "toolsBaseUrl": tools_base_url,
            "serviceRoleArn": service_role_arn,
            "systemRepositoryUrl": system_repository["url"],
            "systemRepositoryRevision": system_repository["revision"],
            "systemRepositoryCommit": system_repository["commit"],
        }
        if fargate:
            ecs, binding, definition, subnets = fargate
            try:
                execution_id = fargate_executor.run(ecs, binding, definition, subnets, installer_group, payload)
            except Exception as error:
                # AWS can accept RunTask before a timeout/malformed response.
                # Only explicit non-launch responses are safe to clean up and retry.
                code = error.response.get("Error", {}).get("Code") if isinstance(error, ClientError) else None
                definitive = isinstance(error, ApiError) or code in {
                    "AccessDeniedException", "AccessDenied", "ClientException", "LimitExceededException",
                    "PlatformTaskDefinitionIncompatibilityException", "ClusterNotFoundException",
                    "InvalidParameterException",
                }
                if not definitive:
                    # The existing repository persists REQUESTED with this exact
                    # connector/secret and no guessed ARN. BOOTSTRAPPING fences
                    # duplicate starts. Human reconciliation is required if no
                    # authenticated connector report ever arrives.
                    return {"executionId": None, "secretArn": secret["ARN"], "status": "REQUESTED",
                            "failureCode": fargate_executor.START_UNVERIFIED}
                try:
                    customer_secrets.delete_secret(SecretId=secret["ARN"], ForceDeleteWithoutRecovery=True)
                except Exception:
                    logger.warning("Rejected Fargate launch credential cleanup could not be verified.")
                    raise ApiError(409, "BOOTSTRAP_SECRET_CLEANUP_FAILED",
                                   "AWS rejected the task and temporary credential cleanup is unverified. Review the attempt in the customer account.") from None
                if isinstance(error, ApiError):
                    raise
                if code in {"AccessDenied", "AccessDeniedException"}:
                    raise ApiError(409, "BOOTSTRAP_EXECUTOR_START_DENIED",
                                   "AWS denied Fargate task launch. Review the customer controller permissions.") from None
                raise ApiError(409, "BOOTSTRAP_EXECUTOR_START_FAILED",
                               "AWS rejected the Fargate installer start. Review the customer ECS task configuration and capacity.") from None
            return {"executionId": execution_id, "secretArn": secret["ARN"], "status": "RUNNING"}
        try:
            build = customer_codebuild.start_build(
                projectName=project_name,
                environmentVariablesOverride=[
                    {
                        "name": "NAVIGAN_CONNECTOR_INSTALLATION",
                        "value": json.dumps(
                            payload, sort_keys=True, separators=(",", ":")
                        ),
                        "type": "PLAINTEXT",
                    }
                ],
            )["build"]
        except ClientError as error:
            customer_secrets.delete_secret(
                SecretId=secret["ARN"], ForceDeleteWithoutRecovery=True
            )
            if error.response.get("Error", {}).get("Code") == "AccountLimitExceededException":
                raise ApiError(
                    409,
                    "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED",
                    "AWS CodeBuild rejected the installer because an account or project limit "
                    "was reached. Check the configured compute type's concurrent build quota "
                    "in the customer account and Region. If capacity is zero, request a quota "
                    "increase from AWS. If capacity is busy, wait for the active builds to finish.",
                ) from None
            raise
        except Exception:
            customer_secrets.delete_secret(
                SecretId=secret["ARN"], ForceDeleteWithoutRecovery=True
            )
            raise
        return {
            "executionId": build["id"],
            "secretArn": secret["ARN"],
            "status": "RUNNING",
        }

    @staticmethod
    def _ensure_cluster_network(
        eks, ec2, cluster_name, configured_security_group_id
    ):
        cluster = eks.describe_cluster(name=cluster_name).get("cluster", {})
        network = cluster.get("resourcesVpcConfig") or {}
        vpc_id = network.get("vpcId")
        cluster_security_group_id = network.get("clusterSecurityGroupId")
        if not vpc_id or not cluster_security_group_id:
            raise ApiError(
                409,
                "CONNECTOR_INSTALLER_NETWORK_NOT_CONFIGURED",
                "The private EKS control-plane network could not be verified.",
            )

        if configured_security_group_id:
            response = ec2.describe_security_groups(
                GroupIds=[configured_security_group_id]
            )
        else:
            response = ec2.describe_security_groups(
                Filters=[
                    {"Name": "vpc-id", "Values": [vpc_id]},
                    {"Name": "tag:ManagedBy", "Values": ["Navigan"]},
                    {
                        "Name": "tag:Purpose",
                        "Values": ["PrivateClusterGitOpsBootstrap"],
                    },
                ]
            )

        candidates = []
        for group in response.get("SecurityGroups", []):
            tags = {
                item.get("Key"): item.get("Value")
                for item in group.get("Tags", [])
            }
            if (
                group.get("VpcId") == vpc_id
                and tags.get("ManagedBy") == "Navigan"
                and tags.get("Purpose")
                == "PrivateClusterGitOpsBootstrap"
            ):
                candidates.append(group["GroupId"])

        if len(candidates) != 1:
            raise ApiError(
                409,
                "CONNECTOR_INSTALLER_SECURITY_GROUP_INVALID",
                "Exactly one approved installer security group is required "
                "in the cluster VPC.",
            )

        installer_security_group_id = candidates[0]
        if installer_security_group_id == cluster_security_group_id:
            raise ApiError(
                409,
                "CONNECTOR_INSTALLER_SECURITY_GROUP_INVALID",
                "The installer and EKS control-plane security groups "
                "must be separate.",
            )

        try:
            ec2.authorize_security_group_ingress(
                GroupId=cluster_security_group_id,
                IpPermissions=[
                    {
                        "IpProtocol": "tcp",
                        "FromPort": 443,
                        "ToPort": 443,
                        "UserIdGroupPairs": [
                            {
                                "GroupId": installer_security_group_id,
                                "Description": (
                                    "Allow dedicated Navigan installer "
                                    "to reach private EKS API"
                                ),
                            }
                        ],
                    }
                ],
            )
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code != "InvalidPermission.Duplicate":
                raise
        return installer_security_group_id

    @staticmethod
    def _ensure_cluster_access(
        eks, cluster_name, role_arn, partition, cluster_id
    ):
        try:
            eks.describe_access_entry(
                clusterName=cluster_name, principalArn=role_arn
            )
        except eks.exceptions.ResourceNotFoundException:
            eks.create_access_entry(
                clusterName=cluster_name,
                principalArn=role_arn,
                type="STANDARD",
                tags={
                    "ManagedBy": "Navigan",
                    "NaviganClusterId": cluster_id,
                },
            )
        policy_arn = (
            f"arn:{partition}:eks::aws:cluster-access-policy/"
            "AmazonEKSClusterAdminPolicy"
        )
        associated = eks.list_associated_access_policies(
            clusterName=cluster_name, principalArn=role_arn
        ).get("associatedAccessPolicies", [])
        if not any(item.get("policyArn") == policy_arn for item in associated):
            eks.associate_access_policy(
                clusterName=cluster_name,
                principalArn=role_arn,
                policyArn=policy_arn,
                accessScope={"type": "cluster"},
            )

