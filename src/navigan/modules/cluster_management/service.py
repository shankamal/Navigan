import copy
import hashlib
import json
import re
import os
import uuid
from datetime import datetime, timezone
from pydantic import ValidationError
from navigan.shared.errors import ApiError
from .capabilities import storage_enrollment_blocks_changes
from .models import EbsCsiConfiguration
from .certification import certified
from .plan_policy import PROTECTED_MODULE, scope
from .repository import serialize
from .bootstrap_access import require_apply_access
from .provisioning import Provisioner
from .initial_correction import correct_initial_request, check_initial_capacity
from .github_app import GitHubApp
from .github_owner import OwnerSignIn
from .system_repository import EBS_STORAGE_APPLICATION, EBS_STORAGE_DIRECTORY, render_ebs_storage


TRANSITIONS = {
    "submit": ({"DRAFT", "REJECTED"}, "SUBMITTED", "CLOUD_ENGINEER"),
    "review": ({"SUBMITTED"}, "UNDER_REVIEW", "PLATFORM_ARCHITECT"),
    "approve": ({"SUBMITTED", "UNDER_REVIEW"}, "APPROVED", "PLATFORM_ARCHITECT"),
    "reject": ({"SUBMITTED", "UNDER_REVIEW"}, "REJECTED", "PLATFORM_ARCHITECT"),
}


def _approved_secret_reference(item, arn, name):
    # Match the reference formats accepted by the cluster setup selector.
    if isinstance(item, str):
        return item == arn
    if not isinstance(item, dict):
        return False
    reference = item.get("arn") or item.get("ARN") or item.get("secretArn")
    return reference == arn and item.get("name", item.get("secretName", name)) == name


def _validate_provisioning_access(body, function_arn, customer_id, account_id, contract, blueprint):
    # Only the Lambda runtime identifies the platform. The target region may differ.
    runtime = re.fullmatch(
        r"arn:(aws|aws-us-gov|aws-cn):lambda:([a-z0-9-]+):([0-9]{12}):"
        r"function:[A-Za-z0-9_-]+(?::[A-Za-z0-9_$-]+)?",
        function_arn if isinstance(function_arn, str) else "",
    )
    if not runtime:
        raise ApiError(503, "PROVISIONING_CONTEXT_UNAVAILABLE", "Cannot verify the provisioning account.")
    partition, region, platform = runtime.groups()
    role = body["provisioningRoleArn"]
    if not re.fullmatch(r"[0-9]{12}", account_id) or not role.startswith(
        f"arn:{partition}:iam::{account_id}:role/"
    ):
        raise ApiError(
            422,
            "PROVISIONING_ROLE_ACCOUNT_MISMATCH",
            "The provisioning role must belong to the approved environment AWS account.",
        )

    secret = body["externalIdSecretArn"]
    prefix = f"arn:{partition}:secretsmanager:{region}:{platform}:secret:navigan/provisioning/"
    if not secret.startswith(prefix):
        raise ApiError(
            422,
            "PROVISIONING_SECRET_ACCOUNT_MISMATCH",
            "Select the provisioning secret registered in the Navigan platform account and region.",
        )

    # Match the full ARN (including the Secrets Manager suffix) in the pinned revision.
    # A recreated secret with the same display name requires a new approval.
    path = secret.removeprefix(prefix)
    expected = f"{customer_id}/{account_id}/external-id"
    scoped = re.fullmatch(re.escape(expected) + r"-[a-zA-Z0-9]{6}", path) is not None
    references = contract.get("provisioningSecrets")
    if scoped and isinstance(references, list):
        name = f"navigan/provisioning/{expected}"
        if any(_approved_secret_reference(item, secret, name) for item in references):
            return
    elif "provisioningSecrets" not in contract:
        # Legacy blueprints pin the pair directly. Unscoped legacy names are
        # valid only for same-account deployments and never for another tenant path.
        pinned = (blueprint or {}).get("provisioning") or {}
        legacy = platform == account_id and re.fullmatch(r"[A-Za-z0-9_+=.@-]+", path)
        if (
            (scoped or legacy)
            and isinstance(pinned, dict)
            and pinned.get("roleArn") == role
            and pinned.get("externalIdSecretArn") == secret
        ):
            return
    raise ApiError(
        422,
        "PROVISIONING_SECRET_NOT_APPROVED",
        "Select the registered provisioning secret approved for this customer and target AWS account.",
    )


