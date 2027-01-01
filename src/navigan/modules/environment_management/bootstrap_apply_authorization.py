"""Exact, time-limited customer-admin authorization for the certified apply."""
from datetime import timezone
import re
import json

from .bootstrap_contract import digest, require, within
from .bootstrap_spec import (CLUSTER_POLICY, NODE_POLICIES, boundary_arn, node_boundary,
                             provisioning_boundary, policy, allow, deny)


def apply_template(binding, document, managed_documents, platform_apply_principal, external_id, now, expiry, *, dedicated=False):
    require(within(now, expiry) and (expiry - now).total_seconds() <= 3600, "INVALID_GRANT_EXPIRY")
    require(re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+", platform_apply_principal)
            and platform_apply_principal.split(":")[4] != binding.account_id, "INVALID_APPLY_PRINCIPAL")
    require(re.fullmatch(r"[A-Za-z0-9_+=,.@:/-]{32,1224}", external_id) is not None, "INVALID_EXTERNAL_ID")
    require(digest(document) == binding.expected_spec_sha256, "EXPECTED_SPEC_DIGEST_MISMATCH")
    day = expiry.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    date = {"DateLessThan": {"aws:CurrentTime": day}}
    account = binding.account_id
    grant_arn = binding.role_arn("APPLY")
    permissions = _dedicated_permissions if dedicated else _shared_permissions
    statements, boundaries = permissions(binding, document, managed_documents, date, day)
    require(len(json.dumps(policy(statements), separators=(",", ":"))) <= 10240, "APPLY_POLICY_TOO_LARGE")
    resources = {
        logical: {"Type": "AWS::IAM::ManagedPolicy", "Condition": "ExpectedAccountAndRegion",
                  "Properties": {"ManagedPolicyName": boundary_arn(account, binding.request_id, label).rsplit("/", 1)[1],
                                 "PolicyDocument": boundary}}
        for (logical, boundary), label in zip(boundaries.items(), ("node", "provisioning"))
    }
    resources["ApplyRole"] = {
        "Type": "AWS::IAM::Role", "Condition": "ExpectedAccountAndRegion",
        "Properties": {
            "RoleName": grant_arn.rsplit("/", 1)[1], "MaxSessionDuration": 3600,
            "AssumeRolePolicyDocument": policy([{
                "Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": platform_apply_principal},
                "Condition": {**date, "StringEquals": {"sts:ExternalId": external_id,
                    "sts:RoleSessionName": "NaviganBootstrapApply-" + binding.request_id[4:]}},
            }]),
            "Policies": [{"PolicyName": "NaviganGovernedBootstrapApply", "PolicyDocument": policy(statements)}],
            "Tags": [{"Key": "ManagedBy", "Value": "Navigan"}, {"Key": "NaviganCustomerId", "Value": binding.customer_id},
                     {"Key": "NaviganBootstrapRequest", "Value": binding.request_id},
                     {"Key": "NaviganBootstrapLineage", "Value": binding.lineage_id}],
        },
    }
    return {"AWSTemplateFormatVersion": "2010-09-09",
            "Description": "Authorize the certified dedicated resources only." if dedicated else "Authorize one certified Navigan bootstrap apply. Customer-owned boundaries; no network or KMS changes.",
            "Conditions": {"ExpectedAccountAndRegion": {"Fn::And": [
                {"Fn::Equals": [{"Ref": "AWS::AccountId"}, account]},
                {"Fn::Equals": [{"Ref": "AWS::Region"}, binding.region]},
            ]}}, "Resources": resources}


