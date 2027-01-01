"""Pure template builder for the read-only half of governed bootstrap consent.

No AWS call, role assumption, signed URL or customer write occurs here.
The apply grant must be generated separately from a certified plan. Do not
reuse this template for apply, discovery, cluster or installation operations.
"""
from datetime import datetime, timezone
import re

from .bootstrap_contract import Binding, digest, require, validate_fresh_scope, within
from .bootstrap_spec import CLUSTER_POLICY, NODE_POLICIES


def plan_authorization_template(binding: Binding, request: dict, connection: dict, *,
                                platform_plan_principal: str, external_id: str,
                                existing_kms_key_arn: str, now: datetime, expires_at: datetime,
                                historical_ownership: bool, approved_lineage_exists: bool,
                                mandatory_names_present: bool, retirement_proof=None) -> dict:
    """Render the private customer-admin consent document.

    The caller must obtain the platform principal from verified infrastructure
    configuration, the External ID from its request-specific secret, and the
    connection/ownership and KMS facts from current trusted records. Do not
    persist the returned template or raw External ID in history or log it.
    """
    validate_fresh_scope(request, connection, historical_ownership=historical_ownership,
                         approved_lineage_exists=approved_lineage_exists,
                         mandatory_names_present=mandatory_names_present, retirement_proof=retirement_proof)
    require((request["requestId"], request["version"], request["customerId"],
             request["accountId"], request["region"], connection["connection_id"]) ==
            (binding.request_id, binding.request_version, binding.customer_id,
             binding.account_id, binding.region, binding.connection_id), "AUTHORIZATION_SCOPE_MISMATCH")
    require(isinstance(platform_plan_principal, str)
            and re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]+", platform_plan_principal)
            and platform_plan_principal.split(":")[4] != binding.account_id,
            "INVALID_PLAN_PRINCIPAL")
    require(isinstance(external_id, str) and re.fullmatch(r"[a-zA-Z0-9_+=,.@:/-]{32,1224}", external_id),
            "INVALID_PLAN_EXTERNAL_ID")
    dedicated = bool(request.get("dedicatedEnvironment"))
    require((dedicated and not existing_kms_key_arn) or (not dedicated and isinstance(existing_kms_key_arn, str) and re.fullmatch(
        rf"arn:aws:kms:{re.escape(binding.region)}:{binding.account_id}:key/"
        r"(?:[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}|mrk-[a-f0-9]{32})",
        existing_kms_key_arn)), "KMS_OWNERSHIP_REQUIRED")
    require(within(now, expires_at) and (expires_at - now).total_seconds() <= 3600,
            "INVALID_GRANT_EXPIRY")
    expiry = expires_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    names = request["desiredResources"]
    role_arns = [f"arn:aws:iam::{binding.account_id}:role/{names[key]}" for key in
                 ("EKS_CLUSTER_ROLE", "EKS_NODE_ROLE", "PROVISIONING_ROLE") if key in names]
    role_arn = binding.role_arn("PLAN")
    role_name = role_arn.rsplit("/", 1)[1]
    role_arns.append(role_arn)  # Read back the exact authorization, never modify it.
    session_name = f"NaviganBootstrapPlan-{binding.request_id[4:]}"
    before_expiry = {"DateLessThan": {"aws:CurrentTime": expiry}}
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {"Sid": "ReadExactApprovedRoleNames", "Effect": "Allow",
             "Action": ["iam:GetRole", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies",
                        "iam:ListRolePolicies", "iam:ListRoleTags"], "Resource": role_arns,
             "Condition": before_expiry},
            {"Sid": "ReadExactApprovedKey", "Effect": "Allow",
             "Action": ["kms:DescribeKey", "kms:GetKeyPolicy"],
             "Resource": existing_kms_key_arn, "Condition": before_expiry},
            {"Sid": "ReadApprovedManagedPolicies", "Effect": "Allow",
             "Action": ["iam:GetPolicy", "iam:GetPolicyVersion"],
             "Resource": [CLUSTER_POLICY, *NODE_POLICIES], "Condition": before_expiry},
            {"Sid": "DenyExpiredSession", "Effect": "Deny", "Action": "*", "Resource": "*",
             "Condition": {"DateGreaterThanEquals": {"aws:CurrentTime": expiry}}},
            # The role is read-only even if an additional identity or
            # resource-based policy is accidentally attached later.
            {"Sid": "DenyEveryOtherAction", "Effect": "Deny",
             "NotAction": ["iam:GetRole", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies",
                           "iam:ListRolePolicies", "iam:ListRoleTags", "kms:DescribeKey",
                           "kms:GetKeyPolicy", "iam:GetPolicy", "iam:GetPolicyVersion", "sts:GetCallerIdentity"], "Resource": "*"},
            {"Sid": "DenyReadsOutsideApprovedRoles", "Effect": "Deny",
             "Action": ["iam:GetRole", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies",
                        "iam:ListRolePolicies", "iam:ListRoleTags"], "NotResource": role_arns},
            {"Sid": "DenyReadsOutsideApprovedPolicies", "Effect": "Deny",
             "Action": ["iam:GetPolicy", "iam:GetPolicyVersion"], "NotResource": [CLUSTER_POLICY, *NODE_POLICIES]},
            {"Sid": "DenyReadsOutsideApprovedKey", "Effect": "Deny",
             "Action": ["kms:DescribeKey", "kms:GetKeyPolicy"], "NotResource": existing_kms_key_arn},
        ],
    }
    if dedicated:
        # No permission to read or write shared keys. Only check for an
        # existing alias when a dedicated key was requested.
        statements = [s for s in policy["Statement"] if s["Sid"] not in
                      {"ReadExactApprovedKey", "DenyReadsOutsideApprovedKey"}]
        permitted = ([CLUSTER_POLICY] if "EKS_CLUSTER_ROLE" in names else []) + (
                     list(NODE_POLICIES) if "EKS_NODE_ROLE" in names else [])
        for s in statements:
            if s["Sid"] == "DenyEveryOtherAction":
                s["NotAction"] = [a for a in s["NotAction"] if not a.startswith("kms:")
                                  and (permitted or a not in {"iam:GetPolicy", "iam:GetPolicyVersion"})]
                if "KMS_KEY" in names:
                    s["NotAction"].append("kms:ListAliases")
            elif s["Sid"] == "ReadApprovedManagedPolicies":
                s["Resource"] = permitted
            elif s["Sid"] == "DenyReadsOutsideApprovedPolicies":
                s["NotResource"] = permitted
        if not permitted:
            statements = [s for s in statements if s["Sid"] not in
                          {"ReadApprovedManagedPolicies", "DenyReadsOutsideApprovedPolicies"}]
        if "KMS_KEY" in names:
            statements.append({"Sid": "CheckDedicatedAlias", "Effect": "Allow", "Action": "kms:ListAliases",
                               "Resource": "*", "Condition": {**before_expiry,
                               "StringEquals": {"aws:RequestedRegion": binding.region}}})
        policy["Statement"] = statements
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "Navigan governed bootstrap: read-only planning consent. No customer resources are provisioned.",
        "Conditions": {"ExpectedAccountAndRegion": {"Fn::And": [
            {"Fn::Equals": [{"Ref": "AWS::AccountId"}, binding.account_id]},
            {"Fn::Equals": [{"Ref": "AWS::Region"}, binding.region]},
        ]}},
        "Resources": {"PlanningRole": {
            "Type": "AWS::IAM::Role", "Condition": "ExpectedAccountAndRegion",
            "Properties": {
                "RoleName": role_name, "MaxSessionDuration": 3600,
                "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [{
                    "Sid": "ExactPlanningPrincipal", "Effect": "Allow", "Action": "sts:AssumeRole",
                    "Principal": {"AWS": platform_plan_principal}, "Condition": {
                        "StringEquals": {"sts:ExternalId": external_id, "sts:RoleSessionName": session_name},
                        **before_expiry,
                    },
                }]},
                "Policies": [{"PolicyName": "NaviganGovernedBootstrapPlan", "PolicyDocument": policy}],
                "Tags": [{"Key": key, "Value": value} for key, value in {
                    "ManagedBy": "Navigan", "Purpose": "GovernedBootstrapPlan",
                    "NaviganCustomerId": binding.customer_id,
                    "NaviganBootstrapRequest": binding.request_id,
                    "NaviganBootstrapLineage": binding.lineage_id,
                }.items()],
            },
        }},
    }


