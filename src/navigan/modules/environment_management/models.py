from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class CreateEnvironment(Model):
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)
    cloudProvider: Literal["AWS", "AZURE", "GCP", "OCI"]
    kubernetesDistribution: Literal["EKS", "AKS", "GKE", "OKE"]
    environmentName: str = Field(min_length=1, max_length=150)
    environmentType: str = Field(min_length=1, max_length=50)
    description: str = Field(default="", max_length=4000)
    configurationSchemaVersion: str = "1.0"
    configuration: dict[str, Any] = Field(default_factory=dict)


class UpdateEnvironment(Model):
    environmentName: str | None = Field(default=None, min_length=1, max_length=150)
    environmentType: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=4000)
    configurationSchemaVersion: str | None = None
    configuration: dict[str, Any] | None = None
    version: int = Field(gt=0)
    changeReason: str | None = Field(default=None, max_length=2000)


class Action(Model):
    version: int = Field(gt=0)
    reason: str | None = Field(default=None, max_length=2000)
    reasonCode: str | None = Field(default=None, max_length=100)
    comments: str | None = Field(default=None, max_length=4000)
    status: Literal["SUSPENDED", "ACTIVE", "DEACTIVATED"] | None = None


class AwsDiscoveryRequest(Model):
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)
    accountId: str = Field(pattern=r"^[0-9]{12}$")
    roleArn: str = Field(
        pattern=r"^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/(?:[A-Za-z0-9+=,.@_-]+/)*NaviganDiscoveryRole$",
        max_length=2048,
    )
    externalId: str = Field(min_length=2, max_length=1224, pattern=r"^[A-Za-z0-9+=,.@:/_-]+$")
    regions: list[str] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def matching_account_and_regions(self):
        if f"::{self.accountId}:role/" not in self.roleArn:
            raise ValueError("Role ARN must belong to the supplied AWS account.")
        if len(set(self.regions)) != len(self.regions) or any(
            not __import__("re").fullmatch(r"^[a-z]{2}(?:-gov)?-[a-z]+-[1-9][0-9]?$", region)
            for region in self.regions
        ):
            raise ValueError("Use distinct valid AWS region codes.")
        return self


class BlueprintReadinessRequest(Model):
    kubernetesDistribution: Literal["EKS", "AKS", "GKE", "OKE"]
    configuration: dict[str, Any]


class CreateBootstrapRemediation(Model):
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)
    accountId: str = Field(pattern=r"^[0-9]{12}$")
    region: str = Field(pattern=r"^[a-z]{2}(?:-gov)?-[a-z]+-[1-9][0-9]?$", max_length=32)
    discoveryRoleArn: str = Field(
        pattern=r"^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/(?:[A-Za-z0-9+=,.@_-]+/)*NaviganDiscoveryRole$",
        max_length=2048,
    )
    missingResources: list[
        Literal[
            "EKS_CLUSTER_ROLE", "EKS_NODE_ROLE", "KMS_KEY",
            "PROVISIONING_ROLE", "EXTERNAL_ID_SECRET", "KUBERNETES_VERSIONS",
        ]
    ] = Field(min_length=1, max_length=10)
    requestedActions: list[
        Literal[
            "CREATE_EKS_CLUSTER_ROLE", "CREATE_EKS_NODE_ROLE", "CREATE_KMS_KEY",
            "CREATE_PROVISIONING_ROLE", "REGISTER_EXTERNAL_ID_SECRET",
            "REPAIR_DISCOVERY_PERMISSIONS",
        ]
    ] = Field(min_length=1, max_length=10)
    desiredResources: dict[str, str] = Field(default_factory=dict)
    dedicatedApply: bool = Field(default=False, strict=True)
    dedicatedEnvironment: str | None = Field(default=None, min_length=1, max_length=150)
    dedicatedConnectionId: str | None = Field(default=None, pattern=r"^CAC-[a-f0-9]{32}$")
    confirmed: Literal[True]

    @model_validator(mode="after")
    def matching_account(self):
        if f"::{self.accountId}:role/" not in self.discoveryRoleArn:
            raise ValueError("Discovery role ARN must belong to the supplied AWS account.")
        if self.dedicatedApply and not self.dedicatedEnvironment:
            raise ValueError("Dedicated execution requires an environment and verified connection.")
        if (self.dedicatedEnvironment is None) != (self.dedicatedConnectionId is None):
            raise ValueError("Specify both the environment and verified connection for a dedicated plan.")
        if self.dedicatedEnvironment is not None:
            from .bootstrap_contract import dedicated_scope
            dedicated_scope(self.model_dump())
        if len(set(self.missingResources)) != len(self.missingResources):
            raise ValueError("Missing resources must be unique.")
        if len(set(self.requestedActions)) != len(self.requestedActions):
            raise ValueError("Requested actions must be unique.")
        allowed = {
            "EKS_CLUSTER_ROLE",
            "EKS_NODE_ROLE",
            "KMS_KEY",
            "PROVISIONING_ROLE",
            "EXTERNAL_ID_SECRET",
        }
        if set(self.desiredResources) - allowed:
            raise ValueError("Unsupported desired resource type.")
        if set(self.desiredResources) - set(self.missingResources):
            raise ValueError("Every desired resource must be included in missing resources.")
        expected_actions = {
            "EKS_CLUSTER_ROLE": "CREATE_EKS_CLUSTER_ROLE",
            "EKS_NODE_ROLE": "CREATE_EKS_NODE_ROLE",
            "KMS_KEY": "CREATE_KMS_KEY",
            "PROVISIONING_ROLE": "CREATE_PROVISIONING_ROLE",
            "EXTERNAL_ID_SECRET": "REGISTER_EXTERNAL_ID_SECRET",
            "KUBERNETES_VERSIONS": "REPAIR_DISCOVERY_PERMISSIONS",
        }
        supplied = dict(zip(self.missingResources, self.requestedActions))
        if len(self.missingResources) != len(self.requestedActions) or any(
            supplied.get(resource) != expected_actions[resource]
            for resource in self.missingResources
        ):
            raise ValueError("Requested actions must correspond to missing resources.")
        import re
        role_name = re.compile(r"^[A-Za-z0-9+=,.@_-]{1,64}$")
        general_name = re.compile(r"^[A-Za-z0-9/_+=.@-]{1,128}$")
        for resource, name in self.desiredResources.items():
            pattern = role_name if resource.endswith("_ROLE") else general_name
            if not pattern.fullmatch(name):
                raise ValueError("Desired resource names contain unsupported characters.")
            if resource == "PROVISIONING_ROLE" and name != "NaviganProvisioningRole":
                raise ValueError("The provisioning role must be named NaviganProvisioningRole.")
        return self


