"""Durable queue primitives for the separate, authorized validation worker.

No worker is registered or launched here. Expired execution leases require
reconciliation, never blind replay of potentially mutating probes.
"""
from typing import Protocol
import uuid


class TargetValidationAdapter(Protocol):
    """Future trusted adapter; never selected from a browser-supplied URL."""
    def verify_target(self, plan): ...
    def validate(self, plan, task, run_id): ...
    def reconcile_and_cleanup(self, plan, run_id): ...


# Empty until an reviewed target-side execution transport is implemented.
ADAPTERS = {}


def claim(db, adapters=None, *, target_id=None):
    supported = sorted((ADAPTERS if adapters is None else adapters).keys())
    if not supported:
        return None
    token = uuid.uuid4().hex
    return db.execute(
        "WITH candidate AS (SELECT j.job_id FROM migration_management.validation_jobs j "
        "JOIN migration_management.validation_plans p ON p.plan_id=j.plan_id "
        "WHERE j.status='QUEUED' AND p.status='QUEUED' "
        "AND p.target_platform=ANY(%s) AND p.approved_plan_digest=j.plan_digest "
        "AND p.plan_digest=j.plan_digest AND j.deadline>now() "
        "AND p.context->>'executorRegistrationDigest' IS NULL "
        + ("AND p.context->>'targetClusterId'=%s "
           "AND EXISTS(SELECT 1 FROM migration_management.validation_plan_inputs i WHERE i.plan_id=p.plan_id) "
           if target_id else "") +
        "ORDER BY j.created_at FOR UPDATE OF j SKIP LOCKED LIMIT 1) "
        "UPDATE migration_management.validation_jobs j SET status='RUNNING', "
        "lease_token=%s,lease_until=LEAST(deadline,now()+interval '2 minutes'),updated_at=now() "
        "FROM candidate c WHERE j.job_id=c.job_id RETURNING j.*",
        [supported, *([target_id] if target_id else []), token],
    ).fetchone()


def renew(db, job):
    return bool(db.execute(
        "UPDATE migration_management.validation_jobs SET lease_until=LEAST(deadline,now()+interval '2 minutes'),updated_at=now() "
        "WHERE job_id=%s AND status='RUNNING' AND lease_token=%s AND lease_until>now() "
        "AND deadline>now() RETURNING job_id", [job['job_id'], job['lease_token']],
    ).fetchone())


def fail_admission_job(db, job):
    """Close only this worker's live admission lease after a failed check."""
    db.execute(
        """WITH failed AS (
            UPDATE migration_management.validation_jobs
            SET status='FAILED', lease_token=NULL, lease_until=NULL, updated_at=clock_timestamp()
            WHERE job_id=%s AND plan_id=%s AND plan_digest=%s AND lease_token=%s
              AND status='RUNNING' AND lease_until>clock_timestamp() AND deadline>clock_timestamp()
            RETURNING plan_id, plan_digest
        )
        UPDATE migration_management.validation_plans p
        SET status='FAILED', version=version+1, updated_at=clock_timestamp()
        FROM failed f WHERE p.plan_id=f.plan_id AND p.approved_plan_digest=f.plan_digest
          AND p.plan_digest=f.plan_digest AND p.status='QUEUED'""",
        [job['job_id'], job['plan_id'], job['plan_digest'], job['lease_token']],
    )


def expire_admission_jobs(db, target_id):
    """Expire only this target's dry-run jobs. Expired work is never replayed."""
    db.execute(
        """WITH expired AS (
            UPDATE migration_management.validation_jobs j
            SET status='FAILED', lease_token=NULL, lease_until=NULL, updated_at=clock_timestamp()
            FROM migration_management.validation_plans p
            JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
            WHERE j.plan_id=p.plan_id AND p.status='QUEUED' AND p.target_platform='EKS'
              AND p.context->>'targetClusterId'=%s AND p.approved_plan_digest=j.plan_digest
              AND p.context->>'executorRegistrationDigest' IS NULL
              AND p.plan_digest=j.plan_digest
              AND ((j.status='QUEUED' AND j.deadline<=clock_timestamp())
                   OR (j.status='RUNNING' AND j.lease_until<=clock_timestamp()))
            RETURNING j.plan_id, j.plan_digest
        )
        UPDATE migration_management.validation_plans p
        SET status='FAILED', version=version+1, updated_at=clock_timestamp()
        FROM expired e WHERE p.plan_id=e.plan_id AND p.approved_plan_digest=e.plan_digest
          AND p.plan_digest=e.plan_digest AND p.status='QUEUED'""",
        [target_id],
    )


