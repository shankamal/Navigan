"""Correct a never-applied initial plan through the existing independent review workflow."""
import copy
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError
from navigan.shared.aws_account_plan import READ_CONFIG, eligibility, read_account_plan
from navigan.shared.errors import ApiError

from .connector_installation import ConnectorInstaller
from .provisioning import Provisioner
from .repository import serialize


def capacity_session(row, baseline):
    account = str(baseline["account"]["accountId"])
    try:
        credentials = ConnectorInstaller().session(row, poll=True)
        session = boto3.Session(aws_access_key_id=credentials["AccessKeyId"],
                                aws_secret_access_key=credentials["SecretAccessKey"],
                                aws_session_token=credentials["SessionToken"])
        identity = session.client("sts", config=READ_CONFIG).get_caller_identity()
        role = row["provisioning_role_arn"].split(":")
        session_name = "NaviganStatus-" + row["cluster_id"][-20:]
        expected = f"arn:{role[1]}:sts::{account}:assumed-role/{role[5].split('/')[-1]}/{session_name}"
        if identity.get("Account") != account or identity.get("Arn") != expected:
            raise ValueError("Account identity mismatch")
        return session
    except Exception:
        raise ApiError(409, "CAPACITY_ELIGIBILITY_UNVERIFIED",
                       "Cannot verify capacity through the approved customer provisioning role.") from None


def check_initial_capacity(row, baseline, session=None):
    session = session or capacity_session(row, baseline)
    account = str(baseline["account"]["accountId"])
    plan = read_account_plan(session, account, row["provisioning_role_arn"].split(":")[1])
    selected = [item for group in row["configuration"]["nodeGroups"] for item in group["instanceTypes"]]
    proof = eligibility(session, baseline, plan, selected=selected)
    if not set(selected).issubset(proof["eligibleInstanceTypes"]):
        raise ApiError(422, "INSTANCE_TYPE_NOT_ELIGIBLE",
                       "Select an eligible instance type from the approved environment for this AWS account and its worker Availability Zones.")
    return proof


def _without_capacity(configuration):
    value = copy.deepcopy(configuration)
    extensions = value.get("extensions", {})
    extensions.get("provisioningContract", {}).pop("instanceTypes", None)
    # Observation metadata is not an approved resource change.
    extensions.pop("discovery", None)
    return value


