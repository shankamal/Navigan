"""Planning round-trip through the real Lambda and disposable PostgreSQL."""

import json
import os
import uuid
from types import SimpleNamespace

import psycopg
import pytest

from navigan.modules.migration_management.handler import lambda_handler
from test_integration import create_customer
from test_migration_service import create_body
from test_migration_planning import draft

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL"),
]


def call(method, path, body=None, version=None, key=None):
    headers = {"Content-Type": "application/json", "Idempotency-Key": key or str(uuid.uuid4())}
    if version:
        headers["If-Match"] = str(version)
    event = {
        "rawPath": "/api/v1/migrations" + path,
        "headers": headers,
        "body": json.dumps(body or {}),
        "requestContext": {
            "http": {"method": method},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": "maker",
                        "roles": ["CLOUD_ENGINEER"],
                        "customer_ids": [],
                        "platform_scope": "true",
                        "customer_create": "true",
                    }
                }
            },
        },
    }
    result = lambda_handler(event, SimpleNamespace(aws_request_id="planning-test"))
    return result["statusCode"], json.loads(result["body"])


def test_planning_persistence_audit_concurrency_and_idempotency():
    customer = create_customer()
    body = create_body()
    body.update(customerId=customer["customerId"], name="Planning " + uuid.uuid4().hex)
    status, migration = call("POST", "", body)
    assert status == 201, migration
    identifier = migration["migrationId"]
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        db.execute(
            "UPDATE migration_management.migrations SET status='ASSESSMENT_READY' WHERE migration_id=%s",
            [identifier],
        )
        db.execute(
            "INSERT INTO migration_management.migration_source_inventories("
            "migration_id,inventory_version,migration_version,schema_version,observed_at,"
            "source_kubernetes_version,inventory_digest,resource_count,resources,created_by) "
            "VALUES(%s,1,1,1,now(),'v1.35.0',%s,1,%s::jsonb,'test')",
            [identifier, "a" * 64, json.dumps(draft()["resources"])],
        )
        db.execute(
            "INSERT INTO migration_management.migration_assessments("
            "migration_id,assessment_version,migration_version,report_schema_version,source_kubernetes_version,"
            "observed_at,inventory_digest,compatibility_score,contains_blockers,inventory_summary,findings,created_by) "
            "VALUES(%s,2,1,1,'v1.35.0',now(),%s,75,true,'{}',%s::jsonb,'test')",
            [
                identifier,
                "a" * 64,
                json.dumps([{"severity": "BLOCKER", "message": "Storage mapping required"}]),
            ],
        )
    key = str(uuid.uuid4())
    update = {"version": 1, "planningDraft": draft(), "changeReason": "Plan workload migration"}
    status, saved = call("PUT", "/" + identifier, update, 1, key)
    assert status == 200, saved
    assert saved["version"] == 2
    status, replay = call("PUT", "/" + identifier, update, 1, key)
    assert status == 200 and replay == saved
    status, stale = call("PUT", "/" + identifier, update, 1)
    assert status == 409 and stale["error"]["code"] == "CONCURRENT_UPDATE"
    unchanged = {**update, "version": 2, "changeReason": "Continue to files"}
    status, repeated = call("PUT", "/" + identifier, unchanged, 2)
    assert status == 200 and repeated["version"] == saved["version"]
    status, loaded = call("GET", "/" + identifier)
    assert status == 200 and loaded["planningDraft"] == saved["planningDraft"]
    assert repeated == loaded
    assert loaded["status"] == "ASSESSMENT_READY" and loaded["executionMode"] == "ASSESSMENT_ONLY"
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM migration_management.migration_audit_log WHERE migration_id=%s AND action='MIGRATION_PLANNING_UPDATED'",
                [identifier],
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT snapshot->'planningDraft' FROM migration_management.migration_versions WHERE migration_id=%s AND version=2",
                [identifier],
            ).fetchone()[0]
            == saved["planningDraft"]
        )


