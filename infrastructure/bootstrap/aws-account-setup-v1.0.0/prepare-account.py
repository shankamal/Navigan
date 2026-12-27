#!/usr/bin/env python3
"""Prepare both customer-owned Terraform plans. No apply, import or cloud mutation."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


class ReviewError(Exception):
    """An actionable, non-secret review finding."""


BASE = {
    ("aws_iam_role", "discovery"),
    ("aws_iam_role", "eks_cluster"),
    ("aws_iam_role", "eks_node"),
    ("aws_iam_role", "navigan"),
    ("aws_iam_role_policy", "discovery"),
    ("aws_iam_role_policy", "provisioning"),
    ("aws_iam_role_policy_attachment", "eks_cluster"),
    ("aws_iam_role_policy_attachment", "eks_node"),
    ("aws_kms_key", "eks"),
    ("aws_kms_alias", "eks"),
}
EXECUTOR = {
    *(("aws_iam_role", name) for name in ("controller", "execution", "task")),
    *(("aws_iam_role_policy", name) for name in ("controller", "execution", "task")),
    ("aws_cloudwatch_log_group", "installer"),
    ("aws_ecs_cluster", "installer"),
    ("aws_ecs_task_definition", "installer"),
    ("aws_security_group", "installer"),
    ("aws_vpc_security_group_egress_rule", "installer"),
}
REQUIRED = {
    "base": {("aws_iam_role", "navigan"), ("aws_iam_role_policy", "provisioning")},
    "executor": EXECUTOR
    - {("aws_security_group", "installer"), ("aws_vpc_security_group_egress_rule", "installer")},
}
CREDENTIAL_ENV = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_ROLE_ARN",
    "AWS_ROLE_SESSION_NAME",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
)


def variables(plan):
    return {key: value.get("value") for key, value in plan.get("variables", {}).items()}


def review_plan(plan, kind, account, region, customer):
    """Review the actual saved plan, not the operator's unverified input file."""
    if plan.get("errored") or plan.get("complete") is False:
        raise ReviewError("Terraform plan is incomplete or errored")
    if not isinstance(plan.get("resource_changes"), list):
        raise ReviewError("Terraform plan has no resource change inventory")
    v = variables(plan)
    if (v.get("customer_account_id"), v.get("region"), v.get("customer_id")) != (account, region, customer):
        raise ReviewError("Saved plan account, region or customer does not match the request")
    changes = []
    covered = set()
    allowed = BASE if kind == "base" else EXECUTOR
    for resource in plan["resource_changes"]:
        if resource.get("mode") == "data":
            continue
        change = resource["change"]
        key = (resource.get("type"), resource.get("name"))
        address = resource.get("address", "")
        actions = change.get("actions")
        if (
            resource.get("mode") != "managed"
            or resource.get("module_address")
            or key not in allowed
            or not address
            or resource.get("previous_address")
            or change.get("importing")
        ):
            raise ReviewError(
                "Plan contains resources outside the standard setup scope; use the original customer workflow"
            )
        if actions not in (["no-op"], ["create"], ["update"]):
            raise ReviewError(
                f"Destructive or unsupported action on {key[0]}.{key[1]}; preserve existing state"
            )
        for values in (change.get("before"), change.get("after")):
            tags = (values or {}).get("tags") or {}
            if tags.get("NaviganCustomerId") not in (None, customer):
                raise ReviewError("A resource belongs to a different Navigan customer")
        covered.add(key)
        if actions != ["no-op"]:
            changes.append({"address": address, "action": actions[0]})
    if not REQUIRED[kind] <= covered:
        raise ReviewError("Plan does not contain all standard setup resources")
    for drift in plan.get("resource_drift", []):
        if drift.get("mode") == "managed" and "delete" in drift.get("change", {}).get("actions", []):
            raise ReviewError(
                "An owned resource disappeared outside Terraform; review recovery before creating it again"
            )
    if changes and plan.get("applyable") is False:
        raise ReviewError("Terraform reports the proposed changes are not applyable")
    return changes


