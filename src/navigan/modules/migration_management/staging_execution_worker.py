"""Separate create-only private staging worker; no automatic replay or deletion."""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import signal
import threading

from .staging_eks_writes import EksStagingWriteTransport
from .staging_execution import assert_absent, observe_runtime, ordered_tasks, stage_preflight
from .staging_preflight import verify_admission
from .staging_readiness import build_scope
from .validation_preparation import PreparationError, digest, require


def run_once(session, stopped, *, target_id, cluster_arn, region, role_arn, transaction=None,
             verify_registration=None, transport_factory=EksStagingWriteTransport,
             clock=lambda:datetime.now(timezone.utc)):
    if transaction is None:
        from navigan.shared.database import transaction
    if verify_registration is None:
        from .validation_worker import verified_registration as verify_registration
    secret="STAGING_WRITER_DB_SECRET_ARN"
    with transaction(secret) as db:
        job=db.execute("SELECT * FROM migration_management.staging_writer_claim()").fetchone()
    if not job:
        return {"processed":False}
    args=[job["stage_id"],job["lease_token"]]

    def inputs():
        require(not stopped.is_set(),"STAGING_WRITER_STOPPING")
        with transaction(secret) as db:
            row=db.execute("SELECT migration_management.staging_writer_inputs(%s,%s) AS inputs",args).fetchone()
        require(bool(row and row["inputs"]),"STAGING_WRITER_LEASE_INACTIVE")
        return row["inputs"]

    def persist(function,values):
        with transaction(secret) as db:
            row=db.execute(function,args+values).fetchone()
        require(row and row["done"],"STAGING_WRITER_RECEIPT_REJECTED")

    try:
        initial=inputs()
        scope=build_scope(initial["plan"],initial["migration"],initial["task_inputs"])
        plan=scope["plan"]
        reg=initial["registration"]
        deadline=datetime.fromisoformat(initial["deadline"])
        require(initial["stage_id"]==job["stage_id"] and initial["stage_digest"]==initial["approved_digest"]
                and initial["submitted_by"]!=initial["approved_by"]
                and reg["target_cluster_id"]==target_id==plan.binding.targetClusterId
                and reg["cluster_arn"]==cluster_arn and reg["worker_role_arn"]==role_arn
                and initial["admission_role_arn"]!=role_arn
                and set(scope["namespaces"])<=set(reg["allowed_namespaces"]),"STAGING_WRITER_BINDING_CHANGED")
        tasks=ordered_tasks(scope,initial["task_inputs"])

        def verify(row):
            require(digest(row)==digest(initial) and clock()<deadline,"STAGING_WRITER_BINDING_CHANGED")
            verified=verify_registration(plan,row["plan"]["context"],row["worker_context"],row["artifact_records"],
                cluster_arn=cluster_arn,region=region,role_arn=role_arn)
            require(verified["binding"]==plan.binding,"STAGING_WRITER_BINDING_CHANGED")
            run=verify_admission(scope,row["task_inputs"],row["evidence"],run_id=row["admission_job_id"],
                role_arn=row["admission_role_arn"],started_at=datetime.fromisoformat(row["admission_started_at"]),now=clock())
            stage_preflight(scope,run,row["preflight_report"],now=clock())
        verify(initial)

        def authorize():
            verify(inputs())

        authorize()
        transport=transport_factory(scope=scope,task_inputs=initial["task_inputs"],target_id=target_id,
            registered_arn=cluster_arn,region=region,allowed_namespaces=reg["allowed_namespaces"],role_arn=role_arn,session=session)
        # Recheck the whole target absence set and namespaces after approval,
        # then recheck each exact create identity immediately before intent.
        for ns in scope["namespaces"]:
            authorize()
            status,obj=transport.get(f"/api/v1/namespaces/{ns}")
            require(status==200 and obj.get("apiVersion")=="v1" and obj.get("kind")=="Namespace"
                    and (obj.get("metadata") or {}).get("name")==ns and (obj.get("metadata") or {}).get("uid")
                    and not (obj.get("metadata") or {}).get("deletionTimestamp")
                    and (obj.get("status") or {}).get("phase")=="Active","STAGING_NAMESPACE_UNAVAILABLE")
        for key in [k for _,k,_ in tasks]+scope["claims"]:
            authorize()
            assert_absent(transport,key)
        receipts={}
        for task,key,_ in tasks:
            authorize()
            assert_absent(transport,key)
            require(clock()+timedelta(seconds=12)<deadline,"STAGING_WRITE_WINDOW_EXHAUSTED")
            persist("SELECT migration_management.staging_writer_intent(%s,%s,%s,%s) AS done",[task.taskId,task.inputDigest])
            authorize()
            require(clock()+timedelta(seconds=10)<deadline,"STAGING_WRITE_WINDOW_EXHAUSTED")
            uid,rv=transport.create(task.taskId)
            persist("SELECT migration_management.staging_writer_receipt(%s,%s,%s,%s,%s) AS done",[task.taskId,uid,rv])
            receipts[task.taskId]=uid
        # Exact controller/PVC health only. No traffic, data, or application
        # transaction test. A deadline after confirmed creates is recorded as
        # VERIFICATION_PENDING, never as an automatic retry or false success.
        report=observe_runtime(scope,tasks,receipts,transport,authorize,clock=clock)
        until=min(deadline-timedelta(seconds=15),clock()+timedelta(seconds=90))
        while report["status"]!="HEALTHY" and clock()+timedelta(seconds=5)<until:
            if stopped.wait(5):
                break
            report=observe_runtime(scope,tasks,receipts,transport,authorize,clock=clock)
        authorize()
        persist("SELECT migration_management.staging_writer_complete(%s,%s,%s::jsonb) AS done",[json.dumps(report)])
        return {"processed":True,"status":"STAGED" if report["status"]=="HEALTHY" else "VERIFICATION_PENDING"}
    except Exception as error:
        with transaction(secret) as db:
            db.execute("SELECT migration_management.staging_writer_fail(%s,%s)",args)
        code=str(error) if isinstance(error,PreparationError) else ""
        return {"processed":True,"status":"RECONCILE_STATUS",
                "code":code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,100}",code) else "STAGING_WRITER_FAILED"}


def main():
    import boto3
    target=os.environ["MIGRATION_STAGING_WRITER_TARGET_ID"]
    cluster=os.environ["MIGRATION_STAGING_WRITER_CLUSTER_ARN"]
    region=os.environ["AWS_REGION"]
    role=os.environ["MIGRATION_STAGING_WRITER_ROLE_ARN"]
    require("DATABASE_URL" not in os.environ and re.fullmatch(r"CLU-[a-f0-9]{32}",target),"STAGING_WRITER_CONFIG_INVALID")
    stopped=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *_:stopped.set())
    session=boto3.Session(region_name=region)
    while not stopped.is_set():
        try:
            result=run_once(session,stopped,target_id=target,cluster_arn=cluster,region=region,role_arn=role)
        except Exception:
            result={"processed":False,"status":"FAILED","code":"STAGING_WRITER_UNAVAILABLE"}
        if result.get("processed") or result.get("status")=="FAILED":
            print(json.dumps(result),flush=True)
        stopped.wait(1 if result.get("processed") else 20)


if __name__=="__main__":
    main()
