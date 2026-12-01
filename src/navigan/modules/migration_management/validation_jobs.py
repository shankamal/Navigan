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


def claim(db, adapters=None):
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
        "ORDER BY j.created_at FOR UPDATE OF j SKIP LOCKED LIMIT 1) "
        "UPDATE migration_management.validation_jobs j SET status='RUNNING', "
        "lease_token=%s,lease_until=LEAST(deadline,now()+interval '2 minutes'),updated_at=now() "
        "FROM candidate c WHERE j.job_id=c.job_id RETURNING j.*",
        [supported, token],
    ).fetchone()


def renew(db, job):
    return bool(db.execute(
        "UPDATE migration_management.validation_jobs SET lease_until=LEAST(deadline,now()+interval '2 minutes'),updated_at=now() "
        "WHERE job_id=%s AND status='RUNNING' AND lease_token=%s AND lease_until>now() "
        "AND deadline>now() RETURNING job_id", [job['job_id'], job['lease_token']],
    ).fetchone())


def require_reconciliation(db):
    """Never infer cleanup from an expired lease or cancelled execution."""
    return db.execute(
        "UPDATE migration_management.validation_jobs SET status='CLEANUP_REQUIRED', "
        "lease_token=NULL,lease_until=NULL,updated_at=now() WHERE "
        "(status='RUNNING' AND (lease_until<=now() OR deadline<=now())) "
        "OR status='CANCEL_REQUESTED' RETURNING job_id,plan_id", [],
    ).fetchall()