def check_binding(base, executor):
    b, e = variables(base), variables(executor)
    expected = b.get("navigan_connector_roles") or {}
    roles = e.get("navigan_runtime_role_arns") or []
    if (
        not isinstance(expected, dict)
        or set(expected) != {"automatic", "manual"}
        or not isinstance(roles, list)
        or len(roles) != 2
        or None in expected.values()
        or set(roles) != set(expected.values())
    ):
        raise ReviewError("Base and regional executor must use the same two approved runtime role ARNs")
    if not b.get("external_id") or b["external_id"] != e.get("external_id"):
        raise ReviewError("Base and executor must use the same existing provisioning External ID")


def new_resources(plan):
    return [
        r
        for r in plan["resource_changes"]
        if r.get("mode") == "managed" and r["change"]["actions"] == ["create"]
    ]


def checked_name(values, field):
    value = values.get(field)
    if not isinstance(value, str) or not value:
        raise ReviewError(f"A planned resource has no known {field}; cannot check for unowned resources")
    return value


def conflicts(plans, aws):
    """Inspect only names that Terraform proposes to create, not managed no-ops."""
    creates = [r for plan in plans for r in new_resources(plan)]
    roles = [r for r in creates if r["type"] == "aws_iam_role"]
    types = {r["type"] for r in creates}
    checks = []
    issues = []
    if roles or types & {"aws_iam_role_policy", "aws_iam_role_policy_attachment"}:
        checks.append("IAM roles and policies")
    if "aws_kms_alias" in types:
        checks.append("KMS aliases")
    if "aws_ecs_cluster" in types or "aws_ecs_task_definition" in types:
        checks.append("ECS executor names")
    if "aws_cloudwatch_log_group" in types:
        checks.append("CloudWatch log group")
    if types & {"aws_security_group", "aws_vpc_security_group_egress_rule"}:
        checks.append("VPC installer security groups")

    def inspect(label, fn):
        # Every independent dependency is evaluated; an unavailable read is not an empty inventory.
        try:
            fn()
        except (ReviewError, KeyError, TypeError, ValueError):
            issues.append(
                f"{label}: unable to verify existing resource ownership; review customer access and state"
            )

    if "IAM roles and policies" in checks:

        def iam():
            live = {r["RoleName"] for r in aws("iam", "list-roles")["Roles"]}
            for r in roles:
                name = checked_name(r["change"]["after"], "name")
                if name in live:
                    issues.append(f"{r['address']}: role already exists outside this plan's state")
            for r in creates:
                if r["type"] not in {"aws_iam_role_policy", "aws_iam_role_policy_attachment"}:
                    continue
                after = r["change"]["after"] or {}
                role = checked_name(after, "role")
                if role not in live:
                    if not any(x["change"]["after"].get("name") == role for x in roles):
                        issues.append(
                            f"{r['address']}: referenced IAM role is not in this plan or live inventory"
                        )
                    continue
                if r["type"] == "aws_iam_role_policy":
                    exists = (
                        checked_name(after, "name")
                        in aws("iam", "list-role-policies", "--role-name", role)["PolicyNames"]
                    )
                else:
                    attached = aws("iam", "list-attached-role-policies", "--role-name", role)[
                        "AttachedPolicies"
                    ]
                    exists = checked_name(after, "policy_arn") in {p["PolicyArn"] for p in attached}
                if exists:
                    issues.append(f"{r['address']}: policy already exists outside this plan's state")

        inspect("IAM roles and policies", iam)
    if "KMS aliases" in checks:

        def kms():
            existing = {x["AliasName"] for x in aws("kms", "list-aliases")["Aliases"]}
            for r in creates:
                if r["type"] == "aws_kms_alias" and checked_name(r["change"]["after"], "name") in existing:
                    issues.append(
                        f"{r['address']}: KMS alias already exists; use original state or approved existing key"
                    )

        inspect("KMS aliases", kms)
    if "ECS executor names" in checks:

        def ecs():
            for r in creates:
                after = r["change"]["after"]
                if r["type"] == "aws_ecs_cluster":
                    name = checked_name(after, "name")
                    found = aws("ecs", "describe-clusters", "--clusters", name)
                    if any(x["status"] != "INACTIVE" for x in found["clusters"]):
                        issues.append(
                            f"{r['address']}: ECS cluster already exists; use original regional state"
                        )
                    if not found["clusters"] and not found.get("failures"):
                        raise ReviewError("ECS cluster inventory returned no result")
                    if any(x.get("reason") != "MISSING" for x in found.get("failures", [])):
                        raise ReviewError("ECS cluster could not be checked")
                if r["type"] == "aws_ecs_task_definition":
                    family = checked_name(after, "family")
                    for arn in aws("ecs", "list-task-definitions", "--family-prefix", family)[
                        "taskDefinitionArns"
                    ]:
                        if arn.rsplit("/", 1)[-1].rsplit(":", 1)[0] == family:
                            issues.append(
                                f"{r['address']}: active task definition already exists; use original regional state"
                            )
                            break

        inspect("ECS executor names", ecs)
    if "CloudWatch log group" in checks:

        def logs():
            for r in creates:
                if r["type"] != "aws_cloudwatch_log_group":
                    continue
                name = checked_name(r["change"]["after"], "name")
                groups = aws("logs", "describe-log-groups", "--log-group-name-prefix", name)["logGroups"]
                if any(g["logGroupName"] == name for g in groups):
                    issues.append(f"{r['address']}: log group already exists; use original regional state")

        inspect("CloudWatch log group", logs)
    if "VPC installer security groups" in checks:

        def security_groups():
            for r in creates:
                if r["type"] != "aws_security_group":
                    continue
                vpc = checked_name(r["change"]["after"], "vpc_id")
                name = checked_name(r["change"]["after"], "name")
                groups = aws("ec2", "describe-security-groups", "--filters", f"Name=vpc-id,Values={vpc}")[
                    "SecurityGroups"
                ]
                if any(
                    g["GroupName"] == name
                    or any(
                        t["Key"] == "Purpose" and t["Value"] == "PrivateClusterGitOpsBootstrap"
                        for t in g.get("Tags", [])
                    )
                    for g in groups
                ):
                    issues.append(
                        f"{r['address']}: installer group already exists in selected VPC; reuse the approved group, not a duplicate"
                    )
            for r in creates:
                if r["type"] != "aws_vpc_security_group_egress_rule":
                    continue
                after = r["change"]["after"] or {}
                # Unknown SG ID is expected only for the group's own managed creation.
                group = after.get("security_group_id")
                if not group:
                    if not any(
                        x["type"] == "aws_security_group" and x.get("index") == r.get("index")
                        for x in creates
                    ):
                        raise ReviewError("Unknown security group for planned egress rule")
                    continue
                rules = aws(
                    "ec2", "describe-security-group-rules", "--filters", f"Name=group-id,Values={group}"
                )["SecurityGroupRules"]
                if any(
                    rule.get("IsEgress")
                    and rule.get("IpProtocol") == after.get("ip_protocol")
                    and rule.get("CidrIpv4") == after.get("cidr_ipv4")
                    for rule in rules
                ):
                    issues.append(f"{r['address']}: egress rule already exists outside the plan's state")

        inspect("VPC installer security groups", security_groups)
    return issues