def _shared_permissions(binding, document, managed_documents, date, day):
    account, roles = binding.account_id, document["resource"]["aws_iam_role"]
    arns = {label: f"arn:aws:iam::{account}:role/{role['name']}" for label, role in roles.items()}
    grant_arn = binding.role_arn("APPLY")
    read_role = ["iam:GetRole", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies", "iam:ListRolePolicies",
                 "iam:ListRoleTags"]
    read_policy = ["iam:GetPolicy", "iam:GetPolicyVersion"]
    policy_arns = [CLUSTER_POLICY, *NODE_POLICIES, boundary_arn(account, binding.request_id, "node"),
                   boundary_arn(account, binding.request_id, "provisioning")]
    kms_key = next(s["Resource"] for s in json.loads(document["resource"]["aws_iam_role_policy"]
                      ["provisioning"]["policy"])["Statement"] if s.get("Sid") == "UseApprovedEncryptionKeys")
    statements = [
        allow("kms:DescribeKey", kms_key, Condition=date),
        allow(read_role, [*arns.values(), grant_arn], Condition=date),
        allow(read_policy, policy_arns, Condition=date),
        deny("*", Condition={"DateGreaterThanEquals": {"aws:CurrentTime": day}}),
    ]
    for label, role in roles.items():
        tags = role["tags"]
        tag_conditions = {f"aws:RequestTag/{key}": value for key, value in tags.items()}
        statements.append(allow("iam:CreateRole", arns[label], Condition={
            **date, "StringEquals": {**tag_conditions, "iam:PermissionsBoundary": role["permissions_boundary"]},
            "ForAllValues:StringEquals": {"aws:TagKeys": sorted(tags)},
        }))
        statements.append(deny("iam:CreateRole", arns[label], Condition={
            "StringNotEquals": {"iam:PermissionsBoundary": role["permissions_boundary"]}}))
        # CreateRole authorizes tagging separately when tags are present. Only
        # the exact three expected request tags are permitted.
        statements.append(allow("iam:TagRole", arns[label], Condition={
            **date, "StringEquals": tag_conditions, "ForAllValues:StringEquals": {"aws:TagKeys": sorted(tags)},
        }))
    for label, policy_arns_allowed in (("cluster", [CLUSTER_POLICY]), ("node", list(NODE_POLICIES))):
        statements.append(allow("iam:AttachRolePolicy", arns[label], Condition={
            **date, "ArnEquals": {"iam:PolicyARN": policy_arns_allowed},
            "StringEquals": {"aws:ResourceTag/NaviganCustomerId": binding.customer_id},
        }))
        statements.append(deny("iam:AttachRolePolicy", arns[label], Condition={
            "ArnNotEquals": {"iam:PolicyARN": policy_arns_allowed}}))
    statements += [deny("iam:AttachRolePolicy", arns["provisioning"]),
                   deny("iam:PutRolePolicy", [arns["cluster"], arns["node"]])]
    statements.append(allow("iam:PutRolePolicy", arns["provisioning"], Condition={
        **date, "StringEquals": {"aws:ResourceTag/NaviganCustomerId": binding.customer_id},
    }))
    # A compromised worker cannot manage a grant/boundary or unrelated role,
    # pass/assume roles, create users/keys/policies, delete objects or alter trust.
    statements += [
        {"Effect": "Deny", "NotAction": [*read_role, *read_policy, "iam:CreateRole", "iam:TagRole",
                                        "iam:AttachRolePolicy", "iam:PutRolePolicy", "kms:DescribeKey", "sts:GetCallerIdentity"],
         "Resource": "*"},
        {"Effect": "Deny", "Action": ["iam:CreateRole", "iam:TagRole", "iam:AttachRolePolicy", "iam:PutRolePolicy"],
         "NotResource": list(arns.values())},
        {"Effect": "Deny", "Action": read_role, "NotResource": [*arns.values(), grant_arn]},
        {"Effect": "Deny", "Action": read_policy, "NotResource": policy_arns},
        {"Effect": "Deny", "Action": "kms:DescribeKey", "NotResource": kms_key},
    ]
    boundaries = {"NodeBoundary": node_boundary({arn: managed_documents[arn] for arn in NODE_POLICIES}),
                  "ProvisioningBoundary": provisioning_boundary(document, account, binding.region)}
    return statements, boundaries


