"""Conservative aggregation of authenticated, persisted validation observations.

No user-facing route accepts evidence. The trusted worker must verify report
bytes, execution identity and ownership before calling these functions.
"""
import json
from datetime import datetime, timezone

from pydantic import ValidationError

from .validation_contracts import ValidationEvidence, evaluate_evidence
from .validation_core import require
from .validation_preparation import digest, validate_admission_document


ADMISSION_REJECTIONS = frozenset({
    "EKS_VALIDATION_HTTP_403", "EKS_VALIDATION_HTTP_404",
    "EKS_VALIDATION_HTTP_409", "EKS_VALIDATION_HTTP_422",
})
PLACEMENT_STATUSES = {
    "scheduling": {"CANDIDATE_NODES_OBSERVED", "NO_CANDIDATE_NODES_OBSERVED", "PENDING_EVIDENCE"},
    "storage": {"CLASS_AND_DRIVER_OBSERVED", "PENDING_EVIDENCE"},
}


def public_placement(value):
    if not isinstance(value, dict):
        return {}
    return {
        key: value[key] for key, statuses in PLACEMENT_STATUSES.items()
        if isinstance(value.get(key), str) and value[key] in statuses
    }


def public_namespace_policy(value):
    if not isinstance(value, dict):
        return None
    status = value.get("status")
    if status == "UNAVAILABLE":
        return {"status": status}
    quotas, limits = value.get("resourceQuotas"), value.get("limitRanges")
    if not all(type(count) is int and 0 <= count <= 100_000 for count in (quotas, limits)):
        return None
    expected = "POLICIES_OBSERVED" if quotas or limits else "NO_POLICIES_OBSERVED"
    if status == expected:
        return {"status": status, "resourceQuotas": quotas, "limitRanges": limits}
    return None


def admission_evidence_record(plan, task, document, result, *, run_id, executor_id,
                              observed_at, expires_at):
    """Bind a worker's admission outcome to its exact approved task.

    The worker supplies its authenticated identity and observation time. Store
    the returned report separately and persist it only under a current lease.
    """
    require(task in plan.tasks and task.capability == "KUBERNETES_ADMISSION"
            and task.validationMode == "TARGET_CONTEXT", "ADMISSION_EVIDENCE_TASK_INVALID")
    require(digest(document) == task.inputDigest, "ADMISSION_EVIDENCE_INPUT_INVALID")
    api_version, kind, namespace, name = validate_admission_document(document)
    require(isinstance(result, dict)
            and result.get("mode") == task.validationMode
            and result.get("inputDigest") == task.inputDigest
            and result.get("check") == "DRY_RUN_CREATE", "ADMISSION_EVIDENCE_INPUT_INVALID")
    outcome = result.get("outcome")
    reason = result.get("reason")
    require(
        (outcome == "PASSED" and reason is None)
        or (outcome == "REMEDIATION_REQUIRED"
            and isinstance(reason, str) and reason in ADMISSION_REJECTIONS),
        "ADMISSION_EVIDENCE_OUTCOME_INVALID",
    )
    report = {
        "outcome": outcome,
        "mode": task.validationMode,
        "check": "DRY_RUN_CREATE",
        "inputDigest": task.inputDigest,
        "resource": {"apiVersion": api_version, "kind": kind, "namespace": namespace, "name": name},
    }
    if reason is not None:
        report["reason"] = reason
    if policy := public_namespace_policy(result.get("namespacePolicy")):
        report["namespacePolicy"] = policy
    if placement := public_placement(result.get("placement")):
        report["placement"] = placement
    evidence = ValidationEvidence(
        evidenceId="EVD-" + digest([run_id, task.taskId])[:32],
        planId=plan.planId,
        planVersion=plan.version,
        planDigest=plan.plan_digest(),
        taskId=task.taskId,
        inputDigest=task.inputDigest,
        capability=task.capability,
        runId=run_id,
        executorId=executor_id,
        targetClusterId=plan.binding.targetClusterId,
        targetIdentityDigest=plan.binding.targetIdentityDigest,
        validationMode=task.validationMode,
        outcome=outcome,
        reportDigest=digest(report),
        observedAt=observed_at,
        expiresAt=min(expires_at, plan.validUntil),
    )
    return evidence, report


