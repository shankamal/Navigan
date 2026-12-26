"""Advisory IAM inventory. Presence in trust is never proof of a working session."""
import os
import re

ROLE = re.compile(r"arn:(aws|aws-cn|aws-us-gov):iam::([0-9]{12}):role/[a-zA-Z0-9+=,.@_/-]+")


def _listed(document, arn):
    statements = document.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]
    for item in statements:
        if item.get("Effect") != "Allow":
            continue
        principal = item.get("Principal")
        if not isinstance(principal, dict):
            continue
        names = principal.get("AWS", [])
        actions = item.get("Action", [])
        if isinstance(names, str):
            names = [names]
        if isinstance(actions, str):
            actions = [actions]
        if arn in names and "sts:AssumeRole" in actions:
            return "LISTED"
    return "NOT_LISTED"


def connector_inventory(iam, account_id, customer_id):
    """Use the exact role, independent of IAM list pagination. Never export a policy."""
    roles = {"automatic": os.getenv("NAVIGAN_STATUS_ROLE_ARN", ""),
             "manual": os.getenv("NAVIGAN_CLUSTER_ROLE_ARN", "")}
    result = {"customerId": customer_id, "accountId": account_id,
              "automatic": "UNVERIFIED", "manual": "UNVERIFIED"}
    sources = [ROLE.fullmatch(value) for value in roles.values()]
    if (not all(sources) or len(set(roles.values())) != 2
            or sources[0].groups() != sources[1].groups()):
        return result
    result["roles"] = roles
    try:
        role = iam.get_role(RoleName="NaviganProvisioningRole")["Role"]
        expected = f"arn:{sources[0][1]}:iam::{account_id}:role/NaviganProvisioningRole"
        tags = {item["Key"]: item["Value"] for item in role.get("Tags", [])}
        if role["Arn"] != expected or tags.get("NaviganCustomerId") != customer_id:
            return result
        document = role["AssumeRolePolicyDocument"]
        result.update({key: _listed(document, arn) for key, arn in roles.items()})
    except Exception:
        # Keep discovery available for older accounts without iam:GetRole.
        pass
    return result