def safe_env(profile, region):
    env = {
        key: val
        for key, val in os.environ.items()
        if key not in CREDENTIAL_ENV
        and not key.startswith(("TF_CLI_ARGS", "TF_VAR_", "AWS_ENDPOINT_URL"))
        and key not in {"AWS_DEFAULT_PROFILE", "TF_LOG", "TF_LOG_PATH"}
    }
    env.update(
        AWS_PROFILE=profile,
        AWS_REGION=region,
        AWS_DEFAULT_REGION=region,
        AWS_CLI_AUTO_PROMPT="off",
        AWS_PAGER="",
        AWS_MAX_ATTEMPTS="2",
        TF_IN_AUTOMATION="1",
        TF_INPUT="0",
        AWS_EC2_METADATA_DISABLED="true",
    )
    return env


def run(command, cwd, env, timeout, label, private_log=None):
    if command[0] == "terraform":
        print(f"RUN {label.upper()} (timeout {timeout}s)", flush=True)
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReviewError(f"{label} could not finish; check the local tools and connectivity") from exc
    if private_log is not None:
        private_log.write_bytes(result.stdout + b"\n" + result.stderr)
    if result.returncode:
        if (
            command[:3] == ["aws", "ecr", "get-repository-policy"]
            and b"(RepositoryPolicyNotFoundException)" in result.stderr
        ):
            return b'{"repositoryPolicyMissing":true}'
        raise ReviewError(
            f"{label} failed (exit {result.returncode}); review the original customer configuration"
        )
    return result.stdout


