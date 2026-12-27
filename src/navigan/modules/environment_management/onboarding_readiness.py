"""Evidence-only AWS onboarding assessment, built from the existing discovery session.

No permission inference from resource presence, no writes and no customer CodeBuild
dependency. Candidate VPC/cluster checks remain pending until a selection exists.
"""

from math import isfinite

from botocore.config import Config

from navigan.shared.errors import ApiError


FARGATE_VCPU_REQUIRED = 2  # NaviganPlatformBootstrap task definition: CPU 2048.
SERVICE_LINKED_ROLES = {
    "EKS": "aws-service-role/eks.amazonaws.com/AWSServiceRoleForAmazonEKS",
    "EKS_NODEGROUP": "aws-service-role/eks-nodegroup.amazonaws.com/AWSServiceRoleForAmazonEKSNodegroup",
    "AUTOSCALING": "aws-service-role/autoscaling.amazonaws.com/AWSServiceRoleForAutoScaling",
    "ECS": "aws-service-role/ecs.amazonaws.com/AWSServiceRoleForECS",
}
FARGATE_ROLE_NAMES = (
    "NaviganBootstrapExecutorRole",
    "NaviganBootstrapTaskRole",
    "NaviganBootstrapExecutionRole",
)


def verify_discovery_identity(body, identity, session_name):
    partition = body["roleArn"].split(":")[1]
    role_name = body["roleArn"].rsplit("/", 1)[-1]
    expected = f"arn:{partition}:sts::{body['accountId']}:assumed-role/{role_name}/{session_name}"
    if identity.get("Account") != body["accountId"]:
        raise ApiError(422, "AWS_ACCOUNT_MISMATCH", "The discovery role resolved to another AWS account.")
    if identity.get("Arn") != expected:
        raise ApiError(
            422,
            "AWS_DISCOVERY_IDENTITY_MISMATCH",
            "AWS did not return the expected discovery role session.",
        )


def _check(code, group, scope, status, message, action, region=None, vpc_id=None):
    result = {
        "code": code,
        "group": group,
        "scope": scope,
        "status": status,
        "message": message,
        "action": action,
    }
    if region is not None:
        result["region"] = region
    if vpc_id is not None:
        result["vpcId"] = vpc_id
    return result


def _account_plan(session, account_id, partition):
    """One bounded, advisory read on the already assumed customer identity."""
    if partition != "aws":
        return None
    try:
        plan = session.client(
            "freetier",
            region_name="us-east-1",
            config=Config(connect_timeout=1, read_timeout=2, retries={"total_max_attempts": 1}),
        ).get_account_plan_state()
        if (
            plan.get("accountId") == account_id
            and plan.get("accountPlanType") in {"FREE", "PAID"}
            and plan.get("accountPlanStatus") in {"ACTIVE", "EXPIRED", "NOT_STARTED"}
        ):
            return plan["accountPlanType"], plan["accountPlanStatus"]
    except Exception:
        # Do not return AWS exception bodies, billing credits or credential material.
        pass
    return None


def _quota_value(quotas, service, name=None):
    values = [
        q.get("value")
        for q in quotas
        if q.get("serviceCode") == service and (name is None or q.get("quotaName") == name)
    ]
    if len(values) == 1 and type(values[0]) in (float, int) and isfinite(values[0]) and values[0] >= 0:
        return values[0]
    return None