def correct_initial_request(service, row, body, function_arn, validate_binding):
    workflow = row["workflow"]
    config = row["configuration"]
    last = workflow.get("lastExecution") or {}
    groups = config.get("nodeGroups") or []
    group = groups[0] if len(groups) == 1 else {}
    previous = group.get("instanceTypes") or []
    target = body.get("correctionInstanceType")
    denied = ApiError(409, "INITIAL_CORRECTION_UNAVAILABLE",
                      "Only a failed, never-applied initial plan may be corrected. Other failures require the existing recovery process.")
    if (row["status"] != "FAILED" or row["platform"] != "EKS" or row.get("outputs") != {}
            or workflow.get("currentExecution") or not workflow.get("approved")
            or workflow.get("nodeGroupRecovery") or workflow.get("lastNodeGroupRecovery")
            or workflow.get("ebsCsiEnrollment") or config.get("systemNodeGroupMigration")
            or config.get("blueprintName") != "environment-default"
            or len(previous) != 1 or group.get("purpose") != "SYSTEM"
            or group.get("managementMode", "MANAGED") != "MANAGED"
            or group.get("capacityType") != "ON_DEMAND"
            or group.get("minSize", 0) < 2
            or not group["minSize"] <= group.get("desiredSize", 0) <= group.get("maxSize", 0)
            or last.get("mode") != "plan" or not last.get("buildId")
            or last["buildId"] != row.get("provider_execution_id")
            or last.get("status") not in {"FAILED", "FAULT", "STOPPED", "TIMED_OUT", "SUCCEEDED"}
            or service.repo.only_initial_planning(row["cluster_id"]) is not True):
        raise denied
    if not target or target == previous[0] or not (body.get("changeReason") or "").strip() or not body.get("environmentApprovedVersion"):
        raise ApiError(422, "CORRECTION_SELECTION_REQUIRED", "Choose a different instance type and confirm the approved environment version.")
    environment, snapshot = service.repo.active_environment_snapshot(row["environment_id"], body["environmentApprovedVersion"])
    _, old_snapshot = service.repo.pinned_environment_snapshot(row["environment_id"], row["environment_approved_version"])
    baseline = snapshot["configuration"]
    if (environment["customer_id"] != row["customer_id"]
            or baseline.get("clusters")
            or _without_capacity(baseline) != _without_capacity(old_snapshot["configuration"])):
        raise ApiError(409, "CORRECTION_BASELINE_CHANGED",
                       "Only a capacity catalogue change can rebind this failed request. Other baseline changes require a new reviewed request.")
    contract = baseline.get("extensions", {}).get("provisioningContract", {})
    validate_binding({"provisioningRoleArn": row["provisioning_role_arn"],
                      "externalIdSecretArn": row["external_id_secret_arn"]},
                     function_arn, row["customer_id"], str(baseline["account"]["accountId"]), contract, None)
    if row["provisioning_role_arn"] not in {
        r.get("roleArn") for r in contract.get("provisioningRoles", []) if isinstance(r, dict)
    }:
        raise ApiError(409, "CORRECTION_BASELINE_CHANGED", "The pinned provisioning role is no longer approved.")
    # Check role, terminal execution, absent state AND absent EKS cluster before
    # clearing execution metadata. No resource changes or Terraform execution.
    (service.provisioner or Provisioner()).prove_initial_plan_finished(row)
    session = capacity_session(row, baseline)
    try:
        session.client("eks", region_name=baseline["location"]["region"], config=READ_CONFIG).describe_cluster(name=row["cluster_name"])
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "UnauthorizedException"}:
            raise ApiError(409, "INITIAL_CORRECTION_ACCESS_DENIED",
                           "Customer provisioning status role cannot verify EKS cluster existence. "
                           "Ask your AWS administrator to review status-session read permissions. No changes were saved.") from None
        if code != "ResourceNotFoundException":
            raise ApiError(409, "INITIAL_CORRECTION_EXISTENCE_UNVERIFIED",
                           "EKS cluster absence could not be verified. Recheck access and retry after verification. No changes were saved.") from None
    except Exception:
        raise ApiError(409, "INITIAL_CORRECTION_EXISTENCE_UNVERIFIED",
                       "EKS cluster absence could not be verified. Recheck access and retry after verification. No changes were saved.") from None
    else:
        raise denied
    updated = copy.deepcopy(row)
    updated["configuration"]["nodeGroups"][0]["instanceTypes"] = [target]
    proof = check_initial_capacity(updated, baseline, session)
    now = datetime.now(timezone.utc)
    updated["environment_approved_version"] = environment["approved_version"]
    updated["status"] = "DRAFT"
    for key in ("plan_sha256", "provider_execution_id", "execution_artifact_prefix", "plan_artifact_key"):
        updated[key] = None
    # Previous review, plan, certification and callbacks are not valid for new inputs.
    # Immutable previous cluster versions and audit entries remain available.
    revised_workflow = updated["workflow"]
    for key in ("submitted", "reviewStarted", "approved", "rejected", "currentExecution", "lastExecution",
                "certification", "validation", "securityScan", "planSummary", "bootstrapAccess"):
        revised_workflow.pop(key, None)
    revised_workflow["initialCorrection"] = {
        "by": service.principal.user_id, "at": now.isoformat(),
        "fromInstanceType": previous[0], "toInstanceType": target,
        "fromEnvironmentVersion": row["environment_approved_version"],
        "toEnvironmentVersion": environment["approved_version"],
        "failedBuildId": last["buildId"], "reason": body["changeReason"],
        "accountPlan": proof["accountPlan"],
    }
    updated["version"] += 1
    updated["updated_by"], updated["updated_at"] = service.principal.user_id, now
    service.repo.save(updated)
    service.repo.record(row, updated, "ClusterInitialRequestCorrected", body, service.correlation)
    return serialize(updated)
