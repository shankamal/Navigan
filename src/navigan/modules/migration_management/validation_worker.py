"""Run approved EKS admission jobs with the dedicated validator identity."""

from datetime import datetime, timezone
import json
import os
import re
import signal
import threading

import boto3

from navigan.shared.database import transaction
from .discovery_coverage import _freshness
from .validation_contracts import ValidationPlan
from .validation_core import CheckError, require
from .validation_jobs import (
    claim, expire_admission_jobs, fail_admission_job, record_eks_admission_run, renew, run_eks_admission_job,
)
from .validation_preparation import PreparationError, digest


def load_inputs(db, job, target_id):
    row = db.execute(
        """SELECT p.context, p.prepared_plan, i.task_inputs
           FROM migration_management.validation_plans p
           JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
           WHERE p.plan_id=%s AND p.target_platform='EKS' AND p.status='QUEUED'
             AND p.plan_digest=%s AND p.approved_plan_digest=p.plan_digest
             AND p.context->>'targetClusterId'=%s""",
        [job['plan_id'], job['plan_digest'], target_id],
    ).fetchone()
    require(bool(row), 'VALIDATION_ADMISSION_INPUTS_UNAVAILABLE')
    plan = ValidationPlan.model_validate_json(json.dumps(row['prepared_plan']))
    binding = plan.binding
    require(plan.planId == job['plan_id'] and plan.plan_digest() == job['plan_digest']
            and binding.targetClusterId == target_id and binding.targetPlatform == 'EKS',
            'VALIDATION_ADMISSION_INPUTS_CHANGED')
    return plan, row['context'], row['task_inputs']


def load_registration(db, plan, context, *, cluster_arn, region, role_arn):
    row = db.execute(
        "SELECT * FROM migration_management.validation_worker_context WHERE plan_id=%s",
        [plan.planId],
    ).fetchone()
    require(bool(row), 'VALIDATION_BINDING_CHANGED')
    binding = plan.binding
    target = row['target_identity']
    config = row['target_configuration']
    snapshot = row['target_snapshot']
    source_preparation = context.get('sourcePreparation') or {}
    require(
        row['migration_version'] == binding.migrationVersion
        and digest(row['planning_draft']) == binding.scopeDigest
        and digest(config) == context.get('targetConfigurationDigest')
        and digest(snapshot) == binding.targetInventoryDigest
        and digest(target) == binding.targetIdentityDigest
        and target['cluster_name'] == cluster_arn.rsplit('/', 1)[-1] == config.get('clusterName')
        and target['cluster_id'] == binding.targetClusterId
        and target['customer_id'] == binding.customerId
        and target['environment_id'] == binding.environmentId == config.get('environmentId')
        and target['environment_approved_version'] == config.get('environmentApprovedVersion')
        and digest(row['source_discovery']) == source_preparation.get('sourceConfigurationDigest')
        and _freshness(snapshot.get('observedAt'),
                       snapshot.get('inventoryExpiresAt') or snapshot.get('expiresAt')) == 'CURRENT',
        'VALIDATION_BINDING_CHANGED',
    )
    records = db.execute(
        "SELECT artifact_id,status,object_key,object_version,sha256,size_bytes "
        "FROM migration_management.workspace_artifacts WHERE workspace_id=%s",
        [row['workspace_id']],
    ).fetchall()
    by_id = {record['artifact_id']: record for record in records}
    pins = []
    for artifact in row['manifest_artifacts']:
        record = by_id.get(artifact['artifactId'], {})
        status = record.get('status', artifact['status'])
        require(status in {'COLLECTED', 'EXCLUDED_FROM_REPLAY'}, 'VALIDATION_BINDING_CHANGED')
        storage = artifact.get('storage')
        if record.get('object_key') and record.get('object_version'):
            storage = {'bucket': row['bucket_name'], 'key': record['object_key'],
                       'versionId': record['object_version'], 'sha256': record['sha256'],
                       'sizeBytes': record['size_bytes']}
        pins.append({'artifactId': artifact['artifactId'], 'kind': artifact['kind'],
                     'status': status, 'storage': storage})
    require(digest(sorted(pins, key=lambda pin: str(pin['artifactId'])))
            == context.get('workspaceArtifactDigest'), 'VALIDATION_BINDING_CHANGED')
    return {'binding': binding, 'clusterArn': cluster_arn, 'region': region,
            'workerRoleArn': role_arn, 'targetInventory': snapshot}


def run_once(session, stopped, *, target_id, cluster_arn, region, role_arn):
    with transaction('VALIDATOR_DB_SECRET_ARN') as db:
        expire_admission_jobs(db, target_id)
        job = claim(db, {'EKS': True}, target_id=target_id)
    if not job:
        return {'processed': False}
    try:
        with transaction('VALIDATOR_DB_SECRET_ARN') as db:
            plan, context, inputs = load_inputs(db, job, target_id)

            def recheck():
                require(not stopped.is_set(), 'VALIDATION_WORKER_STOPPING')
                with transaction('VALIDATOR_DB_SECRET_ARN') as lease_db:
                    require(renew(lease_db, job), 'VALIDATION_LEASE_INACTIVE')
                return load_registration(
                    db, plan, context, cluster_arn=cluster_arn, region=region, role_arn=role_arn,
                )

            results = run_eks_admission_job(
                db, job, plan, inputs, session=session, load_target_registration=recheck,
            )
            record_eks_admission_run(
                db, job, plan, inputs, results, current_binding=lambda: recheck()['binding'],
                executor_id='EXEC-' + digest(role_arn)[:32], observed_at=datetime.now(timezone.utc),
                expires_at=plan.validUntil,
            )
        return {'processed': True, 'status': 'COMPLETED'}
    except Exception as error:
        with transaction('VALIDATOR_DB_SECRET_ARN') as db:
            fail_admission_job(db, job)
        code = str(error) if isinstance(error, (CheckError, PreparationError)) else ''
        return {'processed': True, 'status': 'FAILED',
                'code': code if re.fullmatch(r'[A-Z][A-Z0-9_]{0,100}', code) else 'VALIDATION_WORKER_FAILED'}


def main():
    target_id = os.environ['MIGRATION_EKS_ADMISSION_TARGET_ID']
    cluster_arn = os.environ['MIGRATION_EKS_ADMISSION_CLUSTER_ARN']
    region = os.environ['AWS_REGION']
    role_arn = os.environ['MIGRATION_EKS_ADMISSION_ROLE_ARN']
    require('DATABASE_URL' not in os.environ and re.fullmatch(r'CLU-[a-f0-9]{32}', target_id),
            'VALIDATION_WORKER_CONFIGURATION_INVALID')
    stopped = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopped.set())
    session = boto3.Session(region_name=region)
    while not stopped.is_set():
        try:
            result = run_once(
                session, stopped, target_id=target_id, cluster_arn=cluster_arn, region=region,
                role_arn=role_arn,
            )
        except Exception:
            result = {'processed': False, 'status': 'FAILED', 'code': 'VALIDATION_WORKER_UNAVAILABLE'}
        if result.get('processed') or result.get('status') == 'FAILED':
            print(json.dumps(result), flush=True)
        stopped.wait(1 if result.get('processed') else 20)


if __name__ == '__main__':
    main()
