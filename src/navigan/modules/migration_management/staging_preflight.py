"""Evidence verification and redacted report validation for the preflight queue."""
from datetime import datetime, timedelta, timezone
import json

from .staging_readiness import admission_current, pending_report, _identity
from .validation_contracts import ValidationEvidence, evaluate_evidence
from .validation_preparation import digest, require, validate_admission_document


def verify_admission(scope, task_inputs, records, *, run_id, role_arn, started_at, now):
    """Verify every persisted finding, not just aggregate COMPLETED status."""
    plan = scope["plan"]
    tasks = {task.taskId: task for task in plan.tasks}
    require(isinstance(records, list) and len(records) == len(tasks),
            "STAGING_ADMISSION_EVIDENCE_INCOMPLETE")
    findings = []
    seen = set()
    for item in records:
        evidence = ValidationEvidence.model_validate_json(json.dumps(item["evidence"]))
        report = item["report"]
        key = evidence.taskId
        require(key in tasks and key not in seen, "STAGING_ADMISSION_EVIDENCE_INVALID")
        seen.add(key)
        result = evaluate_evidence(
            plan, evidence, current_binding=plan.binding, approved_plan_digest=plan.plan_digest(),
            expected_run_id=run_id, expected_executor_id="EXEC-" + digest(role_arn)[:32],
            run_started_at=started_at, now=now,
        )
        resource = _identity(validate_admission_document(task_inputs[key]))
        require(result["status"] == "EVIDENCE_MATCHED" and result["outcome"] == "PASSED"
                and digest(report) == evidence.reportDigest and report.get("outcome") == "PASSED"
                and report.get("reason") is None and report.get("check") == "DRY_RUN_CREATE"
                and report.get("mode") == "TARGET_CONTEXT"
                and report.get("inputDigest") == tasks[key].inputDigest and report.get("resource") == resource,
                "STAGING_ADMISSION_EVIDENCE_INVALID")
        findings.append({"taskId": key, "resource": resource, "outcome": "PASSED", "reason": None})
    run = {"status": "COMPLETED", "admissionFindings": findings}
    require(admission_current(scope, run, now), "STAGING_ADMISSION_EVIDENCE_NOT_CURRENT")
    return run


BLOCKERS = {
    "STAGING_EXECUTOR_REQUIRED", "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
    "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED", "TARGET_PREREQUISITES_REQUIRED",
    "TARGET_RESOURCE_REVIEW_REQUIRED", "CONTROLLER_MANAGED_CLAIM_REVIEW_REQUIRED",
    "TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED", "ADMISSION_EVIDENCE_NOT_CURRENT",
}
REQUIRED_BLOCKERS = {
    "STAGING_EXECUTOR_REQUIRED", "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
    "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED",
}
RESOURCE_REASONS = {
    "PENDING_EVIDENCE": {"EXACT_TARGET_GET_REQUIRED", "AMBIGUOUS_TARGET_RESOURCE_EVIDENCE",
        "STALE_OR_UNVERIFIED_TARGET_CONTEXT", "OBJECT_ABSENCE_NOT_ESTABLISHED",
        "TARGET_OBJECT_IDENTITY_UNVERIFIED", "TARGET_GET_NOT_CONCLUSIVE"},
    "CREATE_CANDIDATE": {"EXACT_OBJECT_ABSENCE_OBSERVED"},
    "CONFLICT": {"TARGET_CONFIGURATION_DIFFERS"},
    "REVIEW_REQUIRED": {"TARGET_LIFECYCLE_OR_CONTROLLER_OWNERSHIP_REVIEW",
        "TARGET_DEFAULTS_OR_ADDITIONAL_CONFIGURATION_REVIEW", "TARGET_OWNERSHIP_REVIEW_REQUIRED",
        "PREVIOUS_REUSE_REVIEW_NO_LONGER_MATCHES"},
}


def validate_report(scope, run, report, *, now):
    """Strictly reject extra payload fields and non-scope identities.

    The readback is never execution authorization. No manifest bytes, Secret
    data, arbitrary failure strings, observed object bodies or lease tokens.
    """
    base = pending_report(scope, run, now=now)
    require(isinstance(report, dict) and set(report) == set(base) | {"observedAt", "namespaces", "targetResources"}
            and report["status"] == "PREFLIGHT_OBSERVED_WITH_BLOCKERS"
            and report["executionReady"] is False and report["admissionCurrent"] is True
            and base["admissionCurrent"] is True, "STAGING_REPORT_INVALID")
    observed = datetime.fromisoformat(report["observedAt"])
    require(observed.utcoffset() is not None and now-timedelta(minutes=5) <= observed <= now,
            "STAGING_REPORT_STALE")
    for name in ("selectedResources", "renderedResources", "secretReferences", "postStageChecks"):
        require(report[name] == base[name], "STAGING_REPORT_INVALID")
    require(isinstance(report["blockers"], list) and len(report["blockers"]) == len(set(report["blockers"]))
            and REQUIRED_BLOCKERS <= set(report["blockers"]) <= BLOCKERS, "STAGING_REPORT_INVALID")

    def check_items(name, expected, allowed_status):
        rows = report[name]
        require(isinstance(rows, list) and len(rows) == len(expected), "STAGING_REPORT_INVALID")
        for actual, pending in zip(rows, expected):
            require(isinstance(actual, dict) and set(actual) == set(pending)
                    and {k:v for k,v in actual.items() if k != "status"} ==
                        {k:v for k,v in pending.items() if k != "status"}
                    and actual["status"] in allowed_status(pending), "STAGING_REPORT_INVALID")

    check_items("prerequisites", base["prerequisites"], lambda row:
        {"ACTIVE", "NAMESPACE_UNAVAILABLE"} if row["kind"] == "Namespace"
        else {"APPROVED_SECRET_CONFIGURATION_EVIDENCE_REQUIRED"})
    check_items("controllerManagedClaims", base["controllerManagedClaims"], lambda _:
        {"PENDING_TARGET_EVIDENCE", "ABSENT", "EXISTS_REVIEW_REQUIRED", "INCONCLUSIVE"})
    check_items("images", base["images"], lambda _:
        {"REGISTRY_DESTINATION_NOT_AUTHORIZED", "DIGEST_OBSERVED", "DIGEST_UNVERIFIED",
         "REGISTRY_OBSERVATION_UNAVAILABLE"})
    require(isinstance(report["namespaces"], list) and len(report["namespaces"]) == len(scope["namespaces"]),
            "STAGING_REPORT_INVALID")
    for row, name in zip(report["namespaces"], scope["namespaces"]):
        require(isinstance(row, dict) and set(row) == {"name", "active"} and row["name"] == name
                and type(row["active"]) is bool, "STAGING_REPORT_INVALID")
    expected = [_identity(validate_admission_document(doc)) for doc in scope["documents"]]
    rows = report["targetResources"]
    require(isinstance(rows, list) and len(rows) == len(expected), "STAGING_REPORT_INVALID")
    for row, identity in zip(rows, expected):
        require(isinstance(row, dict) and set(row) == set(identity) | {"action", "reason"}
                and {k:row[k] for k in identity} == identity
                and row["reason"] in RESOURCE_REASONS.get(row["action"], ()), "STAGING_REPORT_INVALID")
    return report