def caller(aws, account):
    identity = aws("sts", "get-caller-identity")
    arn = identity.get("Arn", "")
    if identity.get("Account") != account or not arn.startswith(
        (f"arn:aws:iam::{account}:user/", f"arn:aws:sts::{account}:assumed-role/")
    ):
        raise ReviewError("Expected an authorized non-root identity in the requested AWS account")


def terraform_env(aws, env):
    # CLI login/SSO sessions may not be understood by Terraform's SDK. Export the
    # named profile to this child's environment only; never print or save credentials.
    credentials = aws("configure", "export-credentials", "--format", "process")
    if not credentials.get("AccessKeyId") or not credentials.get("SecretAccessKey"):
        raise ReviewError("AWS CLI profile did not export usable credentials")
    result = dict(
        env,
        AWS_ACCESS_KEY_ID=credentials["AccessKeyId"],
        AWS_SECRET_ACCESS_KEY=credentials["SecretAccessKey"],
    )
    if credentials.get("SessionToken"):
        result["AWS_SESSION_TOKEN"] = credentials["SessionToken"]
    return result


def build_plan(kind, directory, output, aws, env):
    print(f"PREPARE {kind.upper()} — existing directory and state", flush=True)
    # No init -upgrade, -reconfigure or -migrate-state. Never import or edit state.
    tf_env = terraform_env(aws, env)
    run(
        ["terraform", "init", "-input=false", "-no-color"],
        directory,
        tf_env,
        300,
        f"{kind} init",
        output / f"{kind}-init.log",
    )
    run(
        ["terraform", "validate", "-no-color"],
        directory,
        tf_env,
        180,
        f"{kind} validate",
        output / f"{kind}-validate.log",
    )
    path = output / f"{kind}.tfplan"
    # Human plan may contain confidential inputs; keep private even on failure.
    run(
        ["terraform", "plan", "-input=false", "-no-color", "-lock-timeout=30s", f"-out={path}"],
        directory,
        tf_env,
        600,
        f"{kind} plan",
        output / f"{kind}-review.txt",
    )
    return json.loads(run(["terraform", "show", "-json", str(path)], directory, tf_env, 180, f"{kind} show"))


def state_identity(directory):
    """Detect accidentally shared local or S3 state. Other backends require operator review."""
    metadata = directory / ".terraform" / "terraform.tfstate"
    backend = json.loads(metadata.read_text()).get("backend") if metadata.exists() else None
    backend = backend or {"type": "local", "config": {}}
    config = backend.get("config") or {}
    workspace_file = directory / ".terraform" / "environment"
    workspace = workspace_file.read_text().strip() if workspace_file.exists() else "default"
    if backend.get("type") == "local":
        path = (
            (directory / (config.get("path") or "terraform.tfstate"))
            if workspace == "default"
            else (
                directory
                / (config.get("workspace_dir") or "terraform.tfstate.d")
                / workspace
                / "terraform.tfstate"
            )
        )
        return ("local", str(path.resolve()))
    if backend.get("type") == "s3" and config.get("bucket") and config.get("key"):
        key = (
            config["key"]
            if workspace == "default"
            else f"{config.get('workspace_key_prefix') or 'env:'}/{workspace}/{config['key']}"
        )
        return ("s3", config["bucket"], key)
    return None


PULL_ACTIONS = (
    "ecr:BatchCheckLayerAvailability",
    "ecr:BatchGetImage",
    "ecr:GetDownloadUrlForLayer",
)


def as_list(value):
    return value if isinstance(value, list) else [value]