def verify_plan_grant(binding: Binding, expected_template: dict, customer_session, *, now: datetime) -> dict:
    """Verify actual AWS role identity and policy against the server-built template.

    customer_session must be the dedicated planning worker's exact assume-role
    session. An adapter must perform negative ExternalId/session-name probes
    separately. All returned facts are redacted and must be stored privately.
    An exception is deliberately not a grant verification.
    """
    props = expected_template["Resources"]["PlanningRole"]["Properties"]
    role_name = binding.role_arn("PLAN").rsplit("/", 1)[1]
    session_name = f"NaviganBootstrapPlan-{binding.request_id[4:]}"
    require(props["RoleName"] == role_name, "PLAN_GRANT_BINDING_INVALID")
    expected_trust = props["AssumeRolePolicyDocument"]
    expected_policy = props["Policies"][0]["PolicyDocument"]
    expiry = expected_trust["Statement"][0]["Condition"]["DateLessThan"]["aws:CurrentTime"]
    require(within(now, datetime.fromisoformat(expiry.replace("Z", "+00:00"))), "PLAN_GRANT_EXPIRED")
    identity = customer_session.client("sts").get_caller_identity()
    require(identity.get("Account") == binding.account_id
            and identity.get("Arn") == f"arn:aws:sts::{binding.account_id}:assumed-role/{role_name}/{session_name}",
            "PLAN_GRANT_IDENTITY_MISMATCH")
    iam = customer_session.client("iam")
    role = iam.get_role(RoleName=role_name)["Role"]
    role_id = role.get("RoleId")
    require(role.get("Arn") == binding.role_arn("PLAN") and role.get("RoleName") == role_name
            and role.get("MaxSessionDuration") == 3600
            and isinstance(role_id, str) and re.fullmatch(r"AROA[A-Z0-9]{16,32}", role_id)
            and identity.get("UserId") == f"{role_id}:{session_name}"
            and not role.get("PermissionsBoundary")
            and digest(role.get("AssumeRolePolicyDocument")) == digest(expected_trust),
            "PLAN_GRANT_TRUST_MISMATCH")
    actual_tags = {t["Key"]: t["Value"] for t in role.get("Tags", [])}
    expected_tags = {t["Key"]: t["Value"] for t in props["Tags"]}
    require(all(actual_tags.get(k) == v for k, v in expected_tags.items()), "PLAN_GRANT_TAG_MISMATCH")
    listed = iam.list_role_policies(RoleName=role_name)
    attached = iam.list_attached_role_policies(RoleName=role_name)
    require(listed.get("IsTruncated") is False and listed.get("PolicyNames") == ["NaviganGovernedBootstrapPlan"]
            and attached.get("IsTruncated") is False and attached.get("AttachedPolicies") == [],
            "PLAN_GRANT_POLICY_SET_MISMATCH")
    policy = iam.get_role_policy(RoleName=role_name, PolicyName="NaviganGovernedBootstrapPlan")
    require(policy.get("RoleName") == role_name and policy.get("PolicyName") == "NaviganGovernedBootstrapPlan"
            and digest(policy.get("PolicyDocument")) == digest(expected_policy), "PLAN_GRANT_POLICY_MISMATCH")
    return {"roleArn": binding.role_arn("PLAN"), "roleId": role_id,
            "policySha256": digest(expected_policy), "bindingSha256": binding.identity,
            "expiresAt": expiry}
