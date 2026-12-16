"""Disposable PostgreSQL integration: separate identities, claims, revocation."""
from datetime import datetime, timezone
from pathlib import Path
import os
import uuid

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from test_migration_planning_integration import create_validator_targets
from test_migration_scoped_validator_integration import as_session, enqueue, seed_admission_plan
from navigan.modules.migration_management.validation_preparation import digest
from navigan.modules.migration_management.validation_results import admission_evidence_record

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL"),
]


@pytest.mark.parametrize("confirmed", [False, True])
def test_staging_preflight_registration_queue_and_lease_fencing(confirmed):
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        db.execute((Path(__file__).resolve().parents[1] / "database/bootstrap/roles.sql").read_text())
        customer, environment, targets = create_validator_targets(db)
        staged = []
        try:
            for target in targets[:2]:
                suffix = uuid.uuid4().hex
                admission = "adm_" + suffix
                staging = "pre_" + suffix
                admission_role = "arn:aws:iam::111111111111:role/" + admission
                staging_role = "arn:aws:iam::111111111111:role/" + staging
                db.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE navigan_scoped_validator").format(sql.Identifier(admission)))
                db.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE navigan_scoped_staging_preflight").format(sql.Identifier(staging)))
                db.execute("SET LOCAL ROLE navigan_validator_operator")
                assert db.execute("SELECT migration_management.enroll_target_validator(%s,0,%s::name,%s,%s) AS revision",
                    [target, admission, admission_role, ["retailflow"]]).fetchone()["revision"] == 1
                assert db.execute("SELECT migration_management.attest_target_validator(%s,1,%s,%s) AS ok",
                    [target, ["PRIVATE_ROUTING","DRY_RUN_GUARD","NAMESPACE_RBAC"], "admission-test"]).fetchone()["ok"]
                db.execute("RESET ROLE")
                as_session(db, admission)
                registration = db.execute("SELECT * FROM migration_management.scoped_validator_registration()").fetchone()
                binding = registration["binding_digest"]
                assert db.execute("SELECT migration_management.scoped_validator_heartbeat(1,%s) AS ok",
                                  [binding]).fetchone()["ok"]
                db.execute("RESET SESSION AUTHORIZATION")
                plan, run, doc = seed_admission_plan(db, customer, environment, target, binding)
                enqueue(db, plan, run)
                as_session(db, admission)
                job = db.execute("SELECT * FROM migration_management.scoped_validator_claim()").fetchone()
                assert job["job_id"] == run
                task = plan.tasks[0]
                ev, report = admission_evidence_record(plan, task, doc,
                    {"mode":"TARGET_CONTEXT","inputDigest":task.inputDigest,"check":"DRY_RUN_CREATE","outcome":"PASSED"},
                    run_id=run, executor_id="EXEC-"+digest(admission_role)[:32],
                    observed_at=datetime.now(timezone.utc), expires_at=plan.validUntil)
                assert db.execute("SELECT migration_management.scoped_validator_complete(%s,%s,%s) AS ok",
                    [run,job["lease_token"],Jsonb([{"evidence":ev.model_dump(mode="json"),"report":report}])]).fetchone()["ok"]
                db.execute("RESET SESSION AUTHORIZATION")
                db.execute("SET LOCAL ROLE navigan_staging_preflight_operator")
                params = [target, staging, staging_role, ["retailflow"],
                          ["111111111111.dkr.ecr.ap-south-1.amazonaws.com/retailflow/app"]]
                assert db.execute("SELECT migration_management.enroll_staging_preflight(%s,0,%s::name,%s,%s,%s) AS rev",
                                  params).fetchone()["rev"] == 1
                assert db.execute("SELECT migration_management.attest_staging_preflight(%s,1,%s,%s) AS ok",
                    [target,["PRIVATE_ROUTING","GET_ONLY_NAMESPACE_RBAC","EXACT_REGISTRY_SCOPE"],"preflight-test"]
                ).fetchone()["ok"]
                db.execute("RESET ROLE")
                db.execute("SET LOCAL ROLE navigan_api")
                args = [plan.binding.migrationId,plan.planId,plan.plan_digest()]
                assert db.execute("SELECT migration_management.staging_completed_inputs(%s,%s,%s) AS inputs",args
                    ).fetchone()["inputs"] == {task.taskId:doc}
                assert db.execute("SELECT migration_management.staging_completed_inputs(%s,%s,%s) AS inputs",
                    ["MIG-other",*args[1:]]).fetchone()["inputs"] is None
                preflight_id = db.execute("SELECT migration_management.enqueue_staging_preflight(%s,%s,%s,%s) AS id",
                    [*args,"engineer"]).fetchone()["id"]
                assert preflight_id.startswith("PRE-")
                assert db.execute("SELECT migration_management.enqueue_staging_preflight(%s,%s,%s,%s) AS id",
                    [*args,"engineer"]).fetchone()["id"] == preflight_id
                db.execute("RESET ROLE")
                staged.append((target,staging,preflight_id,args))
            claims = []
            for target, login, preflight_id, args in staged:
                as_session(db, login)
                with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    db.execute("SELECT * FROM migration_management.staging_preflight_jobs")
                with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    db.execute("SELECT * FROM migration_management.scoped_validator_claim()")
                claim = db.execute("SELECT * FROM migration_management.staging_preflight_claim()").fetchone()
                assert claim["job_id"] == preflight_id
                inputs = db.execute("SELECT migration_management.staging_preflight_inputs(%s,%s) AS data",
                    [preflight_id,claim["lease_token"]]).fetchone()["data"]
                assert inputs["registration"]["target_cluster_id"] == target
                assert inputs["plan"]["plan_id"] == args[1]
                assert len(inputs["evidence"]) == 1
                assert db.execute("SELECT * FROM migration_management.staging_preflight_claim()").fetchone() is None
                db.execute("RESET SESSION AUTHORIZATION")
                claims.append(claim)
            # Foreign lease cannot be read or completed even with a known token.
            foreign = claims[1]
            as_session(db, staged[0][1])
            assert db.execute("SELECT migration_management.staging_preflight_inputs(%s,%s) AS data",
                [foreign["job_id"],foreign["lease_token"]]).fetchone()["data"] is None
            assert not db.execute("SELECT migration_management.staging_preflight_fail(%s,%s) AS ok",
                [foreign["job_id"],foreign["lease_token"]]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            # Focused DB-bound receipt; full report shape is separately validated
            # by the worker and API. The fixture has one ConfigMap, no claims.
            receipt = Jsonb({"status":"PREFLIGHT_OBSERVED_WITH_BLOCKERS","executionReady":False,
                             "admissionCurrent":True,"observedAt":datetime.now(timezone.utc).isoformat(),
                             "targetResources":[{"action":"CREATE_CANDIDATE"}],
                             "controllerManagedClaims":[],"images":[],"namespaces":[{"active":True}]})
            own = claims[0]
            as_session(db, staged[0][1])
            assert not db.execute("SELECT migration_management.staging_preflight_complete(%s,%s,%s) AS ok",
                [foreign["job_id"],foreign["lease_token"],receipt]).fetchone()["ok"]
            assert db.execute("SELECT migration_management.staging_preflight_complete(%s,%s,%s) AS ok",
                [own["job_id"],own["lease_token"],receipt]).fetchone()["ok"]
            assert not db.execute("SELECT migration_management.staging_preflight_complete(%s,%s,%s) AS ok",
                [own["job_id"],own["lease_token"],receipt]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            db.execute("SET LOCAL ROLE navigan_api")
            assert db.execute("SELECT migration_management.read_staging_preflight(%s,%s,%s) AS data",
                staged[0][3]).fetchone()["data"]["status"] == "COMPLETED"
            db.execute("RESET ROLE")
            # Staging writes are distinct from both preflight and admission,
            # and are not queued by the completed admission result.
            target, preflight_login, preflight_id, args = staged[0]
            writer = "writer_" + uuid.uuid4().hex
            writer_role = "arn:aws:iam::111111111111:role/" + writer
            db.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE navigan_scoped_staging_writer").format(sql.Identifier(writer)))
            db.execute("SET LOCAL ROLE navigan_staging_writer_operator")
            guard = db.execute("SELECT migration_management.staging_writer_guard_scope(%s) AS scope",
                               [args[1]]).fetchone()["scope"]
            assert guard["identities"] == [{"apiVersion":"v1","kind":"ConfigMap","namespace":"retailflow","name":"web"}]
            checks = ["PRIVATE_ROUTING","CREATE_ONLY_EXACT_SCOPE","TARGET_SECRETS_CONFIGURED",
                      "TARGET_NODE_PULL_AUTHORIZED","STAGING_TRAFFIC_ISOLATED","TARGET_DATA_DISPOSITION_APPROVED"]
            assert db.execute("SELECT migration_management.attest_staging_writer(%s,0,%s,%s::name,%s,%s,%s) AS rev",
                [target,args[1],writer,writer_role,checks,"writer-test"]).fetchone()["rev"] == 1
            db.execute("RESET ROLE")
            db.execute("SET LOCAL ROLE navigan_api")
            stage_id = db.execute("SELECT migration_management.submit_staging_execution(%s,%s,%s,%s,%s) AS id",
                [*args,preflight_id,"engineer"]).fetchone()["id"]
            assert stage_id.startswith("STG-")
            read_sql = "SELECT migration_management.read_staging_execution(%s,%s) AS stage"
            stage = db.execute(read_sql,args[:2]).fetchone()["stage"]
            assert stage["status"] == "SUBMITTED"
            assert stage["targetEvidenceReference"] == "writer-test"
            transition_sql = "SELECT migration_management.change_staging_execution(%s,%s,%s,%s,%s,%s) AS ok"
            assert not db.execute(transition_sql,[*args[:2],stage["version"],stage["stageDigest"],"engineer","approve"]).fetchone()["ok"]
            assert db.execute(transition_sql,[*args[:2],stage["version"],stage["stageDigest"],"architect","approve"]).fetchone()["ok"]
            stage = db.execute(read_sql,args[:2]).fetchone()["stage"]
            assert not db.execute(transition_sql,[*args[:2],stage["version"],stage["stageDigest"],"architect","execute"]).fetchone()["ok"]
            assert db.execute(transition_sql,[*args[:2],stage["version"],stage["stageDigest"],"engineer","execute"]).fetchone()["ok"]
            db.execute("RESET ROLE")
            as_session(db, preflight_login)
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("SELECT * FROM migration_management.staging_writer_claim()")
            db.execute("RESET SESSION AUTHORIZATION")
            as_session(db, writer)
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("SELECT * FROM migration_management.staging_execution_plans")
            stage_claim = db.execute("SELECT * FROM migration_management.staging_writer_claim()").fetchone()
            assert stage_claim["stage_id"] == stage_id
            lease_args = [stage_id, stage_claim["lease_token"]]
            worker_inputs = db.execute("SELECT migration_management.staging_writer_inputs(%s,%s) AS data",lease_args).fetchone()["data"]
            assert worker_inputs["stage_id"] == stage_id
            task_id = next(iter(worker_inputs["task_inputs"]))
            task_digest = digest(worker_inputs["task_inputs"][task_id])
            assert db.execute("SELECT migration_management.staging_writer_intent(%s,%s,%s,%s) AS ok",
                [*lease_args,task_id,task_digest]).fetchone()["ok"]
            assert not db.execute("SELECT migration_management.staging_writer_intent(%s,%s,%s,%s) AS ok",
                [*lease_args,task_id,task_digest]).fetchone()["ok"]
            if confirmed:
                assert db.execute("SELECT migration_management.staging_writer_receipt(%s,%s,%s,%s,%s) AS ok",
                    [*lease_args,task_id,"uid-historical","42"]).fetchone()["ok"]
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("SELECT * FROM migration_management.staging_verification_claim()")
            # An uncertain POST retains its journal, fences new work and never retries.
            assert db.execute("SELECT migration_management.staging_writer_fail(%s,%s) AS ok",lease_args).fetchone()["ok"]
            assert db.execute("SELECT migration_management.staging_writer_inputs(%s,%s) AS data",lease_args).fetchone()["data"] is None
            db.execute("RESET SESSION AUTHORIZATION")
            db.execute("SET LOCAL ROLE navigan_api")
            stage = db.execute(read_sql,args[:2]).fetchone()["stage"]
            assert stage["status"] == ("VERIFICATION_PENDING" if confirmed else "CLEANUP_REQUIRED")
            assert stage["receipts"][0]["status"] == ("CREATED" if confirmed else "INTENT")
            assert db.execute("SELECT migration_management.submit_staging_execution(%s,%s,%s,%s,%s) AS id",
                [*args,preflight_id,"engineer"]).fetchone()["id"] is None
            db.execute("RESET ROLE")
            verify_historical_stage(db, target, preflight_login, staged[1][1], args, stage_id, confirmed)
            db.execute("UPDATE migration_management.staging_preflight_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE job_id=%s",
                       [foreign["job_id"]])
            as_session(db, staged[1][1])
            assert db.execute("SELECT migration_management.staging_preflight_inputs(%s,%s) AS data",
                [foreign["job_id"],foreign["lease_token"]]).fetchone()["data"] is None
            assert not db.execute("SELECT migration_management.staging_preflight_complete(%s,%s,%s) AS ok",
                [foreign["job_id"],foreign["lease_token"],receipt]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
            db.execute("SET LOCAL ROLE navigan_staging_preflight_operator")
            assert db.execute("SELECT migration_management.disable_staging_preflight(%s,1) AS ok",
                [staged[1][0]]).fetchone()["ok"]
            db.execute("RESET ROLE")
            as_session(db, staged[1][1])
            assert db.execute("SELECT migration_management.staging_preflight_inputs(%s,%s) AS data",
                [foreign["job_id"],foreign["lease_token"]]).fetchone()["data"] is None
            assert not db.execute("SELECT migration_management.staging_preflight_complete(%s,%s,%s) AS ok",
                [foreign["job_id"],foreign["lease_token"],receipt]).fetchone()["ok"]
            db.execute("RESET SESSION AUTHORIZATION")
        finally:
            db.rollback()

def verify_historical_stage(db, target, login, foreign_login, args, stage_id, confirmed):
    # Advance the disposable fixture into the past without sleeping or changing
    # production records. Keep the seal consistent with its historical deadline.
    db.execute("""WITH times AS (SELECT clock_timestamp()-interval '30 seconds' AS deadline)
        UPDATE migration_management.staging_execution_plans s SET
        deadline=t.deadline,created_at=t.deadline-interval '2 minutes',
        stage_digest=encode(sha256(convert_to(jsonb_build_array('CREATE_ONLY',s.stage_id,s.migration_id,
          s.admission_plan_id,s.admission_digest,s.preflight_id,s.preflight_report_digest,s.target_cluster_id,
          s.registration_digest,t.deadline,s.submitted_by)::text,'UTF8')),'hex'),
        approved_digest=encode(sha256(convert_to(jsonb_build_array('CREATE_ONLY',s.stage_id,s.migration_id,
          s.admission_plan_id,s.admission_digest,s.preflight_id,s.preflight_report_digest,s.target_cluster_id,
          s.registration_digest,t.deadline,s.submitted_by)::text,'UTF8')),'hex')
        FROM times t WHERE s.stage_id=%s""", [stage_id])
    db.execute("""UPDATE migration_management.staging_execution_receipts r
        SET created_at=s.deadline-interval '1 minute',
            confirmed_at=CASE WHEN r.status='CREATED' THEN s.deadline-interval '10 seconds' ELSE NULL END
        FROM migration_management.staging_execution_plans s WHERE r.stage_id=s.stage_id AND s.stage_id=%s""", [stage_id])
    # The existing admission fixture has no source-preparation report; add the
    # empty, sealed claim scope of its single ConfigMap for this isolated DB test.
    context = db.execute("SELECT context FROM migration_management.validation_plans WHERE plan_id=%s",
                         [args[1]]).fetchone()["context"]
    context["sourcePreparation"] = {"targetPreview":{"report":{"controllerManagedClaims":[]}}}
    db.execute("UPDATE migration_management.validation_plans SET context=%s,context_digest=%s WHERE plan_id=%s",
               [Jsonb(context),digest(context),args[1]])
    original = db.execute("SELECT * FROM migration_management.staging_execution_plans WHERE stage_id=%s",
                          [stage_id]).fetchone()
    receipts = db.execute("SELECT * FROM migration_management.staging_execution_receipts WHERE stage_id=%s",
                          [stage_id]).fetchall()
    request = [*args[:2],original["stage_digest"],original["version"],"engineer"]
    enqueue_sql = "SELECT migration_management.enqueue_staging_verification(%s,%s,%s,%s,%s) AS id"
    as_session(db, login)
    assert db.execute("SELECT * FROM migration_management.staging_verification_claim()").fetchone() is None
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
        db.execute("SELECT * FROM migration_management.staging_verification_evidence")
    db.execute("RESET SESSION AUTHORIZATION")
    db.execute("SET LOCAL ROLE navigan_api")
    # No verification while the writer remains enabled.
    assert db.execute(enqueue_sql,request).fetchone()["id"] is None
    db.execute("RESET ROLE")
    db.execute("SET LOCAL ROLE navigan_staging_writer_operator")
    assert db.execute("SELECT migration_management.disable_staging_writer(%s,1) AS ok",[target]).fetchone()["ok"]
    db.execute("RESET ROLE")
    db.execute("SET LOCAL ROLE navigan_api")
    job = db.execute(enqueue_sql,request).fetchone()["id"]
    if not confirmed:
        assert job is None
        db.execute("RESET ROLE")
        return
    assert job.startswith("VRF-")
    assert db.execute(enqueue_sql,request).fetchone()["id"] == job
    db.execute("RESET ROLE")
    as_session(db, foreign_login)
    assert db.execute("SELECT * FROM migration_management.staging_verification_claim()").fetchone() is None
    db.execute("RESET SESSION AUTHORIZATION")
    as_session(db, login)
    lease = db.execute("SELECT * FROM migration_management.staging_verification_claim()").fetchone()
    assert lease["job_id"] == job
    token = lease["lease_token"]
    inputs_sql = "SELECT migration_management.staging_verification_inputs(%s,%s) AS data"
    complete_sql = "SELECT migration_management.staging_verification_complete(%s,%s,%s) AS ok"
    assert db.execute(inputs_sql,[job,token]).fetchone()["data"]["stage_id"] == stage_id
    db.execute("RESET SESSION AUTHORIZATION")
    as_session(db, foreign_login)
    assert db.execute(inputs_sql,[job,token]).fetchone()["data"] is None
    db.execute("RESET SESSION AUTHORIZATION")
    as_session(db, login)
    report = {"status":"HEALTHY","observedAt":datetime.now(timezone.utc).isoformat(),
              "resources":[{**receipts[0]["identity"],"status":"CONFIGURED"}],
              "controllerManagedClaims":[],"healthScope":"CONTROLLER_READINESS_AND_PVC_BINDING",
              "applicationFunctionalHealth":"NOT_TESTED","dataMigration":"NOT_PERFORMED","trafficCutover":"NOT_PERFORMED"}
    assert not db.execute(complete_sql,[job,token,Jsonb({**report,"resources":[]})]).fetchone()["ok"]
    assert db.execute(complete_sql,[job,token,Jsonb(report)]).fetchone()["ok"]
    assert not db.execute(complete_sql,[job,token,Jsonb(report)]).fetchone()["ok"]
    db.execute("RESET SESSION AUTHORIZATION")
    db.execute("SET LOCAL ROLE navigan_api")
    observed = db.execute("SELECT migration_management.read_staging_verification(%s,%s) AS data",args[:2]).fetchone()["data"]
    assert observed["latest"]["status"] == "PASSED"
    assert observed["latest"]["report"] == report
    db.execute("RESET ROLE")
    assert db.execute("SELECT * FROM migration_management.staging_execution_plans WHERE stage_id=%s",
                      [stage_id]).fetchone() == original
    assert db.execute("SELECT * FROM migration_management.staging_execution_receipts WHERE stage_id=%s",
                      [stage_id]).fetchall() == receipts
