"""Check the pinned EKS installation binding without launching any work."""
from datetime import datetime, timezone

from navigan.shared.errors import ApiError
from .connector_installation import ConnectorInstaller


def binding(repo, row, function_arn):
    from .service import _validate_provisioning_access

    environment, snapshot = repo.pinned_environment_snapshot(
        row["environment_id"], row["environment_approved_version"]
    )
    baseline = snapshot["configuration"]
    account = baseline["account"]["accountId"]
    region = baseline["location"]["region"]
    if (row["platform"] != "EKS" or environment["customer_id"] != row["customer_id"]
            or environment["customer_status"] != "ACTIVE"
            or (environment.get("approved_status") or environment["status"]) != "ACTIVE"
            or not region or row["provisioning_role_arn"].split(":", 5)[-1] != "role/NaviganProvisioningRole"):
        raise ApiError(409, "BOOTSTRAP_BINDING_INVALID", "Review the approved customer and environment.")
    contract = (baseline.get("extensions") or {}).get("provisioningContract", {})
    matches = [item for item in baseline.get("clusters", []) if isinstance(item, dict)
               and item.get("name") == row["configuration"].get("blueprintName")]
    _validate_provisioning_access(
        {"provisioningRoleArn": row["provisioning_role_arn"],
         "externalIdSecretArn": row["external_id_secret_arn"]},
        function_arn, row["customer_id"], account, contract,
        matches[0] if len(matches) == 1 else None,
    )
    return snapshot


def check_session(installer, row, *, poll=False):
    try:
        credentials = installer.session(row, poll=poll)
        if all(credentials.get(key) for key in ("AccessKeyId", "SecretAccessKey", "SessionToken")):
            return "VERIFIED"
    except ApiError as error:
        if error.code == "CONNECTOR_ROLE_ACCESS_DENIED":
            return "DENIED"
    except Exception:
        # An unreadable secret or timeout is not proof of an IAM trust denial.
        pass
    return "UNVERIFIED"


def automatic_evidence(repo, row, function_arn, plan_sha, build_id):
    result = "UNVERIFIED"
    try:
        binding(repo, row, function_arn)
        result = check_session(ConnectorInstaller(), row)
    except Exception:
        pass
    return {"automatic": result, "planSha256": plan_sha, "buildId": build_id,
            "environmentVersion": row["environment_approved_version"],
            "checkedAt": datetime.now(timezone.utc).isoformat()}


def review(repo, row, function_arn):
    result = {"clusterId": row["cluster_id"], "version": row["version"],
              "manual": "UNVERIFIED", "status": "UNVERIFIED",
              "automaticAtPlan": "UNVERIFIED",
              "checkedAt": datetime.now(timezone.utc).isoformat()}
    try:
        binding(repo, row, function_arn)
        installer = ConnectorInstaller()
    except Exception:
        return result
    result["manual"] = check_session(installer, row)
    result["status"] = check_session(installer, row, poll=True)
    prior = row["workflow"].get("bootstrapAccess") or {}
    if (prior.get("environmentVersion") == row["environment_approved_version"]
            and prior.get("planSha256") and prior["planSha256"] == row["plan_sha256"]
            and prior.get("automatic") in {"VERIFIED", "DENIED", "UNVERIFIED"}):
        result["automaticAtPlan"] = prior["automatic"]
    return result


def plan_access_verified(row):
    proof = row["workflow"].get("bootstrapAccess") or {}
    return bool(
        row.get("provider_execution_id") and row.get("plan_sha256")
        and proof.get("buildId") == row["provider_execution_id"]
        and proof.get("planSha256") == row["plan_sha256"]
        and proof.get("environmentVersion") == row["environment_approved_version"]
        and proof.get("automatic") == "VERIFIED"
    )


def require_apply_access(repo, row, function_arn):
    if not plan_access_verified(row):
        raise ApiError(409, "AUTOMATIC_BOOTSTRAP_UNVERIFIED",
                       "Review automatic installer access and generate a fresh plan before applying.")
    checks = review(repo, row, function_arn)
    for path in ("manual", "status"):
        if checks[path] != "VERIFIED":
            raise ApiError(409, "BOOTSTRAP_ACCESS_" + checks[path],
                           f"Installer {path} access is {checks[path].lower()}. "
                           "Review the approved account binding and recheck access before applying.")
