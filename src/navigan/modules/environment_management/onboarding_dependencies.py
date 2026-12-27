"""Read-only candidate VPC evidence. Never expose raw endpoint policies."""

import json


def _list(value):
    return value if isinstance(value, list) else [value]


def _https(rule):
    return rule.get("IpProtocol") == "-1" or (
        rule.get("IpProtocol") == "tcp" and rule.get("FromPort", 65536) <= 443 <= rule.get("ToPort", -1)
    )


def _tags(group):
    return {tag.get("Key"): tag.get("Value") for tag in group.get("Tags", [])}


def endpoint_policy_evidence(endpoint, role, resource):
    """Observe an explicit, unconstrained grant; not an IAM policy simulator."""
    try:
        policy = json.loads(endpoint["PolicyDocument"])
        statements = _list(policy["Statement"])
        if any(
            s.get("Effect") == "Deny" or "NotAction" in s or "NotPrincipal" in s or "NotResource" in s
            for s in statements
        ):
            return False
        allowed = set()
        for statement in statements:
            principal = statement.get("Principal")
            if (
                statement.get("Effect") == "Allow"
                and isinstance(principal, dict)
                and role in _list(principal.get("AWS"))
                and resource in _list(statement.get("Resource"))
                and not statement.get("Condition")
            ):
                allowed.update(_list(statement.get("Action")))
        return {"secretsmanager:GetSecretValue", "secretsmanager:DeleteSecret"} <= allowed
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def vpc_dependency_evidence(vpc_id, region, account, partition, groups, endpoints, subnets):
    """Return only fixed messages and scoped resource references."""
    candidates = [
        g
        for g in groups
        if g.get("VpcId") == vpc_id
        and _tags(g).get("ManagedBy") == "Navigan"
        and _tags(g).get("Purpose") == "PrivateClusterGitOpsBootstrap"
    ]
    private_endpoints = [
        e
        for e in endpoints
        if e.get("VpcId") == vpc_id
        and e.get("ServiceName") == f"com.amazonaws.{region}.secretsmanager"
        and e.get("State") == "available"
        and e.get("PrivateDnsEnabled") is True
    ]
    group = candidates[0] if len(candidates) == 1 else None
    endpoint = private_endpoints[0] if len(private_endpoints) == 1 else None
    group_id = group["GroupId"] if group else None
    endpoint_id = endpoint["VpcEndpointId"] if endpoint else None
    attached = {g.get("GroupId") for g in endpoint.get("Groups", [])} if endpoint else set()
    endpoint_groups = [g for g in groups if g.get("VpcId") == vpc_id and g.get("GroupId") in attached]
    ingress = bool(
        group
        and endpoint
        and any(
            _https(rule)
            and any(source.get("GroupId") == group_id for source in rule.get("UserIdGroupPairs", []))
            for g in endpoint_groups
            for rule in g.get("IpPermissions", [])
        )
    )
    egress = bool(
        group
        and any(
            _https(rule)
            and (
                any(x.get("CidrIp") == "0.0.0.0/0" for x in rule.get("IpRanges", []))
                or any(x.get("GroupId") in attached for x in rule.get("UserIdGroupPairs", []))
            )
            for rule in group.get("IpPermissionsEgress", [])
        )
    )
    role = f"arn:{partition}:iam::{account}:role/NaviganBootstrapTaskRole-{region}"
    resource = f"arn:{partition}:secretsmanager:{region}:{account}:secret:navigan/connectors/CLU-*/KCC-*"
    policy = bool(endpoint and endpoint_policy_evidence(endpoint, role, resource))
    private = [s for s in subnets if s.get("vpcId") == vpc_id and s.get("type") == "PRIVATE"]
    routes = [s for s in private if s.get("egressTarget") and s.get("egressRouteActive") is True]
    return [
        (
            "VPC_INSTALLER_GROUP",
            bool(group),
            f"One tagged installer group {group_id} was observed."
            if group
            else "No unique tagged Navigan installer group was observed.",
            "Select the existing approved installer group or include its creation in the customer setup plan.",
        ),
        (
            "VPC_INSTALLER_HTTPS_EGRESS",
            egress,
            "An explicit installer HTTPS egress rule was observed."
            if egress
            else "Explicit installer HTTPS egress was not established.",
            "Review TCP 443 from the approved installer group to AWS APIs, EKS and GitOps destinations.",
        ),
        (
            "VPC_SECRETS_ENDPOINT_INGRESS",
            ingress,
            f"Endpoint {endpoint_id} has a TCP 443 source-group grant for {group_id}."
            if ingress
            else f"No matching source-group grant was observed for installer {group_id or 'unselected'} "
            f"on endpoint {endpoint_id or 'unselected'}; alternative rules may exist.",
            "For the selected private endpoint, review adding TCP 443 from the installer group only; preserve existing rules.",
        ),
        (
            "VPC_SECRETS_ENDPOINT_POLICY",
            policy,
            f"Endpoint {endpoint_id} contains the exact connector-secret grant for the regional task role."
            if policy
            else "The exact task-role connector-secret endpoint grant was not established; other policy rules may apply.",
            f"Review allowing GetSecretValue and DeleteSecret for {role} on {resource} in the selected endpoint policy only.",
        ),
        (
            "VPC_PRIVATE_EGRESS_ROUTES",
            bool(private and len(routes) == len(private)),
            f"{len(routes)} of {len(private)} candidate private subnets have an observed active default route.",
            "Select the actual subnets; verify NAT or approved private routes, DNS, NACLs and available IPs. "
            "An active route is not proof of internet or endpoint reachability.",
        ),
    ]