def registry_review(image, role, registry_aws):
    """Review a single pinned image and a single planned/selected consumer role."""
    result = {"status": "UNKNOWN", "image": image, "consumerRole": role, "runtimePull": "NOT_VERIFIED"}
    match = re.fullmatch(
        r"([0-9]{12})\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com/([a-z0-9][a-z0-9/_.-]*)@(sha256:[a-f0-9]{64})",
        image or "",
    )
    role_match = re.fullmatch(r"arn:aws:iam::([0-9]{12}):role/[A-Za-z0-9+=,.@_/-]+", role or "")
    if not match or not role_match:
        # Never echo arbitrary user input (e.g. accidentally pasted credentials).
        return {
            "status": "UNKNOWN",
            "runtimePull": "NOT_VERIFIED",
            "action": "Provide an approved pinned ECR image and exactly one approved consumer role.",
        }
    account, region, repo, digest = match.groups()
    if not registry_aws:
        result["action"] = (
            "Use the authorized registry-owner read-only profile to review the digest and repository grant."
        )
        return result
    try:
        aws = registry_aws(region)
        caller(aws, account)
    except (ReviewError, ValueError, KeyError, TypeError):
        result["action"] = (
            "Registry owner identity could not be verified; no repository permissions inferred."
        )
        return result
    try:
        images = aws(
            "ecr",
            "describe-images",
            "--registry-id",
            account,
            "--repository-name",
            repo,
            "--image-ids",
            f"imageDigest={digest}",
        )
        result["digestObserved"] = any(x.get("imageDigest") == digest for x in images.get("imageDetails", []))
    except (ReviewError, ValueError, KeyError, TypeError):
        result["digestObserved"] = False
    consumer_account = role_match.group(1)
    if consumer_account == account:
        result["action"] = "Review same-account identity pull permissions and verify a real image pull."
        return result
    try:
        response = aws("ecr", "get-repository-policy", "--registry-id", account, "--repository-name", repo)
        missing = response.get("repositoryPolicyMissing") is True
        policy = {"Statement": []} if missing else json.loads(response["policyText"])
        statements = as_list(policy["Statement"])
        if any(not isinstance(x, dict) for x in statements):
            raise ValueError("invalid policy")
        allowed = set()
        complex_policy = False
        for statement in statements:
            if (
                statement.get("Effect") == "Deny"
                or any(k in statement for k in ("NotAction", "NotPrincipal", "NotResource"))
            ):
                complex_policy = True
                continue
            principal = statement.get("Principal")
            principals = as_list(principal.get("AWS")) if isinstance(principal, dict) else []
            condition = statement.get("Condition")
            exact_principal_condition = (
                condition in (
                    {"ArnEquals": {"aws:PrincipalArn": role}},
                    {"StringEquals": {"aws:PrincipalArn": role}},
                )
                and any(p in (consumer_account, f"arn:aws:iam::{consumer_account}:root") for p in principals)
            )
            if condition and not exact_principal_condition:
                complex_policy = True
                continue
            if statement.get("Effect") == "Allow" and (
                role in principals or exact_principal_condition
            ):
                resource = statement.get("Resource")
                expected = f"arn:aws:ecr:{region}:{account}:repository/{repo}"
                if resource is None or any(x in ("*", expected) for x in as_list(resource)):
                    allowed.update(as_list(statement.get("Action")))
        result["repositoryPolicy"] = "ABSENT" if missing else "PRESENT"
        exact = set(PULL_ACTIONS) <= allowed
        result["explicitRoleGrantObserved"] = exact
        if exact and not complex_policy and result["digestObserved"]:
            result["status"] = "OBSERVED"
            result["action"] = "Verify identity policies, boundaries, endpoint policies and an actual pull."
        else:
            result["action"] = (
                "Review repository access, including existing conditional grants or denies. Do not replace the policy."
            )
            if not exact:
                # A review-only additive statement, never sent to AWS. The owner
                # must reconcile it with any existing broader/conditional grant.
                result["proposedStatement"] = {
                    "Sid": "AllowNaviganPull" + hashlib.sha256(role.encode()).hexdigest()[:16],
                    "Effect": "Allow",
                    "Principal": {"AWS": role},
                    "Action": list(PULL_ACTIONS),
                }
    except (ReviewError, ValueError, KeyError, TypeError, AttributeError):
        result["action"] = "Repository policy read unavailable; review with its owner. No grant assumed."
    return result