def assess_onboarding(snapshot, role_inventory, session, customer_id, *, dependency_evidence=None):
    """Distinguish observed facts from unknowns and confirmed blockers.

    The inventory is bounded, so absence is not proof of absence. Observed IAM
    resources do not establish effective permissions. No 'ready' conclusion.
    """
    account_id = snapshot["account"]["accountId"]
    partition = snapshot["roleArn"].split(":")[1]
    iam_prefix = f"arn:{partition}:iam::{account_id}:role/"
    # Compare exact ARNs from the bounded IAM list. ListRoles does not prove
    # resource ownership, full trust or effective permissions.
    roles = {r.get("Arn"): r for r in role_inventory if isinstance(r, dict)}
    checks = [
        _check(
            "DISCOVERY_IDENTITY_VERIFIED",
            "Identity & trust",
            "ACCOUNT",
            "VERIFIED",
            "AWS confirmed the connected account and discovery role session.",
            "Keep the authorized discovery account and role binding.",
        ),
    ]
    for role_type in ("CLUSTER", "NODE"):
        found = any(
            r.get("roleType") == role_type
            and r.get("eligibility") == "READY"
            and str(r.get("roleArn", "")).startswith(iam_prefix)
            for r in snapshot["iamRoles"]
        )
        checks.append(
            _check(
                f"EKS_{role_type}_ROLE_INVENTORY",
                "Identity & trust",
                "ACCOUNT",
                "OBSERVED" if found else "UNKNOWN",
                f"At least one eligible EKS {role_type.lower()} role was observed."
                if found
                else f"No verified EKS {role_type.lower()} role was found in bounded discovery.",
                "Select a verified role and check its effective permissions for the approved plan.",
            )
        )
    provisioning = iam_prefix + "NaviganProvisioningRole" in roles
    checks.append(
        _check(
            "PROVISIONING_ROLE_INVENTORY",
            "Identity & trust",
            "ACCOUNT",
            "OBSERVED" if provisioning else "UNKNOWN",
            "The expected provisioning role ARN was observed; ownership is not proven."
            if provisioning
            else "The expected provisioning role ARN was not observed in bounded discovery.",
            "Review the exact tenant binding, External ID, provisioning and validation trust.",
        )
    )
    checks.append(
        _check(
            "PROVISIONING_EFFECTIVE_ACCESS",
            "Identity & trust",
            "ACCOUNT",
            "UNKNOWN",
            "Provisioning, controller and status session permissions are not proven by discovery.",
            "Verify actual scoped sessions and effective policies, including boundaries and SCPs.",
        )
    )
    checks.append(
        _check(
            "PROVISIONING_SECRET_REFERENCE",
            "Secrets & encryption",
            "ACCOUNT",
            "OBSERVED" if snapshot["provisioningSecrets"] else "UNKNOWN",
            "A provisioning External ID reference was discovered."
            if snapshot["provisioningSecrets"]
            else "No provisioning External ID reference was found in bounded discovery.",
            "Verify the tenant-bound secret reference and role assumption; never expose the secret.",
        )
    )
    for code, path in SERVICE_LINKED_ROLES.items():
        present = iam_prefix + path in roles
        checks.append(
            _check(
                f"SERVICE_LINKED_ROLE_{code}",
                "Service-linked roles",
                "ACCOUNT",
                "OBSERVED" if present else "UNKNOWN",
                f"{code} service-linked role was observed."
                if present
                else f"{code} service-linked role was not observed in bounded discovery.",
                "Verify the named service-linked role or prepare its authorized creation if absent.",
            )
        )
    plan = _account_plan(session, account_id, partition)
    checks.append(
        _check(
            "ACCOUNT_PLAN",
            "Account plan & quotas",
            "ACCOUNT",
            "BLOCKED" if plan and plan[1] != "ACTIVE" else "OBSERVED" if plan else "UNKNOWN",
            f"AWS returned {plan[0]} / {plan[1]} for the connected account."
            if plan
            else "Account plan eligibility could not be verified.",
            "Review selected worker instance eligibility; request customer-authorized account-plan correction if needed. "
            "If the read is unavailable, verify freetier:GetAccountPlanState.",
        )
    )
    for data in snapshot["regions"]:
        region = data["region"]

        def regional(code, group, status, message, action):
            checks.append(_check(code, group, "REGION", status, message, action, region))

        value = _quota_value(data["serviceQuotas"], "fargate", "Fargate On-Demand vCPU resource count")
        regional(
            "FARGATE_ON_DEMAND_QUOTA",
            "Account plan & quotas",
            "UNKNOWN" if value is None else "BLOCKED" if value < FARGATE_VCPU_REQUIRED else "OBSERVED",
            "Applied Fargate On-Demand vCPU quota is unavailable."
            if value is None
            else f"Applied Fargate On-Demand vCPU quota: {value:g}; executor requires {FARGATE_VCPU_REQUIRED} vCPU.",
            "Verify or request sufficient applied Fargate quota if needed; "
            "validate current capacity and task placement before bootstrap. CodeBuild quota is not required.",
        )
        for service in ("eks", "ec2"):
            observed = any(q.get("serviceCode") == service for q in data["serviceQuotas"])
            regional(
                f"{service.upper()}_QUOTA_INVENTORY",
                "Account plan & quotas",
                "OBSERVED" if observed else "UNKNOWN",
                f"{service.upper()} quota records were observed."
                if observed
                else f"{service.upper()} quota records could not be established.",
                "Compare the approved plan to applied regional quotas and actual usage.",
            )
        missing = []
        for name in FARGATE_ROLE_NAMES:
            if iam_prefix + name + "-" + region not in roles:
                missing.append(name)
        regional(
            "FARGATE_ROLE_INVENTORY",
            "Fargate executor",
            "UNKNOWN" if missing else "OBSERVED",
            "Executor role ARNs not observed in bounded discovery: " + ", ".join(missing) + "."
            if missing
            else "All three expected Fargate IAM role ARNs were observed; ownership is not proven.",
            "Review regional customer Fargate setup, exact role trust, task definition, log group and ECS cluster.",
        )
        regional(
            "FARGATE_RUNTIME_EVIDENCE",
            "Fargate executor",
            "UNKNOWN",
            "Discovery cannot establish ECS task placement or successful execution.",
            "Verify the approved task configuration and run the platform bootstrap through Navigan when authorized.",
        )
        regional(
            "NODE_VOLUME_KEY_INVENTORY",
            "Secrets & encryption",
            "OBSERVED" if any(key.get("eligibility") == "READY" for key in data["kmsKeys"]) else "UNKNOWN",
            "An enabled encryption key was observed."
            if any(key.get("eligibility") == "READY" for key in data["kmsKeys"])
            else "No verified encryption-ready customer key was observed.",
            "Select the approved node-volume key and validate its Auto Scaling key policy.",
        )
        regional(
            "REGISTRY_GITOPS_ACCESS",
            "Registry & GitOps",
            "UNKNOWN",
            "Repository inventory cannot demonstrate cross-account executor or worker image pulls.",
            "Check central ECR repository grants for the actual execution and worker roles and test GitOps access.",
        )
        regional(
            "VPC_SELECTION",
            "Network & endpoints",
            "UNKNOWN",
            f"{len(data['vpcs'])} VPCs and {len(data['subnets'])} subnets observed; no VPC is approved by discovery.",
            "Select the customer VPC and private subnets; verify DNS, routes, IPs, security-group and endpoint policies.",
        )
        # Per-VPC evidence is about candidates, not an approved subnet selection.
        # An endpoint in another VPC is never counted toward this candidate.
        for vpc in data["vpcs"]:
            vpc_id = vpc["vpcId"]
            private = [
                subnet
                for subnet in data["subnets"]
                if subnet.get("vpcId") == vpc_id
                and subnet.get("type") == "PRIVATE"
                and subnet.get("availableIpAddressCount", 0) > 0
            ]
            zones = {subnet.get("availabilityZone") for subnet in private if subnet.get("availabilityZone")}
            endpoint = any(
                item.get("vpcId") == vpc_id
                and item.get("serviceName") == f"com.amazonaws.{region}.secretsmanager"
                and item.get("state") == "available"
                and item.get("privateDnsEnabled") is True
                for item in data.get("vpcEndpoints", [])
            )
            checks.append(
                _check(
                    "VPC_CANDIDATE_SUBNETS",
                    "Network & endpoints",
                    "VPC",
                    "OBSERVED" if len(zones) >= 2 else "UNKNOWN",
                    f"{len(private)} candidate private subnets with reported free IPs across {len(zones)} AZs.",
                    "Select actual private subnets and validate planned IP headroom, routes and DNS.",
                    region,
                    vpc_id,
                )
            )
            checks.append(
                _check(
                    "VPC_SECRETS_ENDPOINT",
                    "Secrets & encryption",
                    "VPC",
                    "OBSERVED" if endpoint else "UNKNOWN",
                    "An available Secrets Manager endpoint with private DNS was observed in this VPC."
                    if endpoint
                    else "No available private-DNS Secrets Manager endpoint was observed in this VPC.",
                    "Verify endpoint policy and task security-group ingress, or the approved alternative HTTPS route. "
                    "Do not change an unrelated endpoint.",
                    region,
                    vpc_id,
                )
            )
            for code, observed, message, action in (dependency_evidence or {}).get((region, vpc_id), []):
                checks.append(_check(
                    code, "Network & endpoints", "VPC", "OBSERVED" if observed else "UNKNOWN",
                    message, action, region, vpc_id,
                ))
        regional(
            "SECRET_NETWORK_ACCESS",
            "Secrets & encryption",
            "UNKNOWN",
            "Discovery cannot verify connector secret retrieval and KMS access from the actual task network and role.",
            "Verify the selected VPC endpoint policy, task security group, key policy and same-role/network probe.",
        )
        regional(
            "CLUSTER_PLATFORM_HEALTH",
            "Cluster & platform",
            "UNKNOWN",
            "Cluster selection, EKS access, worker readiness, connector rollout and platform health are not verified.",
            "Create a cluster or select an existing cluster for the authorized cluster-specific checks.",
        )
    return {
        "schemaVersion": "1.0",
        "customerId": customer_id,
        "accountId": account_id,
        "roleArn": snapshot["roleArn"],
        "fetchedAt": snapshot["fetchedAt"],
        "status": "BLOCKED" if any(c["status"] == "BLOCKED" for c in checks) else "REVIEW_REQUIRED",
        "checks": checks,
    }
