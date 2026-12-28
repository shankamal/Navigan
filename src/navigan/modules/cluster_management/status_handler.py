"""Trusted EventBridge callback for CodeBuild Terraform execution state."""
import json
import logging
import os
import secrets
import uuid
from datetime import datetime, timezone
import boto3
from .bootstrap_access import automatic_evidence
from .certification import verify_result
from .plan_policy import recovery_digest
from navigan.shared.errors import ApiError
from navigan.shared.database import transaction
from navigan.shared.auth import Principal
from navigan.modules.customer_management.repository import json_text
from navigan.modules.cluster_management.connector_installation import ConnectorInstaller
from navigan.modules.cluster_management.repository import Repository

s3 = boto3.client("s3")
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def normalize_build_id(value):
    """Convert the EventBridge CodeBuild ARN to the ID returned by StartBuild."""
    marker = ":build/"
    return value.split(marker, 1)[1] if marker in value else value


def handle_node_group_execution(db, request, build_id, build_status, event):
    previous = request["status"]
    if previous not in {"PLAN_RUNNING", "APPLYING"}:
        return {"ignored": True, "reason": "request_not_running"}
    result = {}
    if build_status == "SUCCEEDED":
        try:
            body = s3.get_object(
                Bucket=os.environ["TERRAFORM_ARTIFACT_BUCKET"],
                Key=request["execution_artifact_prefix"] + "/result.json",
            )["Body"].read()
            result = json.loads(body)
        except Exception:
            build_status = "RESULT_UNAVAILABLE"
    success = build_status == "SUCCEEDED" and result.get("success") is True
    target = (
        "PLAN_READY"
        if previous == "PLAN_RUNNING" and success
        else "ACTIVE"
        if previous == "APPLYING" and success
        else "FAILED"
    )
    now = datetime.now(timezone.utc)
    workflow = dict(request["workflow"])
    workflow["lastExecution"] = {
        "mode": "plan" if previous == "PLAN_RUNNING" else "apply",
        "buildId": build_id,
        "status": build_status,
        "completedAt": now.isoformat(),
        "errorCode": result.get("errorCode") if not success else None,
    }
    workflow.pop("currentExecution", None)
    if previous == "PLAN_RUNNING" and success:
        workflow["planSummary"] = result.get("planSummary", {})
        workflow["validation"] = result.get("validation", {})
        workflow["securityScan"] = result.get("securityScan", {})
        workflow["certification"] = verify_result(
            {**request, "configuration": request["cluster_configuration"],
             "application_group": request["node_group"]["name"]}, result, s3
        )
    plan_sha = (
        result.get("planSha256")
        if previous == "PLAN_RUNNING" and success
        else request["plan_sha256"]
    )
    db.execute(
        "UPDATE cluster_management.cluster_node_group_requests "
        "SET status=%s,version=%s,plan_sha256=%s,workflow=%s::jsonb,"
        "updated_by='terraform-runner',updated_at=%s WHERE request_id=%s",
        [
            target,
            request["version"] + 1,
            plan_sha,
            json_text(workflow),
            now,
            request["request_id"],
        ],
    )
    if previous == "APPLYING" and success:
        configuration = dict(request["cluster_configuration"])
        groups = list(configuration.get("nodeGroups", []))
        if not any(
            item.get("name") == request["node_group"]["name"]
            for item in groups
            if isinstance(item, dict)
        ):
            groups.append(request["node_group"])
        configuration["nodeGroups"] = groups
        cluster_version = request["cluster_version"] + 1
        db.execute(
            "UPDATE cluster_management.clusters "
            "SET configuration=%s::jsonb,version=%s,updated_by=%s,updated_at=%s "
            "WHERE cluster_id=%s",
            [
                json_text(configuration),
                cluster_version,
                "terraform-runner",
                now,
                request["cluster_id"],
            ],
        )
        snapshot = {
            "clusterId": request["cluster_id"],
            "configuration": configuration,
            "status": request["cluster_status"],
            "version": cluster_version,
            "updatedBy": "terraform-runner",
            "updatedAt": now.isoformat(),
        }
        db.execute(
            "INSERT INTO cluster_management.cluster_versions"
            "(cluster_id,version,snapshot,created_by,change_reason) "
            "VALUES (%s,%s,%s::jsonb,%s,%s)",
            [
                request["cluster_id"],
                cluster_version,
                json_text(snapshot),
                "terraform-runner",
                "Application node group provisioned",
            ],
        )
    db.execute(
        "INSERT INTO cluster_management.cluster_audit_log"
        "(cluster_id,action,performed_by,correlation_id,new_value) "
        "VALUES (%s,%s,%s,%s,%s::jsonb)",
        [
            request["cluster_id"],
            "ClusterNodeGroupTerraformExecutionCompleted",
            "terraform-runner",
            event.get("id", "codebuild"),
            json_text(
                {
                    "requestId": request["request_id"],
                    "status": target,
                    "buildStatus": build_status,
                }
            ),
        ],
    )
    return {
        "clusterId": request["cluster_id"],
        "requestId": request["request_id"],
        "status": target,
    }