class Service:
    def __init__(self, repo, correlation, provisioner=None):
        self.repo, self.principal, self.correlation = repo, repo.principal, correlation
        self.provisioner = provisioner

    def reconcile_active_application_node_groups(self, cluster):
        configuration = copy.deepcopy(cluster["configuration"])
        groups = [
            item
            for item in configuration.get("nodeGroups", [])
            if isinstance(item, dict)
        ]
        names = {item.get("name") for item in groups}
        for node_group in self.repo.active_application_node_groups(
            cluster["cluster_id"]
        ):
            if node_group.get("name") not in names:
                groups.append(copy.deepcopy(node_group))
                names.add(node_group.get("name"))
        configuration["nodeGroups"] = groups
        cluster["configuration"] = configuration
        return cluster

    def create(self, body, *, function_arn=None):
        self.principal.require("CLOUD_ENGINEER")
        environment, snapshot = self.repo.active_environment_snapshot(
            body["environmentId"], body.get("environmentApprovedVersion")
        )
        approved = environment["approved_version"]
        baseline = (snapshot or {}).get("configuration") or {}
        account = baseline.get("account")
        account_id = str(account.get("accountId", "")) if isinstance(account, dict) else ""
        approved_blueprints = [
            item
            for item in baseline.get("clusters", [])
            if isinstance(item, dict)
        ]
        default_blueprints = [
            item
            for item in approved_blueprints
            if item.get("isDefault") is True
            or str(item.get("name", "")).lower() == "default"
        ]
        contract = (
            baseline.get("extensions", {}).get("provisioningContract", {})
            if isinstance(baseline.get("extensions"), dict)
            else {}
        )
        if not isinstance(contract, dict):
            raise ApiError(422, "PROVISIONING_SECRET_NOT_APPROVED", "Invalid provisioning contract.")
        ebs_csi = None
        if body.get("enableEbsCsi"):
            try:
                ebs_csi = EbsCsiConfiguration.model_validate(contract.get("ebsCsi"))
            except ValidationError:
                raise ApiError(422, "EBS_CSI_NOT_APPROVED",
                               "The approved environment must define EBS CSI versions and a dedicated controller role.") from None
            reserved_roles = {
                baseline.get("iam", {}).get(key, {}).get("roleArn")
                for key in ("clusterRole", "nodeRole")
            } | {body["provisioningRoleArn"]}
            if (f"::{account_id}:role/" not in ebs_csi.controllerRoleArn
                    or ebs_csi.controllerRoleArn in reserved_roles):
                raise ApiError(422, "EBS_CSI_CONTROLLER_ROLE_INVALID",
                               "The EBS CSI controller needs a dedicated role in the approved AWS account.")
            if ebs_csi.podIdentityAgentVersion is None:
                raise ApiError(422, "EBS_CSI_POD_IDENTITY_AGENT_REQUIRED",
                               "A new cluster requires an approved EKS Pod Identity Agent add-on version.")
        if len(default_blueprints) > 1 or (
            len(approved_blueprints) > 1 and not default_blueprints
        ):
            raise ApiError(
                422,
                "DEFAULT_CLUSTER_BLUEPRINT_AMBIGUOUS",
                "The approved environment must identify exactly one default cluster blueprint.",
            )
        blueprint = (
            default_blueprints[0]
            if default_blueprints
            else approved_blueprints[0]
            if len(approved_blueprints) == 1
            else None
        )
        expected_blueprint_name = (
            blueprint.get("name") if blueprint else "environment-default"
        )
        if body["blueprintName"] != expected_blueprint_name:
            raise ApiError(
                422,
                "CLUSTER_BLUEPRINT_NOT_APPROVED",
                "The approved cluster configuration changed. Reload the request and try again.",
            )
        _validate_provisioning_access(
            body, function_arn, environment["customer_id"], account_id, contract, blueprint
        )
        using_environment_default = blueprint is None
        if blueprint is None:
            blueprint = {
                "name": "environment-default",
                "endpointAccess": "PRIVATE",
                "nodeGroups": body["nodeGroups"],
            }
        contract_versions = contract.get("kubernetesVersions", [])
        allowed_versions = set()
        for value in contract_versions if isinstance(contract_versions, list) else []:
            if isinstance(value, str):
                allowed_versions.add(value)
                continue
            if not isinstance(value, dict):
                continue
            version = value.get("version")
            support = value.get("support")
            if isinstance(version, str) and support in {
                "STANDARD_SUPPORT",
                "EXTENDED_SUPPORT",
            }:
                allowed_versions.add(version)
        if not allowed_versions and isinstance(blueprint.get("kubernetesVersion"), str):
            allowed_versions.add(blueprint["kubernetesVersion"])
        if body["kubernetesVersion"] not in allowed_versions:
            raise ApiError(
                422,
                "KUBERNETES_VERSION_NOT_APPROVED",
                "Select a Kubernetes version from the approved environment contract.",
            )
        blueprint_endpoint_access = blueprint.get("endpointAccess", "PRIVATE")
        allowed_endpoint_access = {"PRIVATE"}
        if blueprint_endpoint_access == "PUBLIC_AND_PRIVATE":
            allowed_endpoint_access.add("PUBLIC_AND_PRIVATE")
        if body["endpointAccess"] not in allowed_endpoint_access:
            raise ApiError(
                422,
                "ENDPOINT_ACCESS_NOT_APPROVED",
                "The selected endpoint access is not permitted by this approved blueprint.",
            )
        blueprint_groups = blueprint.get("nodeGroups") or []
        if len(blueprint_groups) != 1:
            raise ApiError(
                422,
                "SYSTEM_NODE_GROUP_REQUIRED",
                "The approved cluster blueprint must define exactly one initial system node group.",
            )
        system_group = {
            **blueprint_groups[0],
            "purpose": "SYSTEM",
            "capacityType": "ON_DEMAND",
        }
        if system_group.get("managementMode", "MANAGED") != "MANAGED":
            raise ApiError(422, "SYSTEM_NODE_GROUP_REQUIRED", "New clusters require a managed system pool.")
        if using_environment_default:
            approved_instance_types = {
                (
                    item
                    if isinstance(item, str)
                    else item.get("instanceType")
                    if isinstance(item, dict)
                    else None
                )
                for item in contract.get("instanceTypes", [])
            }
            approved_instance_types.discard(None)
            if not approved_instance_types:
                raise ApiError(
                    422,
                    "ENVIRONMENT_CAPACITY_CATALOG_MISSING",
                    "The approved environment has no instance-type catalogue for cluster creation.",
                )
            if not set(system_group.get("instanceTypes", [])).issubset(
                approved_instance_types
            ):
                raise ApiError(
                    422,
                    "INSTANCE_TYPE_NOT_APPROVED",
                    "Select system capacity from the approved environment catalogue.",
                )
        if system_group.get("minSize", 0) < 2 or system_group.get("desiredSize", 0) < 2:
            raise ApiError(
                422,
                "SYSTEM_NODE_GROUP_CAPACITY_REQUIRED",
                "The approved system node group must keep at least two nodes ready.",
            )
        if any(
            instance_type.endswith((".nano", ".micro"))
            for instance_type in system_group.get("instanceTypes", [])
        ):
            raise ApiError(
                422,
                "SYSTEM_NODE_GROUP_INSTANCE_TYPE_UNSUPPORTED",
                "The EKS system node group cannot use nano or micro instance types.",
            )
        customer_slug = self._repository_slug(environment.get("customer_name") or environment["customer_id"])
        cluster_slug = self._repository_slug(body["clusterName"])
        repository_name = f"{customer_slug}-{cluster_slug}-system"[:100].rstrip("-")
        github_organization = body["githubOrganization"].lower()
        connection = self.repo.active_github_connection(
            environment["customer_id"], github_organization
        )
        configuration = {
            "blueprintName": body["blueprintName"],
            "kubernetesVersion": body["kubernetesVersion"],
            "endpointAccess": body["endpointAccess"],
            "nodeGroups": [system_group],
            **({"ebsCsi": ebs_csi.model_dump()} if ebs_csi is not None else {}),
            "platformBaseline": {
                "status": "PENDING",
                "installationMode": "AUTOMATIC",
                "readinessContract": "PLATFORM_COMPONENTS_V1",
                "requiredComponents": [
                    "connector",
                    "argocd",
                    "falco",
                    "prometheus",
                    "grafana",
                    "headlamp",
                ],
                "components": [
                    "connector",
                    "argocd",
                    "falco",
                    "prometheus",
                    "grafana",
                    "headlamp",
                ],
                "repository": {
                    "strategy": "PER_CLUSTER",
                    "provider": "GITHUB",
                    "organization": github_organization,
                    "name": repository_name,
                    "revisionPolicy": "SIGNED_IMMUTABLE",
                    "connectionStatus": "ACTIVE" if connection else "AUTHORIZATION_REQUIRED",
                    "ownerVerified": bool(connection),
                    **(
                        {"connectionId": connection["connection_id"]}
                        if connection
                        else {}
                    ),
                },
                "artifactPolicy": {
                    "approvedRegistryRequired": True,
                    "immutableDigestRequired": True,
                },
            },
            "tags": body.get("tags", {}),
        }
        now = datetime.now(timezone.utc)
        terraform_state_key = (
            f"customers/{environment['customer_id']}/environments/"
            f"{environment['environment_id']}/clusters/{body['clusterName']}/terraform.tfstate"
        )
        terraform_backend = {
            "bucket": os.environ.get("TERRAFORM_ARTIFACT_BUCKET"),
            "key": terraform_state_key,
            "region": os.environ.get("AWS_REGION"),
            "kmsKeyArn": os.environ.get("TERRAFORM_STATE_KMS_KEY_ARN"),
        }
        terraform_backend = (
            terraform_backend
            if all(terraform_backend.values())
            else None
        )
        row = {
            "cluster_id": "CLU-" + uuid.uuid4().hex,
            "customer_id": environment["customer_id"],
            "environment_id": environment["environment_id"],
            "environment_approved_version": approved,
            "platform": "EKS",
            "cluster_name": body["clusterName"],
            "description": body.get("description"),
            "configuration": configuration,
            "provisioning_role_arn": body["provisioningRoleArn"],
            "external_id_secret_arn": body["externalIdSecretArn"],
            "terraform_module_version": PROTECTED_MODULE,
            "terraform_state_key": terraform_state_key,
            "status": "DRAFT", "version": 1, "plan_artifact_key": None,
            "plan_sha256": None, "provider_execution_id": None,
            "execution_artifact_prefix": None, "outputs": {},
            "workflow": (
                {"terraformBackend": terraform_backend}
                if terraform_backend
                else {}
            ),
            "created_by": self.principal.user_id, "created_at": now,
            "updated_by": self.principal.user_id, "updated_at": now,
        }
        self.repo.save(row, create=True)
        self.repo.create_system_repository(
            row["cluster_id"],
            row["customer_id"],
            github_organization,
            repository_name,
        )
        self.repo.record(None, row, "ClusterCreated", body, self.correlation)
        return serialize(row)

    @staticmethod
    def _repository_slug(value):
        slug = re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")
        return slug or "cluster"

    def _github_request(self, identifier, body):
        cluster = self.repo.get(identifier, lock=True)
        if cluster["version"] != body["version"]:
            raise ApiError(409, "CONCURRENT_UPDATE", "Reload the latest cluster request.")
        if cluster["status"] not in {
            "SUBMITTED",
            "UNDER_REVIEW",
            "APPROVED",
            "ACTIVE",
            "BOOTSTRAP_FAILED",
        }:
            raise ApiError(
                409,
                "GITHUB_AUTHORIZATION_NOT_AVAILABLE",
                "GitHub organization authorization is available for a submitted, approved, active, or bootstrap-failed cluster.",
            )

        repository = cluster["configuration"].get("platformBaseline", {}).get("repository", {})
        if not repository.get("organization") or not repository.get("name"):
            raise ApiError(409, "SYSTEM_REPOSITORY_NOT_CONFIGURED", "Review the system repository settings.")
        return cluster, repository

    def _github_state(self, cluster, repository, state):
        # Store a request-bound digest in the single-use authorization table.
        scope = [
            "github-owner-v1", os.getenv("GITHUB_APP_ID"), os.getenv("GITHUB_APP_CLIENT_ID"),
            os.getenv("GITHUB_APP_CALLBACK_URL"), self.repo.principal.user_id,
            cluster["customer_id"], cluster["cluster_id"],
            cluster["version"], repository["organization"].lower(), repository["name"], state,
        ]
        return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()

    def begin_github_authorization(self, identifier, body, github_app=None):
        cluster, repository = self._github_request(identifier, body)
        if body.get("prepareRepository"):
            return self.prepare_github_repository(cluster, repository, github_app)
        login = OwnerSignIn.configured()
        flow = login.begin(github_app or GitHubApp(), repository["organization"])
        # The installation redirect is only a hint. Only the distinct OAuth
        # state can complete the flow, including for an existing installation.
        digest = self._github_state(cluster, repository, flow.get("ownerState", flow["state"]))
        details = self.repo.begin_github_authorization(cluster, digest)
        return {**details, **flow, "status": "AUTHORIZATION_REQUIRED", "expiresInSeconds": 900}

    def _verify_connected_github_repository(self, cluster, repository, connection, app):
        organization = repository["organization"]
        installation_id = connection["installation_id"]
        installed = app.installation(installation_id)
        OwnerSignIn.configured().validate_installation(installed, organization, installation_id)
        if installed["account"]["id"] != connection["permissions"]["_naviganOwner"]["organizationId"]:
            raise ApiError(409, "GITHUB_ORGANIZATION_MISMATCH", "Reconnect the approved organization.")
        self.repo.bind_system_repository_connection(cluster["cluster_id"], connection["connection_id"])
        verified = self._ensure_system_repository(cluster, installation_id, app)
        repository.update({
            "connectionId": connection["connection_id"],
            "connectionStatus": "ACTIVE",
            "ownerVerified": True,
            "status": "ACTIVE",
            "url": verified["html_url"],
            "accessVerifiedAt": datetime.now(timezone.utc).isoformat(),
        })

    def prepare_github_repository(self, cluster, repository, github_app=None):
        # Same governed authorize route and optimistic version check. This
        # prepares the repository only; it must not approve or start a plan.
        self.principal.require("PLATFORM_ARCHITECT")
        if cluster["status"] not in {"SUBMITTED", "UNDER_REVIEW"}:
            raise ApiError(409, "GITHUB_READINESS_NOT_AVAILABLE", "Repository preparation is available during architecture review.")
        if self.principal.user_id in {
            cluster["created_by"],
            cluster.get("workflow", {}).get("submitted", {}).get("by"),
            cluster.get("workflow", {}).get("initialCorrection", {}).get("by"),
        }:
            raise ApiError(403, "INDEPENDENT_REVIEW_REQUIRED", "The request author cannot review it.")
        connection = self.repo.active_github_connection(cluster["customer_id"], repository["organization"])
        if not connection:
            raise ApiError(409, "GITHUB_AUTHORIZATION_REQUIRED", "Connect the GitHub organization as its owner before preparing the repository.")
        old = copy.deepcopy(cluster)
        self._verify_connected_github_repository(cluster, repository, connection, github_app or GitHubApp())
        cluster["version"] += 1
        cluster["updated_by"] = self.principal.user_id
        cluster["updated_at"] = datetime.now(timezone.utc)
        self.repo.save(cluster)
        self.repo.record(old, cluster, "ClusterGitHubRepositoryVerified", {}, self.correlation)
        return serialize(cluster)

    def _ensure_system_repository(self, cluster, installation_id, app):
        identifier = cluster["cluster_id"]
        expected = cluster["configuration"]["platformBaseline"]["repository"]
        record = self.repo.system_repository(identifier, lock=True)
        if (record["organization_login"].casefold() != expected["organization"].casefold()
                or record["repository_name"] != expected.get("name")):
            raise ApiError(409, "SYSTEM_REPOSITORY_MISMATCH", "Review the registered system repository.")
        try:
            verified = app.ensure_private_repository(
                installation_id, record["organization_login"], record["repository_name"],
                registered=record.get("repository_id") is not None,
            )
        except ApiError as error:
            if error.code in {"GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED", "GITHUB_NEW_REPOSITORY_ACCESS_FAILED", "GITHUB_REPOSITORY_PROVISIONING_FAILED"}:
                # Only trusted, validated installation identity; never expose credentials or upstream bodies.
                organization = expected["organization"]
                if re.fullmatch(r"[A-Za-z0-9-]+", organization) and type(installation_id) is int and installation_id > 0:
                    raise ApiError(error.status, error.code, error.message, {
                        **error.details,
                        "githubSettingsUrl": f"https://github.com/organizations/{organization}/settings/installations/{installation_id}",
                    }) from None
            raise
        if record.get("repository_id") is not None and record["repository_id"] != verified["id"]:
            raise ApiError(409, "SYSTEM_REPOSITORY_MISMATCH", "The registered GitHub repository ID changed.")
        self.repo.mark_system_repository_active(identifier, verified)
        return verified

    def complete_github_authorization(self, identifier, body, github_app=None):
        cluster, repository = self._github_request(identifier, body)
        expected_organization = repository["organization"]
        digest = self._github_state(cluster, repository, body["state"])
        state = self.repo.lock_github_authorization(cluster, digest)
        login = OwnerSignIn.configured()
        app = github_app or GitHubApp()
        installation = app.installation(body["installationId"])
        login.validate_installation(installation, expected_organization, body["installationId"])
        proof = login.verify_owner(app, installation, body["state"], body["code"])
        # Record a scoped receipt alongside the granted permissions. Never persist
        # OAuth codes, user tokens, refresh tokens or the PKCE verifier.
        permissions = {**installation["permissions"], "_naviganOwner": {
            **proof, "customerId": cluster["customer_id"], "organization": expected_organization.lower(),
            "verifiedAt": datetime.now(timezone.utc).isoformat(),
        }}
        value = self.repo.complete_github_authorization(
            cluster,
            digest,
            state,
            body["installationId"],
            permissions,
        )
        old = copy.deepcopy(cluster)
        repository.update(
            {
                "connectionId": value["connectionId"],
                "connectionStatus": "ACTIVE",
                "ownerVerified": True,
            }
        )
        github_repository = self._ensure_system_repository(cluster, body["installationId"], app)
        repository.update(
            {
                "status": "ACTIVE",
                "url": github_repository["html_url"],
                "accessVerifiedAt": datetime.now(timezone.utc).isoformat(),
            }
        )
        if cluster["status"] == "APPROVED":
            _, snapshot = self.repo.active_environment_snapshot(
                cluster["environment_id"], cluster["environment_approved_version"]
            )
            build_id, prefix = self._start_initial_plan(cluster, snapshot)
            cluster["provider_execution_id"] = build_id
            cluster["execution_artifact_prefix"] = prefix
            cluster["plan_artifact_key"] = prefix + "/terraform.tfplan"
            cluster["plan_sha256"] = None
            cluster["status"] = "PLAN_RUNNING"
        cluster["version"] += 1
        cluster["updated_by"] = self.principal.user_id
        cluster["updated_at"] = datetime.now(timezone.utc)
        self.repo.save(cluster)
        self.repo.record(
            old,
            cluster,
            "ClusterGitHubOrganizationAuthorized",
            {"installationId": value["installationId"]},
            self.correlation,
        )
        return {**value, "clusterVersion": cluster["version"]}

    def _plan_target(self, row):
        # A pre-release request can have an old plan without ever having been
        # provisioned. Keep the DB pin until the new, create-only plan passes.
        if (
            row.get("terraform_module_version") != "1.0.0"
            or row.get("platform") != "EKS"
            or row.get("status") not in {"APPROVED", "PLAN_READY", "FAILED"}
            or row.get("outputs") != {}
            or row["configuration"].get("systemNodeGroupMigration")
            or row["workflow"].get("ebsCsiEnrollment")
            or not row["workflow"].get("approved")
            or scope(row["configuration"])[0] != "managed"
            or self.repo.only_initial_planning(row["cluster_id"]) is not True
        ):
            return row
        return {**row, "terraform_module_version": PROTECTED_MODULE, "initial_module_upgrade": True}

    def _start_initial_plan(self, row, snapshot):
        target = self._plan_target(row)
        build_id, prefix = (self.provisioner or Provisioner()).start("plan", target, snapshot)
        row["workflow"]["currentExecution"] = {
            "mode": "plan", "buildId": build_id,
            **({"initialModuleUpgrade": True} if target.get("initial_module_upgrade") else {}),
            "startedBy": self.principal.user_id, "startedAt": datetime.now(timezone.utc).isoformat(),
        }
        row["workflow"]["certification"] = {"status": "PENDING"}
        row["workflow"].pop("bootstrapAccess", None)
        return build_id, prefix

    @staticmethod
    def after_ordinary_replan(row):
        workflow = row.get("workflow") or {}
        last = workflow.get("lastExecution") or {}
        return (
            row.get("platform") == "EKS" and row.get("terraform_module_version") == PROTECTED_MODULE
            and row.get("outputs") == {} and not workflow.get("currentExecution")
            and not workflow.get("nodeGroupRecovery") and not workflow.get("lastNodeGroupRecovery")
            and last.get("mode") == "plan" and bool(last.get("buildId"))
            and last["buildId"] == row.get("provider_execution_id")
            and (row["status"] == "FAILED" or (row["status"] == "PLAN_READY" and not certified(row)))
        )

    def _recovery(self, row, snapshot, action, body):
        """Only the selected catalogue type may change, and only after verified apply."""
        workflow = row["workflow"]
        intent = workflow.get("nodeGroupRecovery")
        selected = body.get("recoveryInstanceType")
        digest = body.get("recoveryPlanSha256")
        if action == "plan":
            if not selected or digest or not (body.get("comments") or "").strip():
                raise ApiError(422, "RECOVERY_REVIEW_REQUIRED", "Choose a replacement type and explain the recovery.")
        elif not intent or selected or not digest or digest != row.get("plan_sha256"):
            raise ApiError(409, "RECOVERY_PLAN_CHANGED", "Confirm the exact current recovery plan hash.")
        if self.principal.user_id in {row["created_by"], workflow.get("submitted", {}).get("by")}:
            raise ApiError(403, "INDEPENDENT_REVIEW_REQUIRED", "The request author cannot approve recovery.")
        config = row["configuration"]
        baseline = snapshot["configuration"]
        groups = config.get("nodeGroups") or []
        group = groups[0] if len(groups) == 1 else {}
        types = group.get("instanceTypes") or []
        denied = ApiError(409, "RECOVERY_UNAVAILABLE", "Recovery requires a failed initial managed system group.")
        if (
            row.get("platform") != "EKS" or row.get("terraform_module_version") != PROTECTED_MODULE
            or row.get("outputs") != {} or workflow.get("currentExecution") or not workflow.get("approved")
            or workflow.get("ebsCsiEnrollment") or workflow.get("lastNodeGroupRecovery")
            or config.get("systemNodeGroupMigration") or config.get("ebsCsi") or baseline.get("clusters")
            or config.get("blueprintName") != "environment-default" or config.get("endpointAccess") != "PRIVATE"
            or scope(config)[0] != "managed" or len(types) != 1 or group.get("purpose") != "SYSTEM"
            or group.get("capacityType") != "ON_DEMAND" or group.get("minSize", 0) < 2
            or not group["minSize"] <= group.get("desiredSize", 0) <= group.get("maxSize", 0)
        ):
            raise denied
        # Plan attempts overwrite the current execution fields. Resolve the original
        # failure under lock on every request. Never trust a client retry hint.
        failed = self.repo.failed_initial_apply(row["cluster_id"])
        if not failed or not re.fullmatch("[0-9a-f]{64}", failed["failedPlanSha256"]):
            raise denied
        binding = {**failed, "group": group["name"], "fromType": types[0]}
        if intent is not None:
            if any(intent.get(key) != value for key, value in binding.items()):
                raise denied
        elif not self.after_ordinary_replan(row):
            last = workflow.get("lastExecution") or {}
            if (
                row["status"] != "FAILED" or last.get("mode") != "apply" or last.get("status") != "FAILED"
                or last.get("buildId") != failed["failedBuildId"]
                or row.get("provider_execution_id") != failed["failedBuildId"]
                or row.get("execution_artifact_prefix") != failed["failedPrefix"]
                or row.get("plan_sha256") != failed["failedPlanSha256"]
                or last.get("completedAt") != failed["failedAt"]
            ):
                raise denied
        contract = (baseline.get("extensions") or {}).get("provisioningContract") or {}
        approved = {item if isinstance(item, str) else item.get("instanceType")
                    for item in contract.get("instanceTypes", []) if isinstance(item, (str, dict))}
        target = selected or intent["toType"]
        if target == types[0] or target not in approved or target.endswith((".nano", ".micro")):
            raise ApiError(422, "INSTANCE_TYPE_NOT_APPROVED", "Choose a different type from the pinned catalogue.")
        if action == "plan":
            workflow["nodeGroupRecovery"] = {
                **binding, "toType": target, "requestedBy": self.principal.user_id,
                "requestedAt": datetime.now(timezone.utc).isoformat(),
            }

    def change(self, identifier, action, body, *, function_arn=None):
        row = self.repo.get(identifier, lock=True)
        if row["version"] != body["version"]:
            raise ApiError(409, "CONCURRENT_UPDATE", "Reload the latest cluster request.")
        if body.get("correctionInstanceType") or body.get("environmentApprovedVersion") is not None:
            if action != "update":
                raise ApiError(422, "INVALID_CORRECTION_ACTION", "Correct through the cluster request editor.")
            self.principal.require("CLOUD_ENGINEER")
            return correct_initial_request(self, row, body, function_arn, _validate_provisioning_access)
        recovery = bool(body.get("recoveryInstanceType") or body.get("recoveryPlanSha256")
                        or (action in {"plan", "apply"} and row["workflow"].get("nodeGroupRecovery")))
        if recovery and (action not in {"plan", "apply"} or body.get("storageAction") or body.get("storagePlanSha256")):
            raise ApiError(422, "INVALID_RECOVERY_ACTION", "Recovery must be a separate plan or apply action.")
        storage = row.get("workflow", {}).get("ebsCsiEnrollment", {})
        if body.get("storageAction"):
            if action != "plan":
                raise ApiError(422, "INVALID_STORAGE_ACTION", "Storage enrollment starts from the plan action.")
            return self.change_storage_enrollment(row, body)
        if action == "apply" and storage.get("status") == "PLAN_READY":
            return self.change_storage_enrollment(row, body)
        if storage_enrollment_blocks_changes(row):
            raise ApiError(409, "EBS_CSI_CHANGE_IN_PROGRESS", "Resolve the storage enrollment before other cluster changes.")
        old = copy.deepcopy(row)
        if action == "update":
            self.principal.require("CLOUD_ENGINEER")
            if row["status"] not in {"DRAFT", "REJECTED"}:
                raise ApiError(409, "INVALID_STATUS_TRANSITION", "Only draft or rejected requests can be edited.")
            if body.get("clusterName") is not None:
                row["cluster_name"] = body["clusterName"]
            if body.get("description") is not None:
                row["description"] = body["description"]
        elif action in TRANSITIONS:
            states, target, role = TRANSITIONS[action]
            self.principal.require(role)
            if row["status"] not in states:
                raise ApiError(409, "INVALID_STATUS_TRANSITION", "Action is not allowed in the current status.")
            submitted = row.get("workflow", {}).get("submitted", {}).get("by")
            if action in {"review", "approve", "reject"} and self.principal.user_id in {
                row["created_by"], submitted,
                row.get("workflow", {}).get("initialCorrection", {}).get("by"),
            }:
                raise ApiError(403, "INDEPENDENT_REVIEW_REQUIRED", "The request author cannot review it.")
            if action == "reject" and not body.get("reason"):
                raise ApiError(422, "REASON_REQUIRED", "Provide a rejection reason.")
            _, approved_snapshot = self.repo.active_environment_snapshot(
                row["environment_id"], row["environment_approved_version"]
            )
            if action == "submit":
                check_initial_capacity(row, approved_snapshot["configuration"])
            # Repository readiness is checked before recording approval. The
            # plan and apply remain governed, independent decisions.
            if action == "approve":
                repository_configuration = (
                    row.get("configuration", {})
                    .get("platformBaseline", {})
                    .get("repository", {})
                )
                organization = repository_configuration.get("organization")
                if organization:
                    connection = self.repo.active_github_connection(
                        row["customer_id"], organization
                    )
                    if not connection:
                        raise ApiError(409, "GITHUB_AUTHORIZATION_REQUIRED", "Connect the GitHub organization as its owner before approval.")
                    self._verify_connected_github_repository(
                        row, repository_configuration, connection, GitHubApp(),
                    )
            row["status"] = target
            field = {"submit": "submitted", "review": "reviewStarted", "approve": "approved", "reject": "rejected"}[action]
            row["workflow"][field] = {
                "by": self.principal.user_id, "at": datetime.now(timezone.utc).isoformat(),
                "reason": body.get("reason"), "comments": body.get("comments"),
            }
            if action == "approve":
                _, snapshot = self.repo.active_environment_snapshot(
                    row["environment_id"], row["environment_approved_version"]
                )
                build_id, prefix = self._start_initial_plan(row, snapshot)
                row["provider_execution_id"] = build_id
                row["execution_artifact_prefix"] = prefix
                row["plan_artifact_key"] = prefix + "/terraform.tfplan"
                row["plan_sha256"] = None
                row["status"] = "PLAN_RUNNING"
        elif action in {"plan", "apply", "stop", "start", "delete"}:
            self.principal.require("PLATFORM_ARCHITECT")
            expected = {
                "plan": {"FAILED", "PLAN_READY"},
                "apply": {"PLAN_READY"},
                "stop": {"ACTIVE"},
                "start": {"STOPPED"},
                "delete": {"ACTIVE", "STOPPED", "FAILED"},
            }[action]
            if row["status"] not in expected:
                raise ApiError(409, "INVALID_STATUS_TRANSITION", f"{action} is not allowed in the current status.")
            if action == "delete" and not body.get("reason"):
                raise ApiError(422, "REASON_REQUIRED", "Provide a deletion reason.")
            if action == "apply":
                if not certified(row):
                    raise ApiError(
                        409,
                        "PLAN_NOT_CERTIFIED",
                        "Terraform validation and security checks must pass before apply.",
                    )
            if recovery:
                environment, snapshot = self.repo.pinned_environment_snapshot(
                    row["environment_id"], row["environment_approved_version"]
                )
                if (environment.get("customer_id") != row["customer_id"]
                        or environment.get("status") != "ACTIVE" or environment.get("customer_status") != "ACTIVE"):
                    raise ApiError(409, "ENVIRONMENT_NOT_ACTIVE", "Recovery requires an active customer and environment.")
                self._recovery(row, snapshot, action, body)
            else:
                snapshot = self.provisioning_environment(row)
            if (
                action == "plan"
                and row["configuration"].get("systemNodeGroupMigration")
            ):
                row = self.reconcile_active_application_node_groups(row)
            if action == "apply":
                require_apply_access(self.repo, row, function_arn)
            target = self._plan_target(row) if action == "plan" else row
            build_id, prefix = (self.provisioner or Provisioner()).start(action, target, snapshot)
            row["provider_execution_id"] = build_id
            row["execution_artifact_prefix"] = prefix
            row["workflow"]["currentExecution"] = {
                "mode": action,
                **({"kind": "SYSTEM_NODE_GROUP_RECOVERY"} if recovery else {}),
                **({"initialModuleUpgrade": True} if target.get("initial_module_upgrade") else {}),
                "buildId": build_id,
                "startedBy": self.principal.user_id,
                "startedAt": datetime.now(timezone.utc).isoformat(),
            }
            row["status"] = {
                "plan": "PLAN_RUNNING",
                "apply": "APPLYING",
                "stop": "STOPPING",
                "start": "STARTING",
                "delete": "DELETING",
            }[action]
            if action == "plan":
                row["workflow"].pop("bootstrapAccess", None)
                row["plan_artifact_key"] = prefix + "/terraform.tfplan"
                row["plan_sha256"] = None
                row["workflow"]["certification"] = {"status": "PENDING"}
        else:
            raise ApiError(404, "ACTION_NOT_FOUND", "Cluster action not found.")
        row["version"] += 1
        row["updated_by"], row["updated_at"] = self.principal.user_id, datetime.now(timezone.utc)
        self.repo.save(row)
        self.repo.record(old, row, "Cluster" + action.title(), body, self.correlation)
        return serialize(row)

    def provisioning_environment(self, cluster, storage_settings=None, storage_approval=None):
        _, snapshot = self.repo.pinned_environment_snapshot(
            cluster["environment_id"], cluster["environment_approved_version"]
        )
        if storage_settings is None:
            enrollment = cluster.get("workflow", {}).get("ebsCsiEnrollment", {})
            if enrollment.get("status") != "COMPLETE":
                return snapshot
            storage_settings = cluster["configuration"]["ebsCsi"]
            _, storage_approval = self.repo.pinned_environment_snapshot(
                cluster["environment_id"], enrollment["environmentApprovedVersion"]
            )
        baseline = snapshot["configuration"]
        approved = storage_approval["configuration"]
        if any(baseline.get(key, {}).get(field) != approved.get(key, {}).get(field)
               for key, field in (("account", "accountId"), ("location", "region"))):
            raise ApiError(409, "EBS_CSI_ENVIRONMENT_MISMATCH", "Storage approval must match the cluster account and region.")
        settings = self.approved_storage_settings(approved)
        if any(settings[key] != storage_settings[key] for key in ("addonVersion", "controllerRoleArn")) or (
            storage_settings["podIdentityAgentVersion"] is not None
            and settings["podIdentityAgentVersion"] != storage_settings["podIdentityAgentVersion"]
        ):
            raise ApiError(409, "EBS_CSI_APPROVAL_CHANGED", "Storage configuration differs from the approved environment.")
        snapshot = copy.deepcopy(snapshot)
        contract = snapshot["configuration"].setdefault("extensions", {}).setdefault("provisioningContract", {})
        contract["ebsCsi"] = storage_settings
        return snapshot

    @staticmethod
    def approved_storage_settings(baseline):
        settings = (baseline.get("extensions") or {}).get("provisioningContract") or {}
        try:
            return EbsCsiConfiguration.model_validate(settings.get("ebsCsi")).model_dump()
        except ValidationError:
            raise ApiError(422, "EBS_CSI_NOT_APPROVED",
                           "Approve an environment revision with EBS CSI settings first.") from None

    def prepare_storage_gitops(self, cluster, body, github_app=None):
        if cluster["version"] != body["version"]:
            raise ApiError(409, "CONCURRENT_UPDATE", "Reload the latest cluster request.")
        if (
            cluster["platform"] != "EKS"
            or cluster["status"] != "ACTIVE"
            or not cluster.get("terraform_state_key")
            or not cluster["configuration"].get("ebsCsi")
        ):
            raise ApiError(
                409, "EBS_CSI_GITOPS_UNAVAILABLE",
                "Complete EBS CSI provisioning on this active managed cluster first.",
            )
        repository = self.repo.system_repository_access(cluster["cluster_id"])
        if repository["customer_id"] != cluster["customer_id"]:
            raise ApiError(409, "SYSTEM_REPOSITORY_MISMATCH", "The system repository belongs to another customer.")
        manifests = render_ebs_storage(repository["repository_url"], repository["default_branch"])
        review = (github_app or GitHubApp()).prepare_storage_review(
            repository,
            manifests,
            application_path=EBS_STORAGE_APPLICATION,
            storage_directory=EBS_STORAGE_DIRECTORY,
        )
        if cluster["workflow"].get("ebsCsiGitOps") != review:
            old = copy.deepcopy(cluster)
            cluster["workflow"]["ebsCsiGitOps"] = review
            cluster["version"] += 1
            cluster["updated_by"] = self.principal.user_id
            cluster["updated_at"] = datetime.now(timezone.utc)
            self.repo.save(cluster)
            self.repo.record(old, cluster, "ClusterEbsCsiGitOpsChecked", review, self.correlation)
        return serialize(cluster)

    def change_storage_enrollment(self, cluster, body):
        self.principal.require("PLATFORM_ARCHITECT")
        old = copy.deepcopy(cluster)
        old_storage = cluster["workflow"].get("ebsCsiEnrollment", {})
        now = datetime.now(timezone.utc)
        requested = body.get("storageAction")
        if requested == "cancel":
            if (
                old_storage.get("status") not in {"PLAN_READY", "FAILED"}
                or old_storage.get("applyAttempted")
            ):
                raise ApiError(409, "EBS_CSI_CANCEL_UNAVAILABLE", "Only a storage plan that has never been applied can be cancelled.")
            cluster["status"] = "ACTIVE"
            cluster["workflow"]["ebsCsiEnrollment"] = {**old_storage, "status": "CANCELLED"}
            cluster["workflow"].pop("certification", None)
            cluster["plan_artifact_key"] = None
            cluster["plan_sha256"] = None
            event = "ClusterEbsCsiPlanCancelled"
        else:
            enrollment = copy.deepcopy(old_storage)
            if requested == "enable":
                if (
                    cluster["status"] not in {"ACTIVE", "PLAN_READY"}
                    or (cluster["status"] == "PLAN_READY" and old_storage.get("status") != "PLAN_READY")
                    or cluster["platform"] != "EKS" or not cluster.get("terraform_state_key")
                    or cluster["configuration"].get("ebsCsi")
                ):
                    raise ApiError(409, "EBS_CSI_ENROLLMENT_UNAVAILABLE", "Storage enrollment needs an eligible Terraform-managed EKS cluster.")
                if self.repo.storage_enrollment_blocked(cluster["cluster_id"]):
                    raise ApiError(409, "CLUSTER_CHANGE_IN_PROGRESS", "Complete the active node group or upgrade operation first.")
                if not str(body.get("reason") or "").strip():
                    raise ApiError(422, "REASON_REQUIRED", "Provide a reason for enabling storage.")
                environment, approved = self.repo.active_environment_snapshot(cluster["environment_id"])
                settings = self.approved_storage_settings(approved["configuration"])
                for key in ("approvedBy", "approvedAt", "approvedPlanSha256", "addonsToCreate", "failedPhase"):
                    enrollment.pop(key, None)
                enrollment.update({
                    "environmentApprovedVersion": environment["approved_version"],
                    "configuration": settings,
                    "requestedBy": self.principal.user_id,
                    "requestedAt": now.isoformat(),
                    "status": "PLAN_RUNNING",
                })
                mode, event = "storage-plan", "ClusterEbsCsiPlanRequested"
            else:
                certification = cluster["workflow"].get("certification", {})
                digest = cluster.get("plan_sha256")
                if (
                    cluster["status"] != "PLAN_READY" or old_storage.get("status") != "PLAN_READY"
                    or not certified(cluster, storage=True) or not digest
                    or certification.get("planSha256") != digest or body.get("storagePlanSha256") != digest
                    or not cluster.get("plan_artifact_key")
                ):
                    raise ApiError(409, "PLAN_NOT_CERTIFIED", "A certified storage enrollment plan is required.")
                _, approved = self.repo.active_environment_snapshot(
                    cluster["environment_id"], enrollment["environmentApprovedVersion"]
                )
                settings = enrollment["configuration"]
                enrollment.update({
                    "status": "APPLYING", "applyAttempted": True,
                    "approvedBy": self.principal.user_id, "approvedPlanSha256": digest,
                    "approvedAt": now.isoformat(),
                })
                mode, event = "storage-apply", "ClusterEbsCsiApplyRequested"
            snapshot = self.provisioning_environment(cluster, settings, approved)
            execution = self.reconcile_active_application_node_groups(copy.deepcopy(cluster))
            execution["configuration"]["ebsCsi"] = settings
            execution["terraform_module_version"] = "1.1.0"
            build_id, prefix = (self.provisioner or Provisioner()).start(mode, execution, snapshot)
            cluster["status"] = enrollment["status"]
            cluster["provider_execution_id"] = build_id
            cluster["execution_artifact_prefix"] = prefix
            cluster["workflow"]["ebsCsiEnrollment"] = enrollment
            cluster["workflow"]["currentExecution"] = {
                "mode": mode, "buildId": build_id,
                "startedBy": self.principal.user_id, "startedAt": now.isoformat(),
            }
            if mode == "storage-plan":
                cluster["workflow"]["certification"] = {"status": "PENDING"}
                cluster["plan_artifact_key"] = prefix + "/terraform.tfplan"
                cluster["plan_sha256"] = None
        cluster["version"] += 1
        cluster["updated_by"], cluster["updated_at"] = self.principal.user_id, now
        self.repo.save(cluster)
        self.repo.record(old, cluster, event, body, self.correlation)
        return serialize(cluster)

    def create_node_group_request(self, cluster_id, body):
        if not self.principal.roles.intersection(
            {"CLOUD_ENGINEER", "PLATFORM_ADMINISTRATOR"}
        ):
            raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
        cluster = self.repo.get(cluster_id, lock=True)
        if cluster["status"] != "ACTIVE":
            raise ApiError(
                409,
                "CLUSTER_NOT_READY",
                "Application node groups can be requested only for an active cluster.",
            )
        node_group = body["nodeGroup"]
        existing = {
            item.get("name")
            for item in cluster["configuration"].get("nodeGroups", [])
            if isinstance(item, dict)
        }
        if node_group["name"] in existing:
            raise ApiError(
                409,
                "NODE_GROUP_NAME_EXISTS",
                "A node group with this name already exists.",
            )
        now = datetime.now(timezone.utc)
        row = {
            "request_id": "KNG-" + uuid.uuid4().hex,
            "cluster_id": cluster_id,
            "customer_id": cluster["customer_id"],
            "node_group": node_group,
            "reason": body["reason"],
            "status": "DRAFT",
            "version": 1,
            "plan_artifact_key": None,
            "plan_sha256": None,
            "provider_execution_id": None,
            "execution_artifact_prefix": None,
            "workflow": {},
            "created_by": self.principal.user_id,
            "created_at": now,
            "updated_by": self.principal.user_id,
            "updated_at": now,
        }
        self.repo.save_node_group_request(row, create=True)
        self.repo.record_node_group_request(
            None, row, "ClusterNodeGroupRequestCreated", self.correlation
        )
        return serialize(row)

    def migrate_system_node_group(self, cluster_id, body):
        if not self.principal.roles.intersection(
            {"PLATFORM_ARCHITECT", "PLATFORM_ADMINISTRATOR"}
        ):
            raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
        cluster = self.repo.get(cluster_id, lock=True)
        if storage_enrollment_blocks_changes(cluster):
            raise ApiError(409, "EBS_CSI_CHANGE_IN_PROGRESS", "Resolve storage enrollment before changing node groups.")
        if cluster["version"] != body["version"]:
            raise ApiError(409, "CONCURRENT_UPDATE", "Reload the latest cluster request.")
        if cluster["status"] != "ACTIVE":
            raise ApiError(
                409,
                "CLUSTER_NOT_READY",
                "The cluster must be active before its system node group is migrated.",
            )
        cluster = self.reconcile_active_application_node_groups(cluster)
        configuration = copy.deepcopy(cluster["configuration"])
        groups = [
            item
            for item in configuration.get("nodeGroups", [])
            if isinstance(item, dict)
        ]
        legacy_name = body["legacyNodeGroupName"]
        target = body["targetNodeGroup"]
        legacy = next((item for item in groups if item.get("name") == legacy_name), None)
        if not legacy:
            raise ApiError(
                404,
                "LEGACY_NODE_GROUP_NOT_FOUND",
                "The legacy node group is not recorded in this cluster.",
            )
        legacy_index = groups.index(legacy)
        explicitly_system = [
            item for item in groups if item.get("purpose") == "SYSTEM"
        ]
        legacy_is_system = legacy.get("purpose") == "SYSTEM" or (
            legacy_index == 0
            and legacy.get("purpose") in {None, ""}
            and not explicitly_system
        )
        if not legacy_is_system:
            raise ApiError(
                409,
                "LEGACY_NODE_GROUP_NOT_SYSTEM",
                "Only the recorded legacy system node group can be retired.",
            )
        if any(item.get("name") == target["name"] for item in groups):
            raise ApiError(
                409,
                "TARGET_NODE_GROUP_ALREADY_RECORDED",
                "The target system node group is already recorded in this cluster.",
            )
        configuration["nodeGroups"] = [
            target if item.get("name") == legacy_name else item for item in groups
        ]
        configuration["systemNodeGroupMigration"] = {
            "targetNodeGroupName": target["name"],
            "legacyNodeGroupName": legacy_name,
            "status": "PLANNING",
            "requestedBy": self.principal.user_id,
            "requestedAt": datetime.now(timezone.utc).isoformat(),
            "reason": body["reason"],
        }
        old = copy.deepcopy(cluster)
        cluster["configuration"] = configuration
        snapshot = self.provisioning_environment(cluster)
        build_id, prefix = (self.provisioner or Provisioner()).start(
            "plan", cluster, snapshot
        )
        cluster["provider_execution_id"] = build_id
        cluster["execution_artifact_prefix"] = prefix
        cluster["plan_artifact_key"] = prefix + "/terraform.tfplan"
        cluster["plan_sha256"] = None
        cluster["workflow"]["currentExecution"] = {
            "mode": "plan",
            "kind": "SYSTEM_NODE_GROUP_MIGRATION",
            "buildId": build_id,
            "startedBy": self.principal.user_id,
            "startedAt": datetime.now(timezone.utc).isoformat(),
        }
        cluster["status"] = "PLAN_RUNNING"
        cluster["version"] += 1
        cluster["updated_by"] = self.principal.user_id
        cluster["updated_at"] = datetime.now(timezone.utc)
        self.repo.save(cluster)
        self.repo.record(
            old,
            cluster,
            "ClusterSystemNodeGroupMigrationRequested",
            body,
            self.correlation,
        )
        return serialize(cluster)

    @staticmethod
    def node_group_execution_cluster(cluster, request):
        value = copy.deepcopy(cluster)
        configuration = copy.deepcopy(cluster["configuration"])
        configuration["nodeGroups"] = [
            *configuration.get("nodeGroups", []),
            request["node_group"],
        ]
        value["configuration"] = configuration
        value["application_group"] = request["node_group"]["name"]
        value["plan_artifact_key"] = request.get("plan_artifact_key")
        value["plan_sha256"] = request.get("plan_sha256")
        value["provider_execution_id"] = request.get("provider_execution_id")
        value["execution_artifact_prefix"] = request.get("execution_artifact_prefix")
        value["workflow"]["certification"] = request["workflow"].get("certification")
        return value

    def change_node_group_request(self, cluster_id, request_id, action, body):
        cluster = self.repo.get(cluster_id, lock=True)
        if action in {"approve", "apply", "retry"} and storage_enrollment_blocks_changes(cluster):
            raise ApiError(409, "EBS_CSI_CHANGE_IN_PROGRESS", "Resolve storage enrollment before changing node groups.")
        request = self.repo.get_node_group_request(cluster_id, request_id, lock=True)
        if request["version"] != body["version"]:
            raise ApiError(
                409, "CONCURRENT_UPDATE", "Reload the latest node-group request."
            )
        old = copy.deepcopy(request)
        now = datetime.now(timezone.utc)
        if action == "submit":
            if not self.principal.roles.intersection(
                {"CLOUD_ENGINEER", "PLATFORM_ADMINISTRATOR"}
            ):
                raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
            if request["status"] not in {"DRAFT", "REJECTED"}:
                raise ApiError(
                    409, "INVALID_STATUS_TRANSITION", "Request cannot be submitted."
                )
            request["status"] = "SUBMITTED"
            request["workflow"]["submitted"] = {
                "by": self.principal.user_id,
                "at": now.isoformat(),
                "comments": body.get("comments"),
            }
        elif action == "approve":
            if not self.principal.roles.intersection(
                {"PLATFORM_ARCHITECT", "PLATFORM_ADMINISTRATOR"}
            ):
                raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
            if request["status"] != "SUBMITTED":
                raise ApiError(
                    409, "INVALID_STATUS_TRANSITION", "Request cannot be approved."
                )
            if self.principal.user_id == request["created_by"]:
                raise ApiError(
                    403,
                    "INDEPENDENT_REVIEW_REQUIRED",
                    "The request author cannot approve it.",
                )
            snapshot = self.provisioning_environment(cluster)
            execution_cluster = self.node_group_execution_cluster(cluster, request)
            build_id, prefix = (self.provisioner or Provisioner()).start(
                "plan", execution_cluster, snapshot
            )
            request["status"] = "PLAN_RUNNING"
            request["provider_execution_id"] = build_id
            request["execution_artifact_prefix"] = prefix
            request["plan_artifact_key"] = prefix + "/terraform.tfplan"
            request["plan_sha256"] = None
            request["workflow"]["approved"] = {
                "by": self.principal.user_id,
                "at": now.isoformat(),
                "comments": body.get("comments"),
            }
        elif action == "reject":
            if not self.principal.roles.intersection(
                {"PLATFORM_ARCHITECT", "PLATFORM_ADMINISTRATOR"}
            ):
                raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
            if request["status"] != "SUBMITTED":
                raise ApiError(
                    409, "INVALID_STATUS_TRANSITION", "Request cannot be rejected."
                )
            if not body.get("reason"):
                raise ApiError(422, "REASON_REQUIRED", "Provide a rejection reason.")
            if self.principal.user_id == request["created_by"]:
                raise ApiError(
                    403,
                    "INDEPENDENT_REVIEW_REQUIRED",
                    "The request author cannot reject it.",
                )
            request["status"] = "REJECTED"
            request["workflow"]["rejected"] = {
                "by": self.principal.user_id,
                "at": now.isoformat(),
                "reason": body["reason"],
            }
        elif action == "apply":
            if not self.principal.roles.intersection(
                {"PLATFORM_ARCHITECT", "PLATFORM_ADMINISTRATOR"}
            ):
                raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
            if request["status"] != "PLAN_READY":
                raise ApiError(
                    409, "INVALID_STATUS_TRANSITION", "Request is not ready to apply."
                )
            if not certified(self.node_group_execution_cluster(cluster, request)):
                raise ApiError(
                    409,
                    "PLAN_NOT_CERTIFIED",
                    "Terraform validation and security checks must pass before apply.",
                )
            snapshot = self.provisioning_environment(cluster)
            execution_cluster = self.node_group_execution_cluster(cluster, request)
            build_id, prefix = (self.provisioner or Provisioner()).start(
                "apply", execution_cluster, snapshot
            )
            request["status"] = "APPLYING"
            request["provider_execution_id"] = build_id
            request["execution_artifact_prefix"] = prefix
            request["workflow"]["currentExecution"] = {
                "mode": "apply",
                "buildId": build_id,
                "startedBy": self.principal.user_id,
                "startedAt": now.isoformat(),
            }
        elif action == "retry":
            if not self.principal.roles.intersection(
                {"PLATFORM_ARCHITECT", "PLATFORM_ADMINISTRATOR"}
            ):
                raise ApiError(403, "FORBIDDEN", "This operation is not permitted for your role.")
            workflow = request["workflow"]
            certification_failed = (
                request["status"] == "PLAN_READY"
                and not certified(self.node_group_execution_cluster(cluster, request))
            )
            if request["status"] != "FAILED" and not certification_failed:
                raise ApiError(
                    409,
                    "INVALID_STATUS_TRANSITION",
                    "Only a failed node-group request or a plan that failed certification can be retried.",
                )
            if certification_failed:
                approved_by = workflow.get("approved", {}).get("by")
                if not approved_by or approved_by == request["created_by"]:
                    raise ApiError(
                        403, "INDEPENDENT_REVIEW_REQUIRED",
                        "An independent approval must be recorded before regenerating this plan.",
                    )
                if cluster["status"] != "ACTIVE":
                    raise ApiError(
                        409, "CLUSTER_NOT_READY",
                        "The cluster must be active before regenerating the plan.",
                    )
            snapshot = self.provisioning_environment(cluster)
            execution_cluster = self.node_group_execution_cluster(cluster, request)
            build_id, prefix = (self.provisioner or Provisioner()).start(
                "plan", execution_cluster, snapshot
            )
            request["status"] = "PLAN_RUNNING"
            request["provider_execution_id"] = build_id
            request["execution_artifact_prefix"] = prefix
            request["plan_artifact_key"] = prefix + "/terraform.tfplan"
            request["plan_sha256"] = None
            workflow["certification"] = {"status": "PENDING"}
            workflow["currentExecution"] = {
                "mode": "plan",
                "buildId": build_id,
                "startedBy": self.principal.user_id,
                "startedAt": now.isoformat(),
                "retryOf": old.get("provider_execution_id"),
            }
        else:
            raise ApiError(404, "ACTION_NOT_FOUND", "Node-group action not found.")
        request["version"] += 1
        request["updated_by"] = self.principal.user_id
        request["updated_at"] = now
        self.repo.save_node_group_request(request)
        self.repo.record_node_group_request(
            old,
            request,
            "ClusterNodeGroupRequest" + action.title(),
            self.correlation,
        )
        return serialize(request)