def create_validator_targets(db):
    customer = create_customer(body={"cloudProviders": ["AWS"]})["customerId"]
    environment = "ENV-" + uuid.uuid4().hex
    targets = ["CLU-" + uuid.uuid4().hex for _ in range(3)]
    db.execute(
        """INSERT INTO environment_management.environments
           (environment_id,customer_id,provider_code,kubernetes_distribution,environment_name,
            environment_type,status,configuration_schema_version,created_by)
           VALUES (%s,%s,'AWS','EKS','Validator test','DEV','ACTIVE','1','test')""",
        [environment, customer],
    )
    db.execute(
        """INSERT INTO environment_management.environment_versions
           (environment_id,version,snapshot,created_by) VALUES (%s,1,%s::jsonb,'test')""",
        [environment, json.dumps({"configuration": {
            "account":{"accountId":"111111111111"},"location":{"region":"ap-south-1"},
        }})],
    )
    for target in targets:
        db.execute(
            """INSERT INTO cluster_management.clusters
               (cluster_id,customer_id,environment_id,environment_approved_version,platform,cluster_name,
                provisioning_role_arn,external_id_secret_arn,terraform_module_version,terraform_state_key,
                status,created_by,updated_by)
               VALUES (%s,%s,%s,1,'EKS',%s,'test','test','1','test','ACTIVE','test','test')""",
            [target, customer, environment, target],
        )
    return customer, environment, targets


def test_target_validator_registry_binds_each_target_and_limits_database_grants():
    from pathlib import Path

    from psycopg.rows import dict_row

    from navigan.modules.migration_management.validation_registrations import read_registration, registration_digest

    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        customer, environment, targets = create_validator_targets(db)
        for target in targets[:2]:
            db.execute(
                """INSERT INTO migration_management.target_validator_registrations
                   (target_cluster_id,customer_id,environment_id,environment_approved_version,adapter,revision,
                    executor_identity_digest,allowed_namespaces,status,approved_at,
                    readiness_expires_at,heartbeat_expires_at)
                   VALUES (%s,%s,%s,1,'EKS',1,%s,ARRAY['retailflow'],'ENABLED',
                           now()-interval '10 minutes',now()+interval '10 minutes',now()+interval '1 minute')""",
                [target, customer, environment, "a" * 64],
            )
        db.execute((Path(__file__).resolve().parents[1] / "database/bootstrap/roles.sql").read_text())

        def lookup(target, *, tenant=customer, approved_version=1):
            return read_registration(db, {
                "target_platform": "EKS", "customer_id": tenant,
                "target_configuration": {
                    "clusterId": target, "clusterName": target,
                    "environmentId": environment, "environmentApprovedVersion": approved_version,
                },
            })

        db.execute("SET LOCAL ROLE navigan_api")
        first, first_error = lookup(targets[0])
        second, second_error = lookup(targets[1])
        assert first_error is second_error is None
        assert registration_digest(first) != registration_digest(second)
        assert lookup(targets[2]) == (None, "VALIDATION_EXECUTOR_NOT_REGISTERED")
        assert lookup(targets[0], tenant="CUS-other") == (None, "VALIDATION_EXECUTOR_NOT_REGISTERED")
        assert lookup(targets[0], approved_version=2) == (None, "VALIDATION_EXECUTOR_NOT_REGISTERED")
        assert db.execute(
            """SELECT has_table_privilege('navigan_api','migration_management.target_validator_registrations','UPDATE')
                      OR has_table_privilege('navigan_validator','migration_management.target_validator_registrations','SELECT')
                      AS excessive_access"""
        ).fetchone()["excessive_access"] is False
        db.execute("RESET ROLE")
        db.execute(
            """UPDATE migration_management.target_validator_registrations
               SET heartbeat_expires_at = now()-interval '1 minute' WHERE target_cluster_id=%s""",
            [targets[1]],
        )
        assert lookup(targets[1]) == (None, "VALIDATION_EXECUTOR_EVIDENCE_STALE")