def recovery_completed(row, result, intent, build_id):
    proof = row["workflow"].get("certification") or {}
    facts = proof.get("facts") or {}
    outputs = result.get("outputs") or {}
    if not isinstance(outputs, dict) or not all(
        isinstance(outputs.get(key), dict) for key in ("node_groups", "cluster_name")
    ):
        return False
    groups = outputs["node_groups"].get("value")
    return bool(
        result.get("mode") == "apply" and result.get("buildId") == build_id
        and proof.get("status") == "PASSED" and proof.get("checks", {}).get("failedSystemGroupOnly") is True
        and row["plan_sha256"] and result.get("planSha256") == row["plan_sha256"] == proof.get("planSha256")
        and result.get("recoveryIntent") == facts.get("recoveryIntent") == recovery_digest(intent)
        and result.get("recoveryEvidence") and result["recoveryEvidence"] == facts.get("recoveryEvidence")
        and (outputs.get("cluster_name") or {}).get("value") == row["cluster_name"]
        and isinstance(groups, dict) and list(groups) == [intent["group"]]
        and isinstance(groups[intent["group"]], str)
        and f':nodegroup/{row["cluster_name"]}/{intent["group"]}/' in groups[intent["group"]]
    )


def lambda_handler(event, context):
    detail = event.get("detail") or {}
    raw_build_id = detail.get("build-id")
    build_status = detail.get("build-status")
    if not raw_build_id or not build_status:
        logger.info("Ignoring CodeBuild event without build ID or status.")
        return {"ignored": True}
    build_id = normalize_build_id(raw_build_id)
    with transaction() as db:
        row = db.execute(
            "SELECT * FROM cluster_management.clusters "
            "WHERE provider_execution_id=%s FOR UPDATE",
            [build_id],
        ).fetchone()
        if not row:
            request = db.execute(
                "SELECT r.*,k.configuration AS cluster_configuration,k.terraform_module_version,"
                "k.version AS cluster_version,k.status AS cluster_status "
                "FROM cluster_management.cluster_node_group_requests r "
                "JOIN cluster_management.clusters k USING(cluster_id) "
                "WHERE r.provider_execution_id=%s FOR UPDATE OF r,k",
                [build_id],
            ).fetchone()
            if request:
                return handle_node_group_execution(
                    db, request, build_id, build_status, event
                )
            logger.info(
                "Ignoring unregistered CodeBuild execution.",
                extra={"buildId": build_id, "rawBuildId": raw_build_id},
            )
            return {"ignored": True, "reason": "execution_not_registered"}
        if (row.get("workflow") or {}).get("ownershipStatus") == "ARCHIVED":
            return {"ignored": True, "reason": "management_relinquished"}
        previous = row["status"]
        if previous not in {"PLAN_RUNNING", "APPLYING", "STOPPING", "STARTING", "DELETING"}:
            logger.info(
                "Ignoring completion for a request that is no longer running.",
                extra={"buildId": build_id, "clusterId": row["cluster_id"], "status": previous},
            )
            return {"ignored": True, "reason": "request_not_running"}
        result = {}
        if build_status == "SUCCEEDED":
            try:
                body = s3.get_object(
                    Bucket=os.environ["TERRAFORM_ARTIFACT_BUCKET"],
                    Key=row["execution_artifact_prefix"] + "/result.json",
                )["Body"].read()
                result = json.loads(body)
            except Exception:
                build_status = "RESULT_UNAVAILABLE"
        success = build_status == "SUCCEEDED" and result.get("success") is True
        current_execution = dict(row["workflow"]).get("currentExecution", {})
        execution_mode = current_execution.get("mode")
        storage_mode = execution_mode in {"storage-plan", "storage-apply"}
        upgrade_request = (
            previous == "PLAN_RUNNING" and execution_mode == "plan"
            and current_execution.get("initialModuleUpgrade") is True
            and current_execution.get("buildId") == build_id
            and row.get("terraform_module_version") == "1.0.0" and row.get("outputs") == {}
        )
        if previous == "PLAN_RUNNING":
            candidate = {**row, "terraform_module_version": "1.1.0"} if upgrade_request else row
            result["certification"] = (
                verify_result(candidate, result, s3, storage=storage_mode)
                if success else {"status": "FAILED", "reason": "BUILD_FAILED"}
            )
        if storage_mode:
            success = success and result.get("mode") == execution_mode
            if execution_mode == "storage-plan":
                certification = result.get("certification") or {}
                selected = result.get("ebsCsi")
                approved = row["workflow"]["ebsCsiEnrollment"]["configuration"]
                success = (
                    success and certification.get("status") == "PASSED"
                    and bool(result.get("planSha256"))
                    and certification.get("planSha256") == result.get("planSha256")
                    and selected in [approved, {**approved, "podIdentityAgentVersion": None}]
                )
        recovery = row["workflow"].get("nodeGroupRecovery")
        recovery_kind = current_execution.get("kind") == "SYSTEM_NODE_GROUP_RECOVERY"
        if previous in {"PLAN_RUNNING", "APPLYING"} and (recovery or recovery_kind):
            success = bool(
                success and recovery and recovery_kind and current_execution.get("buildId") == build_id
                and ((previous == "PLAN_RUNNING" and execution_mode == "plan"
                      and result["certification"].get("status") == "PASSED")
                     or (previous == "APPLYING" and execution_mode == "apply"
                         and recovery_completed(row, result, recovery, build_id)))
            )
            if not success and build_status == "SUCCEEDED":
                build_status = "RECOVERY_UNVERIFIED"
        migration_apply = (
            previous == "APPLYING"
            and current_execution.get("kind") == "SYSTEM_NODE_GROUP_MIGRATION"
        )
        successful_targets = {
            "PLAN_RUNNING": "PLAN_READY",
            "APPLYING": "ACTIVE" if migration_apply else "BOOTSTRAPPING",
            "STOPPING": "STOPPED",
            "STARTING": "ACTIVE",
            "DELETING": "DELETED",
        }
        target = successful_targets[previous] if success else "FAILED"
        if storage_mode and (execution_mode == "storage-apply" or not success):
            target = "ACTIVE"
        version = row["version"] + 1
        now = datetime.now(timezone.utc)
        plan_sha = result.get("planSha256") if previous == "PLAN_RUNNING" and success else row["plan_sha256"]
        outputs = (
            {}
            if previous == "DELETING" and success
            else result.get("outputs", {})
            if previous in {"APPLYING", "STARTING"} and success and not storage_mode
            else row["outputs"]
        )
        workflow = dict(row["workflow"])
        workflow["lastExecution"] = {
            "mode": current_execution.get("mode"),
            "buildId": build_id, "status": build_status, "completedAt": now.isoformat(),
            "errorCode": result.get("errorCode") if not success else None,
        }
        workflow.pop("currentExecution", None)
        if previous == "PLAN_RUNNING":
            if not storage_mode:
                workflow.pop("bootstrapAccess", None)
                if (success and result["certification"].get("status") == "PASSED"
                        and execution_mode == "plan" and current_execution.get("buildId") == build_id):
                    principal = Principal(
                        user_id="platform-bootstrap", roles=frozenset({"SERVICE"}),
                        customer_ids=frozenset({row["customer_id"]}), platform_scope=False,
                    )
                    workflow["bootstrapAccess"] = automatic_evidence(
                        Repository(db, principal), row, getattr(context, "invoked_function_arn", None),
                        plan_sha, build_id,
                    )
            workflow["planSummary"] = result.get("planSummary", {})
            workflow["validation"] = result.get("validation", {})
            workflow["securityScan"] = result.get("securityScan", {})
            workflow["certification"] = result.get("certification", {})
        configuration = dict(row["configuration"])
        repin = (
            upgrade_request and success and workflow["certification"].get("status") == "PASSED"
            and workflow["certification"].get("scope") == "managed"
            and result.get("initialCreationVerified") is True
        )
        if upgrade_request and not repin:
            workflow["certification"] = {"status": "FAILED", "reason": "INITIAL_PLAN_UNVERIFIED"}
        module_version = "1.1.0" if repin else row.get("terraform_module_version")
        if storage_mode:
            enrollment = dict(workflow["ebsCsiEnrollment"])
            if not success:
                enrollment["status"] = "FAILED"
                enrollment["failedPhase"] = execution_mode
            elif execution_mode == "storage-plan":
                enrollment.update({"status": "PLAN_READY", "configuration": result["ebsCsi"]})
                enrollment["addonsToCreate"] = result.get("storageAddonsToCreate", [])
                enrollment.pop("failedPhase", None)
            else:
                enrollment["status"] = "COMPLETE"
                configuration["ebsCsi"] = enrollment["configuration"]
                module_version = "1.1.0"
            workflow["ebsCsiEnrollment"] = enrollment
        if recovery and previous == "APPLYING" and success:
            system, = configuration["nodeGroups"]
            configuration["nodeGroups"] = [{**system, "instanceTypes": [recovery["toType"]]}]
            workflow["lastNodeGroupRecovery"] = {
                **workflow.pop("nodeGroupRecovery"), "planSha256": plan_sha,
                "appliedBy": current_execution["startedBy"], "completedAt": now.isoformat(),
            }
        if migration_apply and success:
            migration = dict(configuration.get("systemNodeGroupMigration") or {})
            migration.update(
                {
                    "status": "COMPLETED",
                    "completedAt": now.isoformat(),
                }
            )
            configuration["systemNodeGroupMigration"] = migration
        db.execute(
            "UPDATE cluster_management.clusters SET status=%s,version=%s,plan_sha256=%s,"
            "outputs=%s::jsonb,workflow=%s::jsonb,configuration=%s::jsonb,"
            "updated_by=%s,updated_at=%s"
            + (",terraform_module_version=%s" if storage_mode or repin else "")
            + " WHERE cluster_id=%s",
            [target, version, plan_sha, json_text(outputs), json_text(workflow),
             json_text(configuration),
             "terraform-runner", now, *([module_version] if storage_mode or repin else []), row["cluster_id"]],
        )
        db.execute(
            "INSERT INTO cluster_management.cluster_status_history"
            "(cluster_id,previous_status,new_status,changed_by,reason,correlation_id) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            [row["cluster_id"], previous, target, "terraform-runner",
             None if success else build_status, event.get("id", "codebuild")],
        )
        old_snapshot = {
            key: value.isoformat() if hasattr(value, "isoformat") else value
            for key, value in dict(row).items()
        }
        snapshot = dict(row)
        snapshot.update({
            "status": target, "version": version, "plan_sha256": plan_sha,
            "outputs": outputs, "workflow": workflow, "configuration": configuration,
            "updated_by": "terraform-runner",
            "updated_at": now,
        })
        if storage_mode or repin:
            snapshot["terraform_module_version"] = module_version
        snapshot = {
            key: value.isoformat() if hasattr(value, "isoformat") else value
            for key, value in snapshot.items()
        }
        db.execute(
            "INSERT INTO cluster_management.cluster_versions"
            "(cluster_id,version,snapshot,created_by,change_reason) VALUES (%s,%s,%s::jsonb,%s,%s)",
            [row["cluster_id"], version, json_text(snapshot), "terraform-runner", build_status],
        )
        db.execute(
            "INSERT INTO cluster_management.cluster_audit_log"
            "(cluster_id,action,performed_by,correlation_id,old_value,new_value) "
            "VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb)",
            [row["cluster_id"], "TerraformExecutionCompleted", "terraform-runner",
             event.get("id", "codebuild"), json_text(old_snapshot), json_text(snapshot)],
        )
        if previous == "APPLYING" and success and not migration_apply and not storage_mode:
            principal = Principal(
                user_id="platform-bootstrap",
                roles=frozenset({"SERVICE"}),
                customer_ids=frozenset({row["customer_id"]}),
                platform_scope=True,
            )
            repo = Repository(db, principal)
            attempted_connector = "KCC-" + uuid.uuid4().hex
            try:
                installation = repo.request_connector_install(
                    row["cluster_id"],
                    secrets.token_urlsafe(32),
                    "Automatic platform bootstrap after cluster provisioning",
                    event.get("id", "codebuild"),
                    ConnectorInstaller(),
                    connector_id=attempted_connector,
                    function_arn=getattr(context, "invoked_function_arn", None),
                )
                start_unverified = installation.get("failureCode") == "BOOTSTRAP_EXECUTOR_START_UNVERIFIED"
                workflow["platformBootstrap"] = {
                    "status": "START_UNVERIFIED" if start_unverified else "RUNNING",
                    "connectorId": installation["connectorId"],
                    "executionId": installation["executionId"],
                    "startedAt": installation.get("startedAt", now.isoformat()),
                    "systemRepositoryCommit": installation.get("systemRepositoryCommit"),
                    "failureCode": installation.get("failureCode") if start_unverified else None,
                }
                db.execute(
                    "UPDATE cluster_management.clusters "
                    "SET workflow=%s::jsonb,updated_at=%s WHERE cluster_id=%s",
                    [json_text(workflow), now, row["cluster_id"]],
                )
            except Exception as error:
                target = "BOOTSTRAP_FAILED"
                failure_code = (
                    error.code
                    if isinstance(error, ApiError) and error.code in {
                        "CONNECTOR_ROLE_ACCESS_DENIED",
                        "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED",
                        "CONNECTOR_INSTALLER_NETWORK_NOT_CONFIGURED",
                        "CONNECTOR_INSTALLER_SECURITY_GROUP_INVALID",
                        "CONNECTOR_INSTALLER_NOT_CONFIGURED",
                        "BOOTSTRAP_EXECUTOR_ACCESS_DENIED",
                        "BOOTSTRAP_EXECUTOR_INVALID",
                        "BOOTSTRAP_EXECUTOR_START_DENIED",
                        "BOOTSTRAP_EXECUTOR_START_FAILED",
                        "BOOTSTRAP_CLUSTER_ACCESS_DENIED",
                        "BOOTSTRAP_SECRET_CREATE_DENIED",
                        "BOOTSTRAP_SECRET_CLEANUP_FAILED",
                    }
                    else type(error).__name__
                )
                workflow["platformBootstrap"] = {
                    "status": "FAILED",
                    "failureCode": failure_code,
                    "failedAt": now.isoformat(),
                }
                db.execute(
                    "UPDATE cluster_management.cluster_connectors "
                    "SET installation_status='FAILED',installation_failure_code=%s,"
                    "installation_completed_at=%s "
                    "WHERE cluster_id=%s AND connector_id=%s AND status='ENROLLED'",
                    [failure_code, now, row["cluster_id"], attempted_connector],
                )
                db.execute(
                    "UPDATE cluster_management.clusters "
                    "SET status=%s,workflow=%s::jsonb,updated_by=%s,updated_at=%s "
                    "WHERE cluster_id=%s",
                    [
                        target,
                        json_text(workflow),
                        "platform-bootstrap",
                        now,
                        row["cluster_id"],
                    ],
                )
                db.execute(
                    "INSERT INTO cluster_management.cluster_status_history"
                    "(cluster_id,previous_status,new_status,changed_by,reason,correlation_id) "
                    "VALUES (%s,'BOOTSTRAPPING','BOOTSTRAP_FAILED',%s,%s,%s)",
                    [
                        row["cluster_id"],
                        "platform-bootstrap",
                        failure_code,
                        event.get("id", "codebuild"),
                    ],
                )
                logger.error(
                    "Automatic connector bootstrap failed.",
                    extra={
                        "clusterId": row["cluster_id"],
                        "failureCode": failure_code,
                    },
                )
    return {"clusterId": row["cluster_id"], "status": target}