def _dedicated_permissions(binding, document, managed_documents, date, day):
    account = binding.account_id
    resources = document["resource"]
    roles = resources.get("aws_iam_role", {})
    require(resources and set(roles) <= {"cluster", "node"} and set(resources) <= {
        "aws_iam_role", "aws_iam_role_policy_attachment", "aws_kms_key", "aws_kms_alias"
    }, "GRANT_RESOURCE_SCOPE_MISMATCH")
    policies = {item["policy_arn"] for item in resources.get("aws_iam_role_policy_attachment", {}).values()}
    require(policies == set(managed_documents), "MANAGED_POLICY_BINDING_MISMATCH")
    boundaries = {}
    if "node" in roles:
        boundaries["NodeBoundary"] = node_boundary({arn: managed_documents[arn] for arn in NODE_POLICIES})
        policies.add(boundary_arn(account, binding.request_id, "node"))
    arns = {label: f"arn:aws:iam::{account}:role/{role['name']}" for label, role in roles.items()}
    read = ["iam:GetRole", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:ListRoleTags"]
    statements = [
        deny("*", Condition={"DateGreaterThanEquals": {"aws:CurrentTime": day}}),
        allow(read, [binding.role_arn("APPLY"), *arns.values()], Condition=date),
        allow("iam:GetRolePolicy", binding.role_arn("APPLY"), Condition=date),
    ]
    if policies:
        statements.append(allow(["iam:GetPolicy", "iam:GetPolicyVersion"], sorted(policies), Condition=date))

    def tags_for(resource):
        tags = resource["tags"]
        require(tags.get("NaviganBootstrapRequest") == binding.request_id
                and tags.get("NaviganCustomerId") == binding.customer_id, "DEDICATED_PLAN_ONLY")
        return {**date, "StringEquals": {f"aws:RequestTag/{k}": v for k, v in tags.items()},
                "ForAllValues:StringEquals": {"aws:TagKeys": sorted(tags)}}

    for label, role in roles.items():
        tags = tags_for(role)
        statements.extend([
            allow("iam:CreateRole", arns[label], Condition={**tags, "StringEquals": {
                **tags["StringEquals"], "iam:PermissionsBoundary": role["permissions_boundary"]}}),
            allow("iam:TagRole", arns[label], Condition=tags),
            allow("iam:AttachRolePolicy", arns[label], Condition={
                **date, "ArnEquals": {"iam:PolicyARN": [CLUSTER_POLICY] if label == "cluster" else list(NODE_POLICIES)},
                "StringEquals": {"aws:ResourceTag/NaviganBootstrapRequest": binding.request_id}}),
        ])
    if "aws_kms_key" in resources:
        key = resources["aws_kms_key"]["environment"]
        tags = tags_for(key)
        key_tags = {f"aws:ResourceTag/{k}": v for k, v in key["tags"].items()}
        prefix = f"arn:aws:kms:{binding.region}:{account}:"
        alias = resources["aws_kms_alias"]["environment"]["name"]
        region = {"aws:RequestedRegion": binding.region}
        statements.extend([
            allow("kms:ListAliases", Condition={**date, "StringEquals": region}),
            allow("kms:CreateKey", Condition={**tags, "StringEquals": {
                **tags["StringEquals"], **region, "kms:KeySpec": "SYMMETRIC_DEFAULT", "kms:KeyUsage": "ENCRYPT_DECRYPT"},
                "BoolIfExists": {"kms:MultiRegion": "false", "kms:BypassPolicyLockoutSafetyCheck": "false"}}),
            allow("kms:TagResource", prefix + "key/*", Condition={
                **tags, "Null": {k: "true" for k in key_tags}}),
            allow("kms:CreateAlias", prefix + alias, Condition=date),
            allow(["kms:CreateAlias", "kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListResourceTags",
                   "kms:GetKeyRotationStatus", "kms:EnableKeyRotation"], prefix + "key/*",
                  Condition={**date, "StringEquals": key_tags}),
        ])
    actions = {action for entry in statements if entry["Effect"] == "Allow"
               for action in (entry["Action"] if isinstance(entry["Action"], list) else [entry["Action"]])}
    statements.append({"Effect": "Deny", "NotAction": sorted(actions | {"sts:GetCallerIdentity"}), "Resource": "*"})
    return statements, boundaries


def get_policy_record(iam, arn):
    details = iam.get_policy(PolicyArn=arn)["Policy"]
    require(details.get("Arn") == arn and details.get("DefaultVersionId"), "POLICY_IDENTITY_MISMATCH")
    version = details["DefaultVersionId"]
    value = iam.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]
    require(value.get("VersionId") == version and value.get("IsDefaultVersion") is True, "POLICY_VERSION_MISMATCH")
    return {"version": version, "document": value["Document"]}