def persist_admission_evidence(db, job, plan, task, document, result, *, executor_id,
                               observed_at, expires_at):
    """Append a single sanitized observation under the active worker lease."""
    require(
        job.get("plan_id") == plan.planId and job.get("plan_digest") == plan.plan_digest()
        and bool(job.get("lease_token")),
        "VALIDATION_LEASE_PLAN_MISMATCH",
    )
    evidence, report = admission_evidence_record(
        plan, task, document, result, run_id=job["job_id"], executor_id=executor_id,
        observed_at=observed_at, expires_at=expires_at,
    )
    row = db.execute(
        """WITH active AS (
               SELECT j.job_id
               FROM migration_management.validation_jobs j
               JOIN migration_management.validation_plans p ON p.plan_id = j.plan_id
               WHERE j.job_id = %s AND j.plan_id = %s AND j.plan_digest = %s
                 AND j.lease_token = %s AND j.status = 'RUNNING'
                 AND j.lease_until > clock_timestamp() AND j.deadline > clock_timestamp()
                 AND p.status = 'QUEUED' AND p.target_platform = %s
                 AND p.plan_digest = j.plan_digest AND p.approved_plan_digest = j.plan_digest
                 AND %s <= clock_timestamp() AND %s > clock_timestamp()
               FOR UPDATE OF p, j
           )
           INSERT INTO migration_management.validation_job_evidence
               (job_id, task_id, evidence, report)
           SELECT active.job_id, %s, %s::jsonb, %s::jsonb
           FROM active ON CONFLICT (job_id, task_id) DO NOTHING
           RETURNING task_id""",
        [
            job["job_id"], plan.planId, evidence.planDigest, job["lease_token"],
            plan.binding.targetPlatform, evidence.observedAt, evidence.expiresAt,
            task.taskId, evidence.model_dump_json(), json.dumps(report),
        ],
    ).fetchone()
    require(bool(row), "VALIDATION_EVIDENCE_WRITE_REJECTED")
    return evidence


def read_job_evidence(db, migration_id, plan_id, plan_digest):
    """Read customer-scoped plan observations after the API authorizes access."""
    rows = db.execute(
        """SELECT j.job_id, j.status, e.evidence, e.report
           FROM migration_management.validation_plans p
           JOIN migration_management.validation_jobs j ON j.plan_id = p.plan_id
           LEFT JOIN migration_management.validation_job_evidence e ON e.job_id = j.job_id
           WHERE p.migration_id = %s AND p.plan_id = %s AND p.plan_digest = %s
             AND p.approved_plan_digest = j.plan_digest AND p.plan_digest = j.plan_digest
           ORDER BY e.task_id
           LIMIT 2000""",
        [migration_id, plan_id, plan_digest],
    ).fetchall()
    if not rows:
        return None
    now = datetime.now(timezone.utc)
    findings = []
    for row in rows:
        record, report = row["evidence"], row["report"]
        if not isinstance(record, dict) or not isinstance(report, dict):
            continue
        try:
            # JSONB is decoded to a dict with timestamp strings. Validate it
            # using the strict JSON representation of the evidence contract.
            evidence = ValidationEvidence.model_validate_json(json.dumps(record))
        except ValidationError:
            continue
        if (
            evidence.planId != plan_id or evidence.planDigest != plan_digest
            or evidence.runId != row["job_id"] or digest(report) != evidence.reportDigest
            or not evidence.observedAt <= now < evidence.expiresAt
            or evidence.capability != "KUBERNETES_ADMISSION"
            or evidence.validationMode != "TARGET_CONTEXT"
            or report.get("outcome") != evidence.outcome
            or report.get("inputDigest") != evidence.inputDigest
        ):
            continue
        resource = report.get("resource")
        if not isinstance(resource, dict):
            continue
        fields = ("apiVersion", "kind", "namespace", "name")
        if not all(isinstance(resource.get(field), str) for field in fields):
            continue
        reason = report.get("reason")
        if evidence.outcome == "REMEDIATION_REQUIRED" and (
            not isinstance(reason, str) or reason not in ADMISSION_REJECTIONS
        ):
            continue
        if evidence.outcome not in {"PASSED", "REMEDIATION_REQUIRED"}:
            continue
        finding = {
            "taskId": evidence.taskId,
            "resource": {field: resource[field] for field in fields},
            "outcome": evidence.outcome,
            "reason": reason if evidence.outcome == "REMEDIATION_REQUIRED" else None,
        }
        if policy := public_namespace_policy(report.get("namespacePolicy")):
            finding["namespacePolicy"] = policy
        if placement := public_placement(report.get("placement")):
            finding["placement"] = placement
        findings.append(finding)
    return {"status": rows[0]["status"], "admissionFindings": findings}


