"""Deterministic create-only Terraform specification for governed bootstrap.

No customer/network/KMS object is imported or changed. The existing v1.1.9
provisioning contract is reproduced with its exact four platform principals
and connector/status session restrictions. The caller supplies only verified
AWS identities and approved resource facts, not Terraform or IAM documents.
"""
from __future__ import annotations

import json
import re
from .bootstrap_contract import dedicated_scope, digest, require

AWS = "registry.terraform.io/hashicorp/aws"
POLICY_PREFIX = "arn:aws:iam::aws:policy/"
CLUSTER_POLICY = POLICY_PREFIX + "AmazonEKSClusterPolicy"
ECR_PULL_ONLY = POLICY_PREFIX + "AmazonEC2ContainerRegistryPullOnly"
NODE_POLICIES = (POLICY_PREFIX + "AmazonEKSWorkerNodePolicy", ECR_PULL_ONLY, POLICY_PREFIX + "AmazonEKS_CNI_Policy")
ROLE_KEYS = ("EKS_CLUSTER_ROLE", "EKS_NODE_ROLE", "PROVISIONING_ROLE")
ROLE_LABELS = ("cluster", "node", "provisioning")


def policy(statements):
    return {"Version": "2012-10-17", "Statement": statements}


def js(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def allow(actions, resource="*", **other):
    return {"Effect": "Allow", "Action": actions, "Resource": resource, **other}


def deny(actions, resource="*", **other):
    return {"Effect": "Deny", "Action": actions, "Resource": resource, **other}


CONNECTOR = ["eks:DescribeCluster", "eks:DescribeAccessEntry", "eks:CreateAccessEntry", "eks:TagResource",
             "eks:ListAssociatedAccessPolicies", "eks:AssociateAccessPolicy", "ec2:DescribeSecurityGroups",
             "ec2:AuthorizeSecurityGroupIngress", "secretsmanager:CreateSecret", "secretsmanager:TagResource",
             "secretsmanager:DeleteSecret", "codebuild:StartBuild", "codebuild:BatchGetBuilds", "kms:GenerateDataKey"]
STATUS = ["codebuild:BatchGetBuilds", "eks:DescribeCluster", "ec2:DescribeSubnets",
          "ec2:DescribeInstanceTypes", "ec2:DescribeInstanceTypeOfferings", "freetier:GetAccountPlanState"]
EKS = ["eks:CreateCluster", "eks:DescribeCluster", "eks:UpdateClusterConfig", "eks:UpdateClusterVersion",
       "eks:DeleteCluster", "eks:TagResource", "eks:UntagResource", "eks:CreateNodegroup", "eks:DescribeNodegroup",
       "eks:UpdateNodegroupConfig", "eks:UpdateNodegroupVersion", "eks:DeleteNodegroup", "eks:ListTagsForResource"]
EC2 = ["ec2:CreateLaunchTemplate", "ec2:CreateLaunchTemplateVersion", "ec2:DeleteLaunchTemplate",
       "ec2:DeleteLaunchTemplateVersions", "ec2:CreateTags", "ec2:DescribeAvailabilityZones",
       "ec2:DescribeInstances", "ec2:DescribeLaunchTemplates", "ec2:DescribeLaunchTemplateVersions",
       "ec2:DescribeRouteTables", "ec2:DescribeImages", "ec2:DescribeInstanceTypes",
       "ec2:DescribeInstanceTypeOfferings", "ec2:DescribeNetworkInterfaces", "ec2:DescribeSecurityGroups",
       "ec2:DescribeSecurityGroupRules", "ec2:DescribeSubnets", "ec2:DescribeVpcs", "ec2:CreateSecurityGroup",
       "ec2:DeleteSecurityGroup", "ec2:AuthorizeSecurityGroupIngress", "ec2:AuthorizeSecurityGroupEgress",
       "ec2:RevokeSecurityGroupIngress", "ec2:RevokeSecurityGroupEgress", "ec2:ModifySecurityGroupRules",
       "ec2:DeleteTags"]


def provisioning_policy(account, region, roles, kms):
    connector = {"StringLike": {"aws:userid": "*:NaviganConnector-*"}}
    status = {"StringLike": {"aws:userid": "*:NaviganStatus-*"}}
    return policy([
        {"Sid": "RestrictConnectorSessions", "Effect": "Deny", "NotAction": CONNECTOR,
         "Resource": "*", "Condition": connector},
        {"Sid": "RestrictStatusSessions", "Effect": "Deny", "NotAction": STATUS,
         "Resource": "*", "Condition": status},
        {"Effect": "Deny", "Action": "eks:TagResource",
         "NotResource": f"arn:aws:eks:{region}:{account}:access-entry/*/role/{account}/NaviganClusterInstallerRole/*",
         "Condition": connector},
        deny("kms:GenerateDataKey", Condition={**connector, "StringNotEquals": {
            "kms:ViaService": f"secretsmanager.{region}.amazonaws.com"}}),
        deny("kms:GenerateDataKey", Condition={**connector, "StringNotLike": {
            "kms:EncryptionContext:SecretARN": f"arn:aws:secretsmanager:{region}:{account}:secret:navigan/connectors/CLU-*/KCC-*"}}),
        allow(EKS, Sid="EksLifecycle"),
        allow("freetier:GetAccountPlanState", Sid="ReadAccountPlanForNodeEligibility",
              Condition={"StringEquals": {"aws:RequestedRegion": "us-east-1"}}),
        allow(EC2, Sid="LaunchTemplateLifecycle"),
        allow("ec2:RunInstances", Sid="RunRegionalInstancesForManagedNodes",
              Condition={"StringEquals": {"ec2:Region": region}}),
        allow("iam:PassRole", roles, Sid="PassApprovedEksRoles", Condition={
            "StringEquals": {"iam:PassedToService": ["eks.amazonaws.com", "ec2.amazonaws.com"]}}),
        allow(["iam:GetRole", "iam:ListAttachedRolePolicies"], roles, Sid="ReadApprovedEksRoles"),
        allow("iam:GetRole", f"arn:aws:iam::{account}:role/aws-service-role/eks-nodegroup.amazonaws.com/AWSServiceRoleForAmazonEKSNodegroup",
              Sid="ReadEksNodegroupServiceLinkedRole"),
        allow("iam:CreateServiceLinkedRole", Sid="CreateEksServiceLinkedRoles", Condition={
            "StringEquals": {"iam:AWSServiceName": ["eks.amazonaws.com", "eks-nodegroup.amazonaws.com"]}}),
        allow(["kms:DescribeKey", "kms:GetKeyPolicy", "kms:CreateGrant", "kms:ListGrants", "kms:RevokeGrant"],
              kms, Sid="UseApprovedEncryptionKeys"),
        allow("sts:GetCallerIdentity"),
    ])


def boundary_arn(account, request_id, label):
    require(label in ROLE_LABELS, "INVALID_BOUNDARY_TYPE")
    return f"arn:aws:iam::{account}:policy/NaviganBootstrap-{request_id[4:]}-{label}"


def dedicated_resources(request):
    """No provisioning access, reused prerequisites, imports or shared resources."""
    dedicated_scope(request)
    names, account = request["desiredResources"], request["accountId"]
    tags = {"ManagedBy": "Navigan", "NaviganCustomerId": request["customerId"],
            "NaviganEnvironment": next(iter(names.values())).rsplit("-", 1)[1]}
    # Bind executable specs to this request, including KMS-only plans.
    if request.get("dedicatedApply"):
        tags["NaviganBootstrapRequest"] = request["requestId"]
    resources = {}
    for kind, label, service, policies in (
        ("EKS_CLUSTER_ROLE", "cluster", "eks", (CLUSTER_POLICY,)),
        ("EKS_NODE_ROLE", "node", "ec2", NODE_POLICIES),
    ):
        if kind not in names:
            continue
        resources.setdefault("aws_iam_role", {})[label] = {
            "name": names[kind], "path": "/", "max_session_duration": 3600, "force_detach_policies": False,
            "assume_role_policy": js(policy([{"Effect": "Allow", "Action": "sts:AssumeRole",
                                               "Principal": {"Service": service + ".amazonaws.com"}}])),
            "permissions_boundary": CLUSTER_POLICY if label == "cluster" else
                                    boundary_arn(account, request["requestId"], label),
            "tags": {**tags, "Purpose": "EKS" + label.title()},
        }
        for index, arn in enumerate(policies):
            resources.setdefault("aws_iam_role_policy_attachment", {})[f"{label}_{index}"] = {
                "role": names[kind], "policy_arn": arn, "depends_on": [f"aws_iam_role.{label}"],
            }
    if "KMS_KEY" in names:
        resources["aws_kms_key"] = {"environment": {
            "description": "Navigan EKS " + names["KMS_KEY"], "region": request["region"],
            "customer_master_key_spec": "SYMMETRIC_DEFAULT", "key_usage": "ENCRYPT_DECRYPT",
            "bypass_policy_lockout_safety_check": False, "is_enabled": True,
            "enable_key_rotation": True, "rotation_period_in_days": 365,
            "deletion_window_in_days": 30, "multi_region": False,
            "tags": {**tags, "Purpose": "EKSEncryption"},
            "policy": js(policy([{"Sid": "EnableIAMUserPermissions", "Effect": "Allow",
                                   "Principal": {"AWS": f"arn:aws:iam::{account}:root"},
                                   "Action": "kms:*", "Resource": "*"}])),
        }}
        if request.get("dedicatedApply"):
            # Use the KMS API default account policy. The apply grant cannot
            # rewrite key policies or bypass the lockout check.
            del resources["aws_kms_key"]["environment"]["policy"]
        resources["aws_kms_alias"] = {"environment": {
            "name": names["KMS_KEY"], "region": request["region"],
            "target_key_id": "${aws_kms_key.environment.key_id}",
        }}
    return resources


def terraform_document(account, region, provider_version, resources):
    return {
        "terraform": {"required_providers": {"aws": {"source": "hashicorp/aws", "version": "=" + provider_version}},
                      "backend": {"s3": {}}},
        "provider": {"aws": {"region": region, "allowed_account_ids": [account], "profile": "customer"}},
        "resource": resources,
    }


def spec(request, principals, external_id, kms_key, provider_version):
    account, region = request["accountId"], request["region"]
    customer = request["customerId"]
    identifier = request["requestId"]
    require(re.fullmatch(r"BRQ-[a-f0-9]{32}", identifier) is not None, "INVALID_REQUEST")
    require(re.fullmatch(r"[0-9]{12}", account) is not None, "INVALID_ACCOUNT")
    require(re.fullmatch(r"[a-z]{2}-[a-z]+-[1-9][0-9]?", region) is not None, "INVALID_REGION")
    require(re.fullmatch(r"CUS-[a-zA-Z0-9-]{1,46}", customer) is not None, "INVALID_CUSTOMER")
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", provider_version) is not None, "INVALID_PROVIDER_VERSION")
    if request.get("dedicatedEnvironment") is not None:
        require(not external_id and not kms_key, "DEDICATED_PLAN_ONLY")
        return terraform_document(account, region, provider_version, dedicated_resources(request))
    require(re.fullmatch(r"[a-zA-Z0-9_+=,.@:/-]{32,1224}", external_id) is not None, "INVALID_EXTERNAL_ID")
    require(re.fullmatch(rf"arn:aws:kms:{region}:{account}:key/(?:[a-f0-9-]{{36}}|mrk-[a-f0-9]{{32}})", kms_key)
            is not None, "INVALID_ENCRYPTION_KEY")
    require(set(principals) == {"execution", "validation", "automatic", "manual"}
            and len(set(principals.values())) == 4
            and all(re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+", arn)
                    for arn in principals.values())
            and len({arn.split(":")[4] for arn in principals.values()}) == 1
            and principals["execution"].split(":")[4] != account, "INVALID_PLATFORM_PRINCIPALS")
    names = request["desiredResources"]
    suffix = customer.removeprefix("CUS-")[:24]
    require(names == {"EKS_CLUSTER_ROLE": f"NaviganEksClusterRole-{suffix}",
                      "EKS_NODE_ROLE": f"NaviganEksNodeRole-{suffix}",
                      "PROVISIONING_ROLE": "NaviganProvisioningRole",
                      "EXTERNAL_ID_SECRET": f"navigan/provisioning/{customer}/{account}/external-id"},
            "INVALID_APPROVED_NAMES")
    role_arns = {label: f"arn:aws:iam::{account}:role/{names[key]}"
                 for label, key in zip(ROLE_LABELS, ROLE_KEYS)}
    external = {"StringEquals": {"sts:ExternalId": external_id}}
    trust = policy([
        {"Sid": "NaviganTenantBoundProvisioningAndValidation", "Effect": "Allow", "Action": "sts:AssumeRole",
         "Principal": {"AWS": [principals["execution"], principals["validation"]]}, "Condition": external},
        *[{"Sid": "Navigan" + label.title() + "Connector", "Effect": "Allow", "Action": "sts:AssumeRole",
           "Principal": {"AWS": principals[label]}, "Condition": {
               **external, "StringLike": {"sts:RoleSessionName": sessions}}}
          for label, sessions in (("automatic", ["NaviganConnector-*"]),
                                  ("manual", ["NaviganConnector-*", "NaviganStatus-*"]))],
    ])
    trusts = {
        "cluster": policy([{"Effect": "Allow", "Action": "sts:AssumeRole",
                            "Principal": {"Service": "eks.amazonaws.com"}}]),
        "node": policy([{"Effect": "Allow", "Action": "sts:AssumeRole",
                         "Principal": {"Service": "ec2.amazonaws.com"}}]),
        "provisioning": trust,
    }
    resources = {"aws_iam_role": {}, "aws_iam_role_policy_attachment": {}, "aws_iam_role_policy": {}}
    for label, key, purpose in zip(ROLE_LABELS, ROLE_KEYS, ("EKSCluster", "EKSNode", "EKSProvisioning")):
        boundary = CLUSTER_POLICY if label == "cluster" else boundary_arn(account, identifier, label)
        resources["aws_iam_role"][label] = {
            "name": names[key], "assume_role_policy": js(trusts[label]), "path": "/",
            "permissions_boundary": boundary, "max_session_duration": 3600,
            "force_detach_policies": False, "tags": {
                "ManagedBy": "Navigan", "Purpose": purpose, "NaviganCustomerId": customer,
            },
        }
    for label, policies in (("cluster", (CLUSTER_POLICY,)), ("node", NODE_POLICIES)):
        for index, arn in enumerate(policies):
            resources["aws_iam_role_policy_attachment"][f"{label}_{index}"] = {
                "role": role_arns[label].rsplit("/", 1)[1], "policy_arn": arn,
                "depends_on": [f"aws_iam_role.{label}"],
            }
    provision = provisioning_policy(account, region, [role_arns["cluster"], role_arns["node"]], kms_key)
    resources["aws_iam_role_policy"]["provisioning"] = {
        "name": "NaviganEksProvisioning", "role": "NaviganProvisioningRole",
        "policy": js(provision), "depends_on": ["aws_iam_role.provisioning"],
    }
    return terraform_document(account, region, provider_version, resources)


def resource_facts(document):
    """Independent facts from generated configuration, excluding raw policies."""
    return [{"address": f"{kind}.{label}", "resourceType": kind,
             "name": (document["resource"]["aws_kms_alias"]["environment"]["name"] if kind == "aws_kms_key"
                      else value.get("name", value.get("role"))), "action": "create"}
            for kind, definitions in document["resource"].items() for label, value in definitions.items()]


def certify_resource_projection(plan, document, terraform_version):
    """Certify every managed field from the deterministic config.

    Provider-computed attributes are explicitly enumerated, not accepted as
    arbitrary unknowns. Only creates; no unmanaged resources, imports,
    drift, output values, deferred reads or replacement actions.
    """
    require(plan.get("terraform_version") == terraform_version
            and plan.get("format_version") in {"1.0", "1.1", "1.2"}
            and plan.get("applyable") is True and plan.get("complete") is True
            and plan.get("errored") is False, "PLAN_NOT_COMPLETE")
    require(not any(plan.get(k) for k in ("resource_drift", "deferred_changes", "action_invocations",
                                         "output_changes", "checks")), "UNEXPECTED_PLAN_CHANGES")
    expected = {f"{kind}.{label}": (kind, values) for kind, definitions in document["resource"].items()
                for label, values in definitions.items()}
    changes = plan.get("resource_changes")
    require(isinstance(changes, list) and len(changes) == len(expected), "RESOURCE_SCOPE_MISMATCH")
    seen = set()
    computed = {
        # AWS provider 6.66.0 represents name_prefix as computed even
        # when an explicit, fixed name is supplied. It is never a permitted
        # nonempty configured/planned prefix (checked below).
        "aws_iam_role": {"arn", "create_date", "id", "unique_id", "tags_all", "inline_policy",
                         "managed_policy_arns", "name_prefix"},
        "aws_iam_role_policy": {"id", "name_prefix"},
        "aws_iam_role_policy_attachment": {"id"},
        "aws_kms_key": {"arn", "id", "key_id", "tags_all"},
        "aws_kms_alias": {"arn", "id", "target_key_arn", "name_prefix", "target_key_id"},
    }
    for r in changes:
        addr = r.get("address")
        require(addr in expected and addr not in seen, "RESOURCE_SCOPE_MISMATCH")
        seen.add(addr)
        typ, config = expected[addr]
        require(r.get("mode") == "managed" and r.get("type") == typ and r.get("provider_name") == AWS
                and not any(r.get(k) for k in ("module_address", "previous_address", "deposed")),
                "RESOURCE_IDENTITY_MISMATCH")
        change = r.get("change", {})
        require(change.get("actions") == ["create"] and "before" in change and change["before"] is None
                and not change.get("importing") and not change.get("replace_paths"), "NON_CREATE_CHANGE")
        after, unknown = change.get("after"), change.get("after_unknown")
        require(isinstance(after, dict) and isinstance(unknown, dict), "MISSING_PLAN_VALUES")
        fixed = {k: v for k, v in config.items() if k != "depends_on"}
        if typ == "aws_kms_key" and "policy" not in config:
            configured = [x for x in plan.get("configuration", {}).get("root_module", {}).get("resources", [])
                          if x.get("address") == addr]
            require(len(configured) == 1 and "policy" not in configured[0].get("expressions", {})
                    and unknown.get("policy") is True and after.get("policy") is None, "UNAPPROVED_KEY_POLICY")
            computed[typ].add("policy")
        if typ == "aws_kms_alias":
            # The pinned Terraform JSON loader reports both the literal
            # interpolation and its traversal. Bind both to the new key.
            target = "${aws_kms_key.environment.key_id}"
            expressions = [x.get("expressions", {}).get("target_key_id") for x in
                           plan.get("configuration", {}).get("root_module", {}).get("resources", [])
                           if x.get("address") == addr]
            require(fixed.get("target_key_id") == target and expressions == [{
                        "constant_value": target,
                        "references": ["aws_kms_key.environment.key_id", "aws_kms_key.environment"],
                    }]
                    and unknown.get("target_key_id") is True and after.get("target_key_id") is None,
                    "UNAPPROVED_KMS_TARGET")
            fixed.pop("target_key_id")
        for k, value in fixed.items():
            require(k in after and not unknown.get(k), "UNVERIFIED_RESOURCE_VALUE")
            actual = after[k]
            if k in {"policy", "assume_role_policy"}:
                try:
                    equal = digest(json.loads(actual)) == digest(json.loads(value))
                except (TypeError, ValueError):
                    equal = False
            else:
                equal = digest(actual) == digest(value)
            require(equal, "RESOURCE_VALUES_MISMATCH")
        require(not (set(unknown) - computed[typ] - set(fixed)), "UNEXPECTED_UNKNOWN_VALUE")
        # The real provider uses empty maps for known tags; unknown tag
        # values (including provider default tags) are not certifiable.
        require(not unknown.get("tags_all"), "UNVERIFIED_RESOURCE_VALUE")
        if unknown.get("name_prefix"):
            require(unknown["name_prefix"] is True and isinstance(fixed.get("name"), str)
                    and after.get("name") == fixed["name"] and not unknown.get("name")
                    and after.get("name_prefix") in (None, ""), "UNAPPROVED_ROLE_POLICY")
        for k, value in after.items():
            if k in fixed:
                continue
            if k == "tags_all":
                require(value == config.get("tags", {}), "UNAPPROVED_TAGS")
            elif typ == "aws_kms_key" and k == "timeouts":
                # SDKv2 includes the unset optional block in the saved plan.
                require(value is None and k not in unknown, "UNAPPROVED_KMS_TIMEOUTS")
            elif typ == "aws_kms_key" and k in {"custom_key_store_id", "xks_key_id"}:
                require(value in (None, "") and not unknown.get(k), "UNAPPROVED_KMS_SOURCE")
            elif k in {"inline_policy", "managed_policy_arns", "name_prefix", "description"}:
                require(value in (None, [], "", {}), "UNAPPROVED_ROLE_POLICY")
            else:
                require(k in computed[typ] and unknown.get(k) and value is None, "UNAPPROVED_PROVIDER_VALUE")
    return resource_facts(document)


def provisioning_boundary(document, account, region):
    """Limit new role to v1.1.9 + the existing separately granted connector control."""
    base = json.loads(document["resource"]["aws_iam_role_policy"]["provisioning"]["policy"])
    extra = [
        allow(["codebuild:StartBuild", "codebuild:BatchGetBuilds"],
              f"arn:aws:codebuild:{region}:{account}:project/NaviganClusterInstaller"),
        allow(["secretsmanager:CreateSecret", "secretsmanager:DeleteSecret", "secretsmanager:TagResource"],
              f"arn:aws:secretsmanager:{region}:{account}:secret:navigan/connectors/*"),
        allow(["eks:CreateAccessEntry", "eks:DescribeAccessEntry", "eks:DeleteAccessEntry",
               "eks:AssociateAccessPolicy", "eks:DisassociateAccessPolicy", "eks:ListAssociatedAccessPolicies"]),
        allow("kms:GenerateDataKey", Condition={"StringEquals": {
            "kms:ViaService": f"secretsmanager.{region}.amazonaws.com"},
            "StringLike": {"kms:EncryptionContext:SecretARN":
                           f"arn:aws:secretsmanager:{region}:{account}:secret:navigan/connectors/CLU-*/KCC-*"}}),
    ]
    # Permissions boundaries only limit grants: these additions do not attach
    # the connector-control policy. It remains a separately managed capability.
    # The role's verified inline policy retains its session-specific
    # denies. The boundary independently limits the total permission set;
    # omit those two duplicate session lists to fit IAM's 6144-byte limit.
    statements = [{k: v for k, v in s.items() if k != "Sid"}
                  for s in base["Statement"]
                  if s.get("Sid") not in {"RestrictConnectorSessions", "RestrictStatusSessions"}] + extra
    permitted = sorted({a for s in statements if s["Effect"] == "Allow"
                        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])})
    result = policy(statements + [{"Effect": "Deny", "NotAction": permitted, "Resource": "*"}])
    require(len(js(result)) <= 6144, "BOUNDARY_POLICY_TOO_LARGE")
    return result