def planned_execution_pull(plan, image):
    """Observe the planned execution-role identity grant for the exact pinned repo."""
    match = re.fullmatch(
        r"([0-9]{12})\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com/([a-z0-9][a-z0-9/_.-]*)@sha256:[a-f0-9]{64}",
        image or "",
    )
    if not match:
        return False
    account, region, repo = match.groups()
    repository = f"arn:aws:ecr:{region}:{account}:repository/{repo}"
    for resource in plan.get("resource_changes", []):
        if (resource.get("type"), resource.get("name")) != ("aws_iam_role_policy", "execution"):
            continue
        try:
            statements = as_list(json.loads(resource["change"]["after"]["policy"])["Statement"])
            if any(s.get("Effect") == "Deny" or "NotAction" in s or "NotResource" in s for s in statements):
                return False
            pulls, token = set(), False
            for statement in statements:
                if statement.get("Effect") != "Allow" or statement.get("Condition"):
                    continue
                resources, actions = as_list(statement.get("Resource")), as_list(statement.get("Action"))
                if repository in resources:
                    pulls.update(actions)
                if "*" in resources and "ecr:GetAuthorizationToken" in actions:
                    token = True
            return token and set(PULL_ACTIONS) <= pulls
        except (KeyError, TypeError, ValueError, AttributeError):
            return False
    return False


def registry_dependencies(args, plans, registry_aws, customer_aws=None):
    prefix = f"arn:aws:iam::{args.account}:role/"
    base = plans.get("base", {})
    executor = plans.get("executor", {})
    roles = set(variables(base).get("eks_node_role_arns") or [])
    for resource in base.get("resource_changes", []):
        if resource.get("type") == "aws_iam_role" and resource.get("name") == "eks_node":
            after = resource["change"].get("after") or {}
            name = after.get("name")
            path = after.get("path") or "/"
            if name:
                roles.add(prefix + path.lstrip("/") + name)
    roles = {
        role
        for role in roles
        if isinstance(role, str) and re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9+=,.@_/-]+", role)
    }
    requested = getattr(args, "node_role", None)
    node = requested if requested in roles else None
    if not requested and len(roles) == 1:
        node = next(iter(roles))
    execution = prefix + f"NaviganBootstrapExecutionRole-{args.region}" if executor else None
    image = variables(executor).get("installer_image")
    result = {
        "executor": registry_review(image, execution, registry_aws),
        "connector": registry_review(getattr(args, "connector_image", None), node, registry_aws),
    }
    result["executor"]["identityPolicyEvidence"] = (
        "EXACT_PLANNED_GRANT_OBSERVED" if planned_execution_pull(executor, image) else "UNKNOWN"
    )
    result["connector"]["identityPolicyEvidence"] = "UNKNOWN"
    pull_only = "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryPullOnly"
    if node:
        name = node.rsplit("/", 1)[-1]
        for resource in base.get("resource_changes", []):
            after = resource["change"].get("after") or {}
            if (
                (resource.get("type"), resource.get("name")) == ("aws_iam_role_policy_attachment", "eks_node")
                and after.get("role") == name
                and after.get("policy_arn") == pull_only
            ):
                result["connector"]["identityPolicyEvidence"] = "PLANNED_PULL_POLICY_OBSERVED"
                break
        else:
            if customer_aws:
                try:
                    attached = customer_aws("iam", "list-attached-role-policies", "--role-name", name)
                    if any(p.get("PolicyArn") == pull_only for p in attached["AttachedPolicies"]):
                        result["connector"]["identityPolicyEvidence"] = "ATTACHED_PULL_POLICY_OBSERVED"
                except (ReviewError, KeyError, TypeError, ValueError, AttributeError):
                    pass
    return result


