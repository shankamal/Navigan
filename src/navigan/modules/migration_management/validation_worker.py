"""Run approved EKS admission jobs with the dedicated validator identity."""

from datetime import datetime, timezone
import json
import os
import re
import signal
import threading
import time

import boto3

from navigan.shared.database import transaction
from .discovery_coverage import _freshness
from .validation_eks_credentials import EksTokenProvider
from .validation_eks_transport import EksValidationTransport
from .validation_contracts import ValidationPlan
from .validation_core import CheckError, require
from .validation_jobs import (
    claim, expire_admission_jobs, fail_admission_job, record_eks_admission_run, renew, run_eks_admission_job,
)
from .validation_preparation import PreparationError, digest
from .validation_results import admission_evidence_record


def load_inputs(db, job, target_id):
    row = db.execute(
        """SELECT p.context, p.prepared_plan, i.task_inputs
           FROM migration_management.validation_plans p
           JOIN migration_management.validation_plan_inputs i ON i.plan_id=p.plan_id
           WHERE p.plan_id=%s AND p.target_platform='EKS' AND p.status='QUEUED'
             AND p.plan_digest=%s AND p.approved_plan_digest=p.plan_digest
             AND p.context->>'targetClusterId'=%s AND p.context->>'executorRegistrationDigest' IS NULL""",
        [job['plan_id'], job['plan_digest'], target_id],
    ).fetchone()
    return validated_inputs(row, job, target_id, registration_digest=None)


def validated_inputs(row, job, target_id, *, registration_digest):
    require(bool(row), 'VALIDATION_ADMISSION_INPUTS_UNAVAILABLE')
    plan = ValidationPlan.model_validate_json(json.dumps(row['prepared_plan']))
    binding = plan.binding
    require(plan.planId == job['plan_id'] and plan.plan_digest() == job['plan_digest']
            and binding.targetClusterId == target_id and binding.targetPlatform == 'EKS'
            and plan.executorRegistrationDigest == registration_digest,
            'VALIDATION_ADMISSION_INPUTS_CHANGED')
    return plan, row['context'], row['task_inputs']


def load_registration(db, plan, context, *, cluster_arn, region, role_arn):
    row = db.execute(
        "SELECT * FROM migration_management.validation_worker_context WHERE plan_id=%s",
        [plan.planId],
    ).fetchone()
    require(bool(row), 'VALIDATION_BINDING_CHANGED')
    records = db.execute(
        "SELECT artifact_id,status,object_key,object_version,sha256,size_bytes "
        "FROM migration_management.workspace_artifacts WHERE workspace_id=%s",
        [row['workspace_id']],
    ).fetchall()
    return verified_registration(plan, context, row, records, cluster_arn=cluster_arn,
                                 region=region, role_arn=role_arn)


def verified_registration(plan, context, row, records, *, cluster_arn, region, role_arn):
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


def prove_target_access(session, registration, *, target_id, cluster_arn, region, role_arn):
    require(
        registration['target_cluster_id'] == target_id and registration['cluster_arn'] == cluster_arn
        and registration['worker_role_arn'] == role_arn, 'VALIDATION_EKS_REGISTRATION_CHANGED',
    )
    namespaces = registration['allowed_namespaces']
    transport = EksValidationTransport(
        registered_arn=cluster_arn, region=region, namespaces=namespaces,
        token_provider=EksTokenProvider(session=session, cluster_name=cluster_arn.rsplit('/', 1)[-1],
                                        region=region, expected_role_arn=role_arn),
        client=session.client('eks', region_name=region), private_only=True,
    )
    for namespace in namespaces:
        observed = transport.request('GET', f'/api/v1/namespaces/{namespace}', body=None, query={})
        require(observed.get('kind') == 'Namespace' and observed.get('metadata', {}).get('name') == namespace
                and observed.get('status', {}).get('phase') == 'Active', 'VALIDATION_WORKER_NAMESPACE_UNAVAILABLE')


