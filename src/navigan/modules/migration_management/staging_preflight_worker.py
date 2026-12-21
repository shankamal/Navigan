"""Dedicated private, read-only staging worker. Never executes admission or writes to EKS."""
from datetime import datetime, timezone
import json
import os
import re
import signal
import threading

from .staging_readiness import build_scope, collect_preflight
from .staging_preflight import validate_report, verify_admission
from .staging_eks_reads import EksStagingReadTransport
from .validation_preparation import PreparationError, digest, require


def run_once(session, stopped, *, target_id, cluster_arn, region, role_arn,
             transaction=None, verify_registration=None, transport_factory=EksStagingReadTransport,
             clock=lambda: datetime.now(timezone.utc)):
    if transaction is None:
        from navigan.shared.database import transaction
    if verify_registration is None:
        from .validation_worker import verified_registration as verify_registration
    secret = "STAGING_DB_SECRET_ARN"
    with transaction(secret) as db:
        job = db.execute("SELECT * FROM migration_management.staging_preflight_claim()").fetchone()
    if not job:
        return {"processed": False}

    def bound_inputs():
        require(not stopped.is_set(), "STAGING_WORKER_STOPPING")
        with transaction(secret) as db:
            row = db.execute("SELECT migration_management.staging_preflight_inputs(%s,%s) AS inputs",
                             [job["job_id"], job["lease_token"]]).fetchone()
        require(bool(row and row["inputs"]), "STAGING_LEASE_INACTIVE")
        return row["inputs"]

    try:
        initial = bound_inputs()
        scope = build_scope(initial["plan"], initial["migration"], initial["task_inputs"])
        plan = scope["plan"]
        registration = initial["registration"]
        require(registration["target_cluster_id"] == target_id == plan.binding.targetClusterId
                and registration["cluster_arn"] == cluster_arn and registration["worker_role_arn"] == role_arn
                and set(scope["namespaces"]) <= set(registration["allowed_namespaces"])
                and initial["admission_role_arn"] != role_arn, "STAGING_WORKER_BINDING_CHANGED")

        def verify(row):
            require(digest(row) == digest(initial), "STAGING_WORKER_BINDING_CHANGED")
            require(clock() < datetime.fromisoformat(row["deadline"]), "STAGING_LEASE_INACTIVE")
            verified = verify_registration(plan, row["plan"]["context"], row["worker_context"],
                                           row["artifact_records"], cluster_arn=cluster_arn,
                                           region=region, role_arn=role_arn)
            require(verified["binding"] == plan.binding, "STAGING_WORKER_BINDING_CHANGED")
            return verify_admission(scope, row["task_inputs"], row["evidence"], run_id=row["admission_job_id"],
                                    role_arn=row["admission_role_arn"],
                                    started_at=datetime.fromisoformat(row["admission_started_at"]), now=clock())

        # Verify immediately, then on every exact target/registry request and
        # again before persisting. DB function renews only the current lease.
        run = verify(initial)

        def authorize():
            verify(bound_inputs())

        authorize()
        transport = transport_factory(scope=scope, target_id=target_id, registered_arn=cluster_arn,
            region=region, allowed_namespaces=registration["allowed_namespaces"], role_arn=role_arn,
            session=session)
        report = collect_preflight(scope, run, exact_get=transport.get,
            ecr_client=lambda aws_region: session.client("ecr", region_name=aws_region),
            allowed_repositories=set(registration["allowed_repositories"]), authorize=authorize, clock=clock)
        authorize()
        validate_report(scope, run, report, now=clock())
        with transaction(secret) as db:
            result = db.execute("SELECT migration_management.staging_preflight_complete(%s,%s,%s::jsonb) AS done",
                                [job["job_id"], job["lease_token"], json.dumps(report)]).fetchone()
            require(result and result["done"], "STAGING_PREFLIGHT_COMPLETION_REJECTED")
        return {"processed": True, "status": "COMPLETED"}
    except Exception as error:
        with transaction(secret) as db:
            db.execute("SELECT migration_management.staging_preflight_fail(%s,%s)",
                       [job["job_id"], job["lease_token"]])
        code = str(error) if isinstance(error, PreparationError) else ""
        return {"processed": True, "status": "FAILED",
                "code": code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,100}", code) else "STAGING_PREFLIGHT_FAILED"}


def main():
    import boto3
    target = os.environ["MIGRATION_STAGING_TARGET_ID"]
    cluster = os.environ["MIGRATION_STAGING_CLUSTER_ARN"]
    region = os.environ["AWS_REGION"]
    role = os.environ["MIGRATION_STAGING_ROLE_ARN"]
    require("DATABASE_URL" not in os.environ and re.fullmatch(r"CLU-[a-f0-9]{32}", target),
            "STAGING_WORKER_CONFIGURATION_INVALID")
    stopped = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopped.set())
    session = boto3.Session(region_name=region)
    verification_enabled = os.environ.get("MIGRATION_STAGING_VERIFICATION_ENABLED") == "true"
    if verification_enabled and os.environ.get("MIGRATION_READINESS_PROBES") == "true":
        from .readiness_probe import start_probe
        start_probe(stopped, "preflight", target, cluster, region, role)
    while not stopped.is_set():
        verification_processed = False
        try:
            # Keep existing preflight handling intact. Verification has a
            # separate feature gate and does not invoke the absence workflow.
            result = run_once(session, stopped, target_id=target, cluster_arn=cluster, region=region, role_arn=role)
            if verification_enabled and not stopped.is_set():
                from .staging_verification import run_verification_once
                verified = run_verification_once(session, stopped, target_id=target, cluster_arn=cluster,
                                                 region=region, role_arn=role)
                if verified.get("processed"):
                    print(json.dumps({"operation": "staging-verification", **verified}), flush=True)
                    verification_processed = True
        except Exception:
            result = {"processed": False, "status": "FAILED", "code": "STAGING_WORKER_UNAVAILABLE"}
        if result.get("processed") or result.get("status") == "FAILED":
            print(json.dumps(result), flush=True)
        stopped.wait(1 if result.get("processed") or verification_processed else 20)


if __name__ == "__main__":
    main()
