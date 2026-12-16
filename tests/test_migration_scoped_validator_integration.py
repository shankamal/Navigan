"""Exercise the scoped queue under separate PostgreSQL session identities."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import uuid

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from navigan.modules.migration_management.validation_contracts import ValidationPlan, ValidationTask
from navigan.modules.migration_management.validation_preparation import digest
from navigan.modules.migration_management.validation_results import admission_evidence_record
from test_migration_planning_integration import create_validator_targets
from test_migration_validation_contracts import binding

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL"),
]


def seed_admission_plan(db, customer, environment, target, registered_digest, *, legacy=False):
    keys = {prefix: prefix + '-' + uuid.uuid4().hex for prefix in ('MIG', 'SRC', 'AWS', 'VAL', 'RUN')}
    connector = 'connector-' + uuid.uuid4().hex
    source_digest = 'a' * 64
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=10)
    target_config = {'clusterId': target}
    snapshot = {
        'connectorId': connector, 'sourceRevision': 1,
        'source': 'CLUSTER_MANAGEMENT_CONNECTOR', 'coverageComplete': False,
        'evidenceLevel': 'CONNECTOR_RUNTIME_INVENTORY', 'inventoryStatus': 'READY',
        'naviganClusterId': target, 'clusterName': target, 'clusterStatus': 'ACTIVE',
        'platform': 'EKS', 'inventoryExpiresAt': expires.isoformat(),
        'observedAt': now.isoformat(), 'expiresAt': expires.isoformat(),
    }
    doc = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'namespace': 'retailflow', 'name': 'web'}}
    task = ValidationTask(taskId='admission-1', capability='KUBERNETES_ADMISSION',
                          inputDigest=digest(doc), validationMode='TARGET_CONTEXT')
    plan = ValidationPlan(
        planId=keys['VAL'], version=1, tasks=[task], createdAt=now, validUntil=expires,
        executorRegistrationDigest=None if legacy else registered_digest,
        binding=binding(migrationId=keys['MIG'], sourceClusterId=keys['SRC'], workspaceId=keys['AWS'],
                        customerId=customer, environmentId=environment, targetClusterId=target,
                        sourceInventoryDigest=source_digest),
    )
    context = plan.binding.model_dump(mode='json')
    if not legacy:
        context['executorRegistrationDigest'] = registered_digest
    db.execute(
        """INSERT INTO migration_management.source_clusters
           (source_cluster_id,customer_id,name,location_type,registration_method,created_by,updated_by)
           VALUES (%s,%s,%s,'OTHER','LOCAL_KUBECONFIG','test','test')""",
        [keys['SRC'], customer, keys['SRC']],
    )
    db.execute(
        """INSERT INTO migration_management.migrations
           (migration_id,customer_id,name,source_platform,target_platform,source_configuration,
            target_configuration,status,created_by,updated_by)
           VALUES (%s,%s,%s,'EKS','EKS',%s,%s,'ASSESSMENT_READY','test','test')""",
        [keys['MIG'], customer, keys['MIG'], Jsonb({'sourceClusterId': keys['SRC']}), Jsonb(target_config)],
    )
    db.execute(
        """INSERT INTO migration_management.migration_source_inventories
           (migration_id,inventory_version,migration_version,schema_version,observed_at,source_kubernetes_version,
            inventory_digest,resource_count,resources,created_by)
           VALUES (%s,1,1,1,now(),'v1.37.0',%s,1,'[]','test')""",
        [keys['MIG'], source_digest],
    )
    db.execute(
        """INSERT INTO migration_management.migration_assessments
           (migration_id,assessment_version,migration_version,report_schema_version,source_kubernetes_version,
            observed_at,inventory_digest,compatibility_score,contains_blockers,inventory_summary,findings,created_by)
           VALUES (%s,1,1,1,'v1.37.0',now(),%s,100,false,'{}','[]','test')""",
        [keys['MIG'], source_digest],
    )
    db.execute(
        """INSERT INTO migration_management.artifact_workspaces
           (workspace_id,migration_id,customer_id,inventory_digest,inventory_version,source_cluster_id,
            migration_version,status,namespaces,manifest,bucket_name,manifest_key,manifest_version,manifest_sha256,created_by)
           VALUES (%s,%s,%s,%s,1,%s,1,'COLLECTED','["retailflow"]','{"artifacts":[]}', 'test',%s,'1',%s,'test')""",
        [keys['AWS'], keys['MIG'], customer, source_digest, keys['SRC'], keys['AWS'], source_digest],
    )
    db.execute(
        """INSERT INTO cluster_management.cluster_connectors
           (connector_id,cluster_id,token_sha256,status,created_by)
           VALUES (%s,%s,%s,'ACTIVE','test')""",
        [connector, target, source_digest],
    )
    db.execute(
        """INSERT INTO cluster_management.cluster_runtime_inventories
           (cluster_id,connector_id,source_revision,status,observed_at,expires_at)
           VALUES (%s,%s,1,'READY',%s,%s)""",
        [target, connector, now, expires],
    )
    db.execute(
        """INSERT INTO migration_management.migration_target_assessments
           (migration_id,target_cluster_id,assessment_version,target_snapshot,evidence_level,created_by)
           VALUES (%s,%s,1,%s,'CONNECTOR_RUNTIME_INVENTORY','test')""",
        [keys['MIG'], target, Jsonb(snapshot)],
    )
    db.execute(
        """INSERT INTO migration_management.validation_plans
           (plan_id,migration_id,target_platform,status,context,context_digest,prepared_plan,
            plan_digest,approved_plan_digest,created_by,submitted_by,approved_by)
           VALUES (%s,%s,'EKS','APPROVED',%s,%s,%s,%s,%s,'maker','maker','reviewer')""",
        [plan.planId, keys['MIG'], Jsonb(context), digest(context), Jsonb(plan.model_dump(mode='json')),
         plan.plan_digest(), plan.plan_digest()],
    )
    db.execute("INSERT INTO migration_management.validation_plan_inputs (plan_id,task_inputs) VALUES (%s,%s)",
               [plan.planId, Jsonb({task.taskId: doc})])
    return plan, keys['RUN'], doc


def as_session(db, login):
    db.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(login)))


def enqueue(db, plan, run):
    db.execute("SET LOCAL ROLE navigan_api")
    try:
        if plan.executorRegistrationDigest is not None:
            assert db.execute("SELECT migration_management.lock_registered_validation_dispatch(%s,%s) AS ready",
                              [plan.planId, plan.executorRegistrationDigest]).fetchone()['ready']
        db.execute("UPDATE migration_management.validation_plans SET status='QUEUED' WHERE plan_id=%s",
                   [plan.planId])
        db.execute(
            """INSERT INTO migration_management.validation_jobs (job_id,plan_id,plan_digest,status,deadline)
               VALUES (%s,%s,%s,'QUEUED',%s)""",
            [run, plan.planId, plan.plan_digest(), plan.validUntil],
        )
    finally:
        db.execute("RESET ROLE")


def test_registered_workers_cannot_claim_or_report_between_targets():
    with psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row) as db:
        db.execute((Path(__file__).resolve().parents[1] / 'database/bootstrap/roles.sql').read_text())
        customer, environment, targets = create_validator_targets(db)
        logins = ['worker_' + uuid.uuid4().hex for _ in targets[:2]]
        bindings, roles, seeded = [], [], []
        try:
            for idx, (target, login) in enumerate(zip(targets, logins)):
                db.execute(sql.SQL('CREATE ROLE {} LOGIN IN ROLE navigan_scoped_validator').format(sql.Identifier(login)))
                role = f'arn:aws:iam::111111111111:role/validator-{idx}'
                roles.append(role)
                db.execute("SET LOCAL ROLE navigan_validator_operator")
                assert db.execute(
                    'SELECT migration_management.enroll_target_validator(%s,0,%s::name,%s,%s) AS revision',
                    [target, login, role, ['retailflow']],
                ).fetchone()['revision'] == 1
                assert db.execute(
                    'SELECT migration_management.attest_target_validator(%s,1,%s,%s) AS ok',
                    [target, ['PRIVATE_ROUTING','DRY_RUN_GUARD','NAMESPACE_RBAC'], f'review-{idx}'],
                ).fetchone()['ok']
                db.execute("RESET ROLE")

                as_session(db, login)
                registration = db.execute('SELECT * FROM migration_management.scoped_validator_registration()').fetchone()
                assert registration['target_cluster_id'] == target
                assert registration['worker_role_arn'] == role
                assert registration['allowed_namespaces'] == ['retailflow']
                assert registration['cluster_arn'].endswith('/' + target)
                registration_digest = registration['binding_digest']
                bindings.append(registration_digest)
                assert db.execute(
                    'SELECT migration_management.scoped_validator_heartbeat(1,%s) AS ready',
                    [registration_digest],
                ).fetchone()['ready']
                db.execute("RESET SESSION AUTHORIZATION")
                seeded.append(seed_admission_plan(db, customer, environment, target, registration_digest))
            legacy = seed_admission_plan(db, customer, environment, targets[2], None, legacy=True)
            for plan, run, _ in [*seeded, legacy]:
                enqueue(db, plan, run)

            db.execute("SET LOCAL ROLE navigan_validator")
            assert db.execute("SELECT plan_id FROM migration_management.validation_plans WHERE plan_id=ANY(%s)",
                              [[plan.planId for plan, _, _ in [*seeded, legacy]]]).fetchall() == [
                {'plan_id': legacy[0].planId}
            ]
            assert db.execute("SELECT plan_id FROM migration_management.validation_worker_context WHERE plan_id=ANY(%s)",
                              [[plan.planId for plan, _, _ in [*seeded, legacy]]]).fetchall() == [
                {'plan_id': legacy[0].planId}
            ]
            db.execute("RESET ROLE")

            def refresh(resources, metrics):
                db.execute(
                    """UPDATE cluster_management.cluster_runtime_inventories
                       SET source_revision=source_revision+1, observed_at=clock_timestamp(),
                           expires_at=clock_timestamp()+interval '15 minutes',
                           resources=%s, metrics=%s WHERE cluster_id=%s""",
                    [Jsonb(resources), Jsonb(metrics), targets[0]],
                )

            refresh([], {'apiDiscoveryCoreV1': 1})
            as_session(db, logins[0])
            assert db.execute('SELECT * FROM migration_management.scoped_validator_claim()').fetchone() is None
            db.execute("RESET SESSION AUTHORIZATION")
            refresh([], {})
            claims = []
            for (plan, run, _), login in zip(seeded, logins):
                as_session(db, login)
                with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    db.execute('SELECT plan_id FROM migration_management.validation_plans')
                claim = db.execute('SELECT * FROM migration_management.scoped_validator_claim()').fetchone()
                assert claim['job_id'] == run
                assert db.execute('SELECT * FROM migration_management.scoped_validator_claim()').fetchone() is None
                claims.append(claim)
                db.execute("RESET SESSION AUTHORIZATION")

            def record(index):
                plan, run, document = seeded[index]
                task = plan.tasks[0]
                evidence, report = admission_evidence_record(
                    plan, task, document,
                    {'mode':'TARGET_CONTEXT','inputDigest':task.inputDigest,'check':'DRY_RUN_CREATE','outcome':'PASSED'},
                    run_id=run, executor_id='EXEC-' + digest(roles[index])[:32],
                    observed_at=datetime.now(timezone.utc), expires_at=plan.validUntil,
                )
                return Jsonb([{'evidence':evidence.model_dump(mode='json'),'report':report}])

            own = claims[0]
            params = [own['job_id'], own['lease_token']]
            refresh([{'kind': 'Node', 'name': 'changed'}], {})
            as_session(db, logins[0])
            assert db.execute('SELECT migration_management.scoped_validator_inputs(%s,%s,true) AS inputs',
                              params).fetchone()['inputs'] is None
            assert not db.execute('SELECT migration_management.scoped_validator_complete(%s,%s,%s) AS done',
                                  [*params, record(0)]).fetchone()['done']
            db.execute("RESET SESSION AUTHORIZATION")
            refresh([], {})
            as_session(db, logins[0])
            renewed = db.execute('SELECT migration_management.scoped_validator_inputs(%s,%s,true) AS inputs',
                                 params).fetchone()['inputs']
            assert renewed['worker_context']['target_snapshot']['sourceRevision'] == 1
            other = claims[1]
            assert not db.execute('SELECT migration_management.scoped_validator_inputs(%s,%s,true) AS inputs',
                                  [other['job_id'],other['lease_token']]).fetchone()['inputs']
            assert not db.execute('SELECT migration_management.scoped_validator_complete(%s,%s,%s) AS done',
                                  [other['job_id'],other['lease_token'],record(1)]).fetchone()['done']
            own = claims[0]
            assert db.execute('SELECT migration_management.scoped_validator_inputs(%s,%s,true) AS inputs',
                              [own['job_id'],own['lease_token']]).fetchone()['inputs']['task_inputs']
            assert db.execute('SELECT migration_management.scoped_validator_complete(%s,%s,%s) AS done',
                              [own['job_id'],own['lease_token'],record(0)]).fetchone()['done']
            db.execute("RESET SESSION AUTHORIZATION")

            db.execute("SET LOCAL ROLE navigan_validator_operator")
            assert db.execute('SELECT migration_management.disable_target_validator(%s,1) AS ok',
                              [targets[1]]).fetchone()['ok']
            db.execute("RESET ROLE")
            as_session(db, logins[1])
            assert not db.execute('SELECT migration_management.scoped_validator_heartbeat(1,%s) AS ready',
                                  [bindings[1]]).fetchone()['ready']
            assert not db.execute('SELECT migration_management.scoped_validator_inputs(%s,%s,true) AS inputs',
                                  [other['job_id'],other['lease_token']]).fetchone()['inputs']
            assert not db.execute('SELECT migration_management.scoped_validator_complete(%s,%s,%s) AS done',
                                  [other['job_id'],other['lease_token'],record(1)]).fetchone()['done']
            db.execute('SELECT migration_management.scoped_validator_fail(%s,%s)',
                       [other['job_id'],other['lease_token']])
            db.execute("RESET SESSION AUTHORIZATION")
            assert db.execute('SELECT status FROM migration_management.validation_jobs WHERE job_id=%s',
                              [other['job_id']]).fetchone()['status'] == 'FAILED'
            assert db.execute(
                'SELECT actor FROM migration_management.target_validator_audit WHERE target_cluster_id=%s AND action=%s',
                [targets[0],'READY'],
            ).fetchone()['actor'] == logins[0]
        finally:
            db.rollback()