def require_reconciliation(db):
    """Never infer cleanup from an expired lease or cancelled execution."""
    return db.execute(
        "UPDATE migration_management.validation_jobs SET status='CLEANUP_REQUIRED', "
        "lease_token=NULL,lease_until=NULL,updated_at=now() WHERE "
        "(status='RUNNING' AND (lease_until<=now() OR deadline<=now())) "
        "OR status='CANCEL_REQUESTED' RETURNING job_id,plan_id", [],
    ).fetchall()


def assert_live_lease(db, job, plan, current_binding):
    from .validation_core import require
    plan_digest = plan.plan_digest()
    require(
        job.get("plan_id") == plan.planId
        and job.get("plan_digest") == plan_digest
        and bool(job.get("job_id"))
        and bool(job.get("lease_token")),
        "VALIDATION_LEASE_PLAN_MISMATCH",
    )
    require(current_binding() == plan.binding, "VALIDATION_BINDING_CHANGED")
    active = db.execute(
        "SELECT j.job_id FROM migration_management.validation_jobs j "
        "JOIN migration_management.validation_plans p ON p.plan_id=j.plan_id "
        "WHERE j.job_id=%s AND j.plan_id=%s AND j.plan_digest=%s "
        "AND j.lease_token=%s AND j.status='RUNNING' "
        "AND j.lease_until>clock_timestamp() AND j.deadline>clock_timestamp() "
        "AND p.status='QUEUED' AND p.target_platform=%s "
        "AND p.plan_digest=j.plan_digest AND p.approved_plan_digest=j.plan_digest "
        "AND %s<=clock_timestamp() AND %s>clock_timestamp()",
        [
            job["job_id"], plan.planId, plan_digest, job["lease_token"],
            plan.binding.targetPlatform, plan.createdAt, plan.validUntil,
        ],
    ).fetchone()
    require(bool(active), "VALIDATION_LEASE_INACTIVE")


def run_leased_nonpersisting_check(db, job, plan, task, task_input, transport, *, current_binding,
                                    verify_worker_lease=None):
    """Run one scoped check using a verified binding and a claimed, approved job."""
    from .validation_core import require
    from .validation_integration import run_nonpersisting_check

    def assert_authorized(capability, input_digest):
        require(
            capability == task.capability and input_digest == task.inputDigest,
            "VALIDATION_TASK_AUTHORIZATION_MISMATCH",
        )
        if verify_worker_lease is not None:
            verify_worker_lease()
        else:
            assert_live_lease(db, job, plan, current_binding)

    return run_nonpersisting_check(plan, task, task_input, transport, assert_authorized)