def preview(args, aws, env, output, registry_aws=None):
    """Prepare independent plans, aggregate findings, never invoke Terraform apply."""
    report = {
        "accountId": args.account,
        "region": args.region,
        "customerId": args.customer,
        "status": "REVIEW_REQUIRED",
        "modules": {},
        "findings": [],
        "setupPermissionEvidence": "NOT_VERIFIED",
        "setupPermissionAction": "Review the exact planned role, policy, registry, logging, KMS and network changes with the authorized customer administrator; a plan is not proof of write permissions.",
    }
    plans = {}
    directories = {"base": args.base_dir, "executor": args.executor_dir}
    for kind, directory in directories.items():
        try:
            plan = build_plan(kind, directory, output, aws, env)
            changes = review_plan(plan, kind, args.account, args.region, args.customer)
            plans[kind] = plan
            report["modules"][kind] = {
                "changes": changes,
                "planSha256": hashlib.sha256((output / f"{kind}.tfplan").read_bytes()).hexdigest(),
            }
        except (ReviewError, ValueError, KeyError, OSError) as exc:
            report["findings"].append(
                f"{kind}: {exc}"
                if isinstance(exc, ReviewError)
                else f"{kind}: invalid or unreadable Terraform plan evidence"
            )
    if len(plans) == 2:
        try:
            check_binding(plans["base"], plans["executor"])
            identities = [state_identity(directory) for directory in directories.values()]
            if None in identities:
                raise ReviewError(
                    "State backend separation could not be verified; review the original backends"
                )
            if identities[0] == identities[1]:
                raise ReviewError(
                    "Both modules point to the same Terraform state; use the separate original states"
                )
        except (ReviewError, ValueError, OSError) as exc:
            report["findings"].append(
                str(exc) if isinstance(exc, ReviewError) else "State backend metadata could not be reviewed"
            )
    if plans:
        report["findings"].extend(conflicts(list(plans.values()), aws))
    report["registryReadiness"] = registry_dependencies(args, plans, registry_aws, aws)
    if report["findings"]:
        report["status"] = "BLOCKED"
    report["nextAction"] = (
        "Review original states and fix listed blockers before another plan"
        if report["findings"]
        else "Review both exact saved plans and authorize customer-managed application separately"
    )
    (output / "review.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--customer", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--registry-profile", help="Authorized read-only registry-owner CLI profile")
    parser.add_argument("--connector-image", help="Approved connector ECR URI pinned by SHA-256 digest")
    parser.add_argument("--node-role", help="Selected node role ARN when several approved roles exist")
    parser.add_argument("--base-dir", type=Path, default=root / "base")
    parser.add_argument("--executor-dir", type=Path, default=root / "executor")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]{12}", args.account) or not re.fullmatch(
        r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", args.region
    ):
        parser.error("Provide an AWS account ID and region")
    args.base_dir, args.executor_dir = args.base_dir.resolve(), args.executor_dir.resolve()
    if args.base_dir == args.executor_dir or not all(d.is_dir() for d in (args.base_dir, args.executor_dir)):
        parser.error("Provide two distinct existing Terraform directories")
    if any(
        key.startswith(("TF_CLI_ARGS", "TF_VAR_")) or key in {"TF_DATA_DIR", "TF_WORKSPACE"}
        for key in os.environ
    ):
        parser.error(
            "Use each original Terraform directory, selected workspace and private tfvars; unset global TF overrides first (do not move or migrate state)"
        )
    os.umask(0o077)
    env = safe_env(args.profile, args.region)

    def cli(profile, region, *command):
        try:
            raw = run(
                [
                    "aws",
                    *command,
                    "--profile",
                    profile,
                    "--region",
                    region,
                    "--no-cli-pager",
                    "--output",
                    "json",
                ],
                root,
                safe_env(profile, region),
                40,
                "AWS " + " ".join(command[:2]),
            )
            return json.loads(raw)
        except ValueError as exc:
            raise ReviewError("AWS returned an unreadable response") from exc

    def aws(*command):
        return cli(args.profile, args.region, *command)

    def registry_aws(region):
        return lambda *command: cli(args.registry_profile, region, *command)

    try:
        caller(aws, args.account)
        output = Path(tempfile.mkdtemp(prefix=".navigan-account-review-", dir=Path.home()))
        print(f"PRIVATE_REVIEW {output}", flush=True)
        report = preview(args, aws, env, output, registry_aws if args.registry_profile else None)
        print(json.dumps(report, indent=2))
        print("END_ACCOUNT_REVIEW NO_APPLY NO_IMPORT NO_DEPLOY NO_RESTART")
        return 0 if report["status"] == "REVIEW_REQUIRED" else 2
    except ReviewError as exc:
        print(f"STOP {exc}\nNO_APPLY NO_IMPORT NO_DEPLOY NO_RESTART")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