def _ecr_token_statement(statement):
    # PullOnly v2 includes a separate ECR sign-in grant. Recognize its exact
    # shape only. Never copy it into the boundary or the Deny exception list.
    target = "arn:aws:signin:*:*:service-principal/ecr.amazonaws.com"
    return (set(statement) == {"Effect", "Action", "Resource"}
            and statement["Effect"] == "Allow"
            and statement["Action"] in ("signin:CreateBearerToken", ["signin:CreateBearerToken"])
            and statement["Resource"] in (target, [target]))


def node_boundary(managed_documents):
    require(set(managed_documents) == set(NODE_POLICIES), "INVALID_NODE_POLICY_SET")
    statements = []
    for arn in NODE_POLICIES:
        record = managed_documents[arn]
        document = record["document"]
        require(document.get("Version") == "2012-10-17" and re.fullmatch(r"v[1-9][0-9]*", record["version"]),
                "INVALID_MANAGED_POLICY")
        omitted_token = False
        for statement in document["Statement"]:
            if arn == ECR_PULL_ONLY and record["version"] == "v2" and _ecr_token_statement(statement):
                require(not omitted_token and len(document["Statement"]) > 1, "INVALID_MANAGED_POLICY")
                omitted_token = True
                continue
            # The EKS node policies are allow-only. Never expand a future
            # unexpected IAM write or role assumption into a boundary.
            require(statement.get("Effect") == "Allow" and "NotAction" not in statement
                    and "NotResource" not in statement and "Principal" not in statement, "INVALID_MANAGED_POLICY")
            actions = statement["Action"]
            actions = [actions] if isinstance(actions, str) else actions
            require(all(action == "eks-auth:AssumeRoleForPodIdentity" or
                        re.fullmatch(r"(?:ec2|eks|ecr|ecr-public):[A-Za-z0-9*]+", action)
                        for action in actions), "UNSUPPORTED_NODE_POLICY_ACTION")
            statements.append({k: v for k, v in statement.items() if k != "Sid"})
    permitted = sorted({a for s in statements
                        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])})
    result = policy(statements + [{"Effect": "Deny", "NotAction": permitted, "Resource": "*"}])
    require(len(js(result)) <= 6144, "BOUNDARY_POLICY_TOO_LARGE")
    return result