def cleanup_status(owned, observations, *, ledger_complete, provider_cleanup_verified):
    """Require a trusted complete ownership ledger and observed absence.

    404 must mean an authenticated target API observation for the exact identity;
    an HTTP timeout, permission error, delete receipt or replacement is not proof.
    Provider cleanup is independent of Kubernetes deletion (e.g. retained EBS).
    """
    if ledger_complete is not True or provider_cleanup_verified is not True:
        return 'CLEANUP_REQUIRED'
    keys=('apiVersion','kind','namespace','name','uid')
    def key(row):
        if not isinstance(row,dict): return None
        values=tuple(row.get(k) for k in keys)
        return values if all(isinstance(v,str) and v for v in values) else None
    expected=[key(r) for r in owned]
    seen=[key(r) for r in observations]
    if (None in expected or None in seen or len(set(expected))!=len(expected)
            or len(set(seen))!=len(seen) or set(seen)!=set(expected)):
        return 'CLEANUP_REQUIRED'
    if any(r.get('absenceVerified') is not True or r.get('httpStatus')!=404 for r in observations):
        return 'CLEANUP_REQUIRED'
    return 'VERIFIED'


def summarize(plan, records, *, current_binding, approved_plan_digest, expected_run_id,
              expected_executor_id, run_started_at, now, cleanup, run_terminal):
    """Aggregate task results; never change migration readiness or approval.

    records: (ValidationEvidence, verified sanitized report dict) pairs obtained
    from the trusted evidence store, not browser input. The caller verifies the
    authenticated execution and report provenance independently.
    """
    by_task={}
    for evidence,report in records:
        by_task.setdefault(evidence.taskId,[]).append((evidence,report))
    rows=[]
    unknown=set(by_task)-{t.taskId for t in plan.tasks}
    for task in plan.tasks:
        matches=by_task.get(task.taskId,[])
        item={'taskId':task.taskId,'capability':task.capability,'validationMode':task.validationMode,
              'status':'PENDING_EVIDENCE','reason':'EVIDENCE_MISSING_OR_DUPLICATE'}
        if len(matches)==1:
            evidence,report=matches[0]
            checked=evaluate_evidence(plan,evidence,current_binding=current_binding,
                approved_plan_digest=approved_plan_digest,expected_run_id=expected_run_id,
                expected_executor_id=expected_executor_id,run_started_at=run_started_at,now=now)
            if checked['status']!='EVIDENCE_MATCHED':
                item['reason']=checked['reason']
            elif (not isinstance(report,dict) or digest(report)!=evidence.reportDigest
                    or report.get('outcome')!=evidence.outcome or report.get('mode')!=evidence.validationMode
                    or report.get('inputDigest')!=task.inputDigest):
                item['reason']='REPORT_BINDING_MISMATCH'
            else:
                item.update(status=evidence.outcome,reason='MATCHED_TASK_EVIDENCE')
        rows.append(item)
    if cleanup!='VERIFIED': status='CLEANUP_REQUIRED'
    elif run_terminal is not True or unknown: status='PENDING_EVIDENCE'
    elif any(r['status']=='FAILED' for r in rows): status='FAILED'
    elif any(r['status']=='REMEDIATION_REQUIRED' for r in rows): status='REMEDIATION_REQUIRED'
    elif any(r['status']!='PASSED' for r in rows): status='PENDING_EVIDENCE'
    else: status='CHECKS_PASSED'
    return {'status':status,'tasks':rows,'cleanupStatus':cleanup,'executionReady':False,
            'limitations':['Task results cover only tested inputs and contexts. Separate migration approval and readiness evaluation remain required.']}