def verify_apply_grant(binding, template, session, managed_documents, *, now):
    props = template["Resources"]["ApplyRole"]["Properties"]
    role_arn = binding.role_arn("APPLY")
    role_name = role_arn.rsplit("/", 1)[1]
    name = "NaviganBootstrapApply-" + binding.request_id[4:]
    sts, iam = session.client("sts"), session.client("iam")
    identity = sts.get_caller_identity()
    expected_trust = props["AssumeRolePolicyDocument"]
    role = iam.get_role(RoleName=role_name)["Role"]
    role_id = role.get("RoleId")
    expiry = expected_trust["Statement"][0]["Condition"]["DateLessThan"]["aws:CurrentTime"]
    from datetime import datetime
    require(within(now, datetime.fromisoformat(expiry.replace("Z", "+00:00"))), "APPLY_GRANT_EXPIRED")
    require(identity.get("Account") == binding.account_id
            and identity.get("Arn") == f"arn:aws:sts::{binding.account_id}:assumed-role/{role_name}/{name}"
            and identity.get("UserId") == f"{role_id}:{name}" and role.get("Arn") == role_arn
            and isinstance(role_id, str) and re.fullmatch(r"AROA[A-Z0-9]{16,32}", role_id)
            and role.get("MaxSessionDuration") == 3600 and not role.get("PermissionsBoundary")
            and digest(role.get("AssumeRolePolicyDocument")) == digest(expected_trust), "APPLY_GRANT_TRUST_MISMATCH")
    tags = {t["Key"]: t["Value"] for t in role.get("Tags", [])}
    require(all(tags.get(t["Key"]) == t["Value"] for t in props["Tags"]), "APPLY_GRANT_TAG_MISMATCH")
    listed, attached = iam.list_role_policies(RoleName=role_name), iam.list_attached_role_policies(RoleName=role_name)
    require(listed.get("IsTruncated") is False and listed.get("PolicyNames") == ["NaviganGovernedBootstrapApply"]
            and attached.get("IsTruncated") is False and attached.get("AttachedPolicies") == [],
            "APPLY_GRANT_POLICY_SET_MISMATCH")
    doc = iam.get_role_policy(RoleName=role_name, PolicyName="NaviganGovernedBootstrapApply")["PolicyDocument"]
    require(digest(doc) == digest(props["Policies"][0]["PolicyDocument"]), "APPLY_GRANT_POLICY_MISMATCH")
    for label, logical in (("node", "NodeBoundary"), ("provisioning", "ProvisioningBoundary")):
        if logical not in template["Resources"]:
            continue
        arn = boundary_arn(binding.account_id, binding.request_id, label)
        boundary = get_policy_record(iam, arn)
        require(digest(boundary["document"]) == digest(template["Resources"][logical]["Properties"]["PolicyDocument"]),
                "BOUNDARY_POLICY_MISMATCH")
    for arn, record in managed_documents.items():
        require(digest(get_policy_record(iam, arn)) == digest(record), "MANAGED_POLICY_CHANGED")
    return {"roleArn": role_arn, "roleId": role_id, "policySha256": digest(doc),
            "bindingSha256": binding.identity, "expiresAt": expiry}