class BootstrapRemediationDecision(Model):
    version: int = Field(gt=0)
    reason: str | None = Field(default=None, max_length=2000)


class VerifyBootstrapRemediation(Model):
    version: int = Field(gt=0)
    externalId: str = Field(
        min_length=2,
        max_length=1224,
        pattern=r"^[A-Za-z0-9+=,.@:/_-]+$",
    )


class RegisteredAwsDiscoveryRequest(Model):
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)
    connectionId: str = Field(pattern=r"^CAC-[a-f0-9]{32}$")
    regions: list[str] = Field(min_length=1, max_length=5)
    inventoryOnly: bool = Field(
        default=False, description="Read inventory without registering a provisioning External ID."
    )

    @model_validator(mode="after")
    def valid_regions(self):
        if len(set(self.regions)) != len(self.regions) or any(
            not __import__("re").fullmatch(r"^[a-z]{2}-[a-z]+-[1-9][0-9]?$", region)
            for region in self.regions
        ):
            raise ValueError("Use distinct valid AWS region codes.")
        return self


class CreateCloudConnection(Model):
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)
    accountId: str = Field(pattern=r"^[0-9]{12}$")
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-[1-9][0-9]?$", max_length=32)
    acknowledgeFreePlan: bool = False
    mode: Literal["GUIDED", "ADOPT"]
    externalId: str | None = Field(
        default=None, min_length=2, max_length=1224, pattern=r"^[A-Za-z0-9+=,.@:/_-]+$", json_schema_extra={"writeOnly": True}
    )

    @model_validator(mode="after")
    def authorized_mode(self):
        if (self.mode == "ADOPT") != (self.externalId is not None):
            raise ValueError("Only existing authorized roles require the original discovery External ID.")
        return self


class VerifyCloudConnection(Model):
    acknowledgeFreePlan: bool = False
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)


class OffboardCloudConnection(Model):
    customerId: str = Field(pattern=r"^CUS-[A-Za-z0-9-]+$", max_length=50)
    action: Literal["PREVIEW", "REQUEST", "APPROVE", "REJECT", "COMPLETE"]
    planDigest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    reason: str | None = Field(default=None, min_length=3, max_length=500)
    revocationConfirmed: bool = False

    @model_validator(mode="after")
    def valid_action(self):
        if self.action in {"REQUEST", "APPROVE"} and not self.planDigest:
            raise ValueError("Review the plan digest before proceeding.")
        if self.action in {"REQUEST", "REJECT", "COMPLETE"} and not (self.reason or "").strip():
            raise ValueError("Provide a reason or revocation evidence reference.")
        if self.revocationConfirmed != (self.action == "COMPLETE"):
            raise ValueError("Confirm customer access revocation only when completing offboarding.")
        return self