def run_registered_once(session, stopped, *, target_id, cluster_arn, region, role_arn):
    with transaction('VALIDATOR_DB_SECRET_ARN') as db:
        db.execute('SELECT migration_management.scoped_validator_fail()')
        registration = db.execute('SELECT * FROM migration_management.scoped_validator_registration()').fetchone()
    if not registration:
        return {'processed': False}

    prove_target_access(session, registration, target_id=target_id, cluster_arn=cluster_arn, region=region,
                        role_arn=role_arn)
    binding = registration['binding_digest']

    def publish_heartbeat(db):
        return db.execute('SELECT migration_management.scoped_validator_heartbeat(%s,%s) AS ready',
                          [registration['revision'], binding]).fetchone()['ready']

    with transaction('VALIDATOR_DB_SECRET_ARN') as db:
        if not publish_heartbeat(db):
            return {'processed': False}
        job = db.execute('SELECT * FROM migration_management.scoped_validator_claim()').fetchone()
    if not job:
        return {'processed': False}

    last_heartbeat = time.monotonic()

    def load_bound_inputs(*, renew_lease):
        require(not stopped.is_set(), 'VALIDATION_WORKER_STOPPING')
        with transaction('VALIDATOR_DB_SECRET_ARN') as db:
            row = db.execute('SELECT migration_management.scoped_validator_inputs(%s,%s,%s) AS inputs',
                             [job['job_id'], job['lease_token'], renew_lease]).fetchone()
        require(bool(row and row['inputs']), 'VALIDATION_LEASE_INACTIVE')
        return row['inputs']

    try:
        initial = load_bound_inputs(renew_lease=False)
        plan, context, inputs = validated_inputs(initial, job, target_id, registration_digest=binding)
        require({item['metadata']['namespace'] for item in inputs.values()} <= set(registration['allowed_namespaces']),
                'VALIDATION_EXECUTOR_NAMESPACE_SCOPE_MISMATCH')

        def recheck():
            nonlocal last_heartbeat
            require(not stopped.is_set(), 'VALIDATION_WORKER_STOPPING')
            if time.monotonic() - last_heartbeat >= 45:
                prove_target_access(session, registration, target_id=target_id, cluster_arn=cluster_arn,
                                    region=region, role_arn=role_arn)
                with transaction('VALIDATOR_DB_SECRET_ARN') as db:
                    require(publish_heartbeat(db), 'VALIDATION_WORKER_READINESS_EXPIRED')
                last_heartbeat = time.monotonic()
            row = load_bound_inputs(renew_lease=True)
            return verified_registration(plan, context, row['worker_context'], row['artifact_records'],
                                         cluster_arn=cluster_arn, region=region, role_arn=role_arn)

        def still_running():
            require(not stopped.is_set(), 'VALIDATION_WORKER_STOPPING')

        results = run_eks_admission_job(None, job, plan, inputs, session=session,
                                        load_target_registration=recheck, verify_worker_lease=still_running)
        require(recheck()['binding'] == plan.binding, 'VALIDATION_BINDING_CHANGED')
        observed_at = datetime.now(timezone.utc)
        records = []
        for task in plan.tasks:
            evidence, report = admission_evidence_record(
                plan, task, inputs[task.taskId], results[task.taskId], run_id=job['job_id'],
                executor_id='EXEC-' + digest(role_arn)[:32], observed_at=observed_at, expires_at=plan.validUntil,
            )
            records.append({'evidence': evidence.model_dump(mode='json'), 'report': report})
        with transaction('VALIDATOR_DB_SECRET_ARN') as db:
            completed = db.execute('SELECT migration_management.scoped_validator_complete(%s,%s,%s::jsonb) AS done',
                                   [job['job_id'], job['lease_token'], json.dumps(records)]).fetchone()
            require(completed['done'], 'VALIDATION_ADMISSION_COMPLETION_REJECTED')
        return {'processed': True, 'status': 'COMPLETED'}
    except Exception as error:
        with transaction('VALIDATOR_DB_SECRET_ARN') as db:
            db.execute('SELECT migration_management.scoped_validator_fail(%s,%s)',
                       [job['job_id'], job['lease_token']])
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
    poll = run_registered_once if os.environ.get('MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED') == 'true' else run_once
    if poll is run_registered_once and os.environ.get("MIGRATION_READINESS_PROBES") == "true":
        from .readiness_probe import start_probe
        start_probe(stopped, "admission", target_id, cluster_arn, region, role_arn)
    while not stopped.is_set():
        try:
            result = poll(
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