def run_eks_admission_job(
    db, job, plan, task_inputs, *, session, load_target_registration, verify_worker_lease=None,
):
    """Run admission checks with server-owned target registration and task inputs.

    The dedicated worker supplies its AWS session and a loader that verifies
    current registration and binding against trusted backend records.
    """
    from .validation_core import CheckError, namespace_policy_observation, require
    from .validation_eks_credentials import EksTokenProvider
    from .validation_eks_transport import EksValidationTransport
    from .validation_placement import placement_observations
    from .validation_preparation import digest, validate_admission_document

    require(plan.binding.targetPlatform == "EKS", "VALIDATION_EKS_TARGET_REQUIRED")
    require(
        job.get("plan_id") == plan.planId
        and job.get("plan_digest") == plan.plan_digest()
        and bool(job.get("job_id"))
        and bool(job.get("lease_token")),
        "VALIDATION_LEASE_PLAN_MISMATCH",
    )
    require(
        isinstance(task_inputs, dict)
        and set(task_inputs) == {task.taskId for task in plan.tasks},
        "VALIDATION_TASK_INPUTS_MISMATCH",
    )
    namespaces = set()
    for task in plan.tasks:
        document = task_inputs[task.taskId]
        require(
            task.capability == "KUBERNETES_ADMISSION"
            and task.validationMode == "TARGET_CONTEXT"
            and digest(document) == task.inputDigest,
            "VALIDATION_TASK_INPUTS_MISMATCH",
        )
        _, _, namespace, _ = validate_admission_document(document)
        namespaces.add(namespace)

    registration = load_target_registration()
    require(registration["binding"] == plan.binding, "VALIDATION_BINDING_CHANGED")

    def current_binding():
        current = load_target_registration()
        # A role or endpoint registration change also invalidates this run.
        require(current == registration, "VALIDATION_EKS_REGISTRATION_CHANGED")
        return current["binding"]

    region = registration["region"]
    cluster_arn = registration["clusterArn"]
    token_provider = EksTokenProvider(
        session=session, cluster_name=cluster_arn.rsplit("/", 1)[-1],
        region=region, expected_role_arn=registration["workerRoleArn"],
    )
    transport = EksValidationTransport(
        registered_arn=cluster_arn, region=region, namespaces=namespaces,
        token_provider=token_provider, client=session.client("eks", region_name=region),
        **({'private_only': True} if verify_worker_lease is not None else {}),
    )
    def check_worker_lease():
        if verify_worker_lease is not None:
            require(current_binding() == plan.binding, "VALIDATION_BINDING_CHANGED")
            verify_worker_lease()
        else:
            assert_live_lease(db, job, plan, current_binding)

    quota_by_namespace = {
        namespace: namespace_policy_observation(transport, namespace, check_worker_lease)
        for namespace in sorted(namespaces)
    }
    admission_blockers = {
        "EKS_VALIDATION_HTTP_403": "Review validator RBAC and target admission policy.",
        "EKS_VALIDATION_HTTP_404": "Verify the target namespace and that the API resource is served.",
        "EKS_VALIDATION_HTTP_409": "Review target conflicts or existing resource ownership.",
        "EKS_VALIDATION_HTTP_422": "Review the rendered definition against the target schema and admission policy.",
    }
    results = {}
    for task in plan.tasks:
        try:
            results[task.taskId] = run_leased_nonpersisting_check(
                db, job, plan, task, task_inputs[task.taskId], transport,
                current_binding=current_binding, verify_worker_lease=check_worker_lease,
            )
        except CheckError as error:
            code = str(error)
            if code not in admission_blockers:
                raise
            results[task.taskId] = {
                "outcome": "REMEDIATION_REQUIRED",
                "mode": "TARGET_CONTEXT",
                "check": "DRY_RUN_CREATE",
                "inputDigest": task.inputDigest,
                "reason": code,
                "limitations": [admission_blockers[code]],
            }
        namespace = task_inputs[task.taskId]["metadata"]["namespace"]
        results[task.taskId]["namespacePolicy"] = quota_by_namespace[namespace]
        results[task.taskId]["placement"] = placement_observations(
            task_inputs[task.taskId], registration.get("targetInventory") or {},
        )
    return results


def record_eks_admission_run(
    db, job, plan, task_inputs, results, *, current_binding,
    executor_id, observed_at, expires_at,
):
    """Persist a full admission run and close the job in one caller transaction."""
    from .validation_core import require
    from .validation_results import persist_admission_evidence

    task_ids = {task.taskId for task in plan.tasks}
    require(
        isinstance(results, dict) and set(results) == task_ids
        and isinstance(task_inputs, dict) and set(task_inputs) == task_ids,
        "VALIDATION_ADMISSION_RESULTS_INCOMPLETE",
    )
    require(current_binding() == plan.binding, "VALIDATION_BINDING_CHANGED")
    for task in plan.tasks:
        persist_admission_evidence(
            db, job, plan, task, task_inputs[task.taskId], results[task.taskId],
            executor_id=executor_id, observed_at=observed_at, expires_at=expires_at,
        )

    # Evidence writes lock the approved plan and running job for this transaction.
    # Recheck expiry immediately before transitioning both records.
    row = db.execute(
        """WITH finished_job AS (
               UPDATE migration_management.validation_jobs j
               SET status = 'COMPLETED', lease_token = NULL, lease_until = NULL,
                   updated_at = clock_timestamp()
               WHERE j.job_id = %s AND j.plan_id = %s AND j.plan_digest = %s
                 AND j.lease_token = %s AND j.status = 'RUNNING'
                 AND j.lease_until > clock_timestamp() AND j.deadline > clock_timestamp()
                 AND %s > clock_timestamp()
               RETURNING j.plan_id, j.plan_digest
           )
           UPDATE migration_management.validation_plans p
           SET status = 'COMPLETED', version = version + 1, updated_at = clock_timestamp()
           FROM finished_job j
           WHERE p.plan_id = j.plan_id AND p.plan_digest = j.plan_digest
             AND p.approved_plan_digest = j.plan_digest AND p.status = 'QUEUED'
           RETURNING p.plan_id""",
        [job["job_id"], plan.planId, plan.plan_digest(), job["lease_token"], plan.validUntil],
    ).fetchone()
    require(bool(row), "VALIDATION_ADMISSION_COMPLETION_REJECTED")
