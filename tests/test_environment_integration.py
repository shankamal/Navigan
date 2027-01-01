"""Real PostgreSQL + Lambda tests; no repository mocks or cloud provisioning."""

import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import pytest
import psycopg
from navigan.modules.environment_management.handler import lambda_handler
from test_environment import example
from test_integration import create_customer, act

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL"),
]


def call(
    method, path="", body=None, role="CLOUD_ENGINEER", actor="maker", platform=True, key=None, query=None
):
    event = {
        "rawPath": "/v1/api/v1/environments" + path,
        "headers": {"Content-Type": "application/json", "Idempotency-Key": key or str(uuid.uuid4())},
        "body": json.dumps(body or {}),
        "queryStringParameters": query,
        "requestContext": {
            "stage": "v1",
            "http": {"method": method},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": actor,
                        "roles": json.dumps([role]),
                        "customer_ids": "[]",
                        "platform_scope": str(platform).lower(),
                        "customer_create": "true",
                    }
                }
            },
        },
    }
    result = lambda_handler(event, SimpleNamespace(aws_request_id="environment-integration"))
    return result["statusCode"], json.loads(result["body"]), result["headers"]


def parent(provider):
    customer = create_customer(body={"cloudProviders": [provider]})
    for action in ["submit", "review/start", "approve", "activate"]:
        customer = act(customer, action)
    return customer


def create(provider="AWS", dist="EKS", configuration=None):
    customer = parent(provider)
    body = {
        "customerId": customer["customerId"],
        "cloudProvider": provider,
        "kubernetesDistribution": dist,
        "environmentName": "Prod-" + uuid.uuid4().hex,
        "environmentType": "PROD",
        "configuration": configuration or {},
    }
    status, row, _ = call("POST", body=body)
    assert status == 201, row
    return row, body


@pytest.mark.parametrize("provider,dist", [("AWS", "EKS"), ("AZURE", "AKS"), ("GCP", "GKE"), ("OCI", "OKE")])
def test_full_lifecycle_and_approved_version(provider, dist):
    row, _ = create(provider, dist, example(dist))
    identifier = row["environmentId"]
    for action in [
        "submit",
        "review",
        "reject",
        "resubmit",
        "review",
        "approve",
        "activate",
        "suspend",
        "reactivate",
        "deactivate",
    ]:
        role = "CLOUD_ENGINEER" if action in {"submit", "resubmit"} else "PLATFORM_ARCHITECT"
        actor = "maker" if action in {"submit", "resubmit"} else "independent-reviewer"
        status, row, _ = call(
            "POST",
            f"/{identifier}/{action}",
            {"version": row["version"], "reason": "Integration review", "comments": "Checked"},
            role=role,
            actor=actor,
        )
        assert status == 200, row
    assert row["status"] == "DEACTIVATED"
    status, approved, _ = call("GET", f"/{identifier}/versions/{row['approvedVersion']}")
    assert status == 200 and approved["status"] == "APPROVED"
    assert approved["configuration"] == example(dist)
    status, history, _ = call("GET", f"/{identifier}/status-history")
    assert status == 200 and history["pagination"]["totalElements"] == 11
    assert call("PUT", "/" + identifier, {"version": row["version"], "description": "blocked"})[0] == 409


def test_guided_environment_draft_resubmission_and_activation():
    customer = parent("AWS")["customerId"]
    connection = "CAC-" + uuid.uuid4().hex
    baseline = example("EKS")
    marker = {"creationWorkflow": "environment-v2", "creationConnectionId": connection}
    intent = {
        "customerId": customer,
        "accountId": baseline["account"]["accountId"],
        "roleArn": "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
        "region": baseline["location"]["region"],
        "connectionId": connection,
        "strategy": "EXISTING",
    }
    status, draft, _ = call("POST", body={
        "customerId": customer, "environmentName": "Environment setup", "environmentType": "TEST",
        "cloudProvider": "AWS", "kubernetesDistribution": "EKS", "configurationSchemaVersion": "1.0",
        "configuration": {"extensions": {**marker, "wizardDraft": intent, "bootstrapRequest":{
            **{k:v for k,v in intent.items() if k != "strategy"}, "requestId":"BRQ-" + uuid.uuid4().hex,
        }}},
    })
    assert status == 201 and draft["status"] == "DRAFT"
    path = "/" + draft["environmentId"]
    assert call("GET", path)[1]["configuration"]["extensions"]["wizardDraft"] == intent
    legacy = call("POST", body={
        "customerId":customer, "environmentName":"Legacy setup", "environmentType":"TEST",
        "cloudProvider":"AWS", "kubernetesDistribution":"EKS", "configurationSchemaVersion":"1.0",
        "configuration":{},
    })
    assert legacy[0] == 201
    filters = {"customerId":customer, "status":"DRAFT", "creationWorkflow":"environment-v2",
               "sort":"updatedAt,desc", "pageSize":"1"}
    listing = call("GET",query=filters)
    assert listing[0] == 200 and [v["environmentId"] for v in listing[1]["items"]] == [draft["environmentId"]]
    assert not call("GET",query={**filters,"page":"1"})[1]["items"]
    assert not call("GET",query=filters,platform=False,actor="outsider")[1]["items"]
    assert call("POST", path + "/submit", {"version": draft["version"]})[0] == 422
    complete = {**baseline, "extensions": {**baseline.get("extensions", {}), **marker}}
    status, row, _ = call("PUT", path, {"version": draft["version"], "configuration": complete})
    assert status == 200 and "wizardDraft" not in row["configuration"]["extensions"]
    for action in ("submit", "reject", "update", "resubmit", "approve", "activate"):
        author = action in {"submit", "resubmit", "update"}
        if action == "approve":
            assert call("POST", path + "/approve", {"version": row["version"]},
                        role="PLATFORM_ARCHITECT", actor="maker")[0] == 403
        if action == "update":
            status, row, _ = call("PUT", path, {"version": row["version"], "configuration": complete})
        else:
            status, row, _ = call(
                "POST", path + "/" + action, {"version": row["version"], "reason": "Reviewed baseline"},
                role="CLOUD_ENGINEER" if author else "PLATFORM_ARCHITECT",
                actor="maker" if author else "reviewer",
            )
        assert status == 200, row
    assert row["status"] == row["approvedStatus"] == "ACTIVE"
    assert row["approvedVersion"] and row["configuration"] == complete


def test_draft_rejection_scope_idempotency_and_conflict():
    row, body = create()
    identifier = row["environmentId"]
    assert call("POST", f"/{identifier}/submit", {"version": 1})[0] == 422
    assert call("GET", "/" + identifier, platform=False, actor="outsider")[0] == 404
    assert call("GET", f"/{identifier}/versions", platform=False, actor="outsider")[0] == 404
    assert call("GET", f"/{identifier}/audit-log")[0] == 403
    key = str(uuid.uuid4())
    body["environmentName"] = "Unique-" + key
    first = call("POST", body=body, key=key)
    retry = call("POST", body=body, key=key)
    assert first[0] == retry[0] == 201 and first[1] == retry[1]
    assert retry[2]["Idempotency-Replayed"] == "true"
    assert call("POST", body={**body, "description": "different"}, key=key)[0] == 409
    assert call("POST", body={**body, "environmentName": body["environmentName"].upper()})[0] == 409
    assert call("PUT", "/" + identifier, {"version": 99, "description": "stale"})[0] == 409


def test_concurrent_update_single_winner():
    row, _ = create()
    identifier = row["environmentId"]

    def update(i):
        return call("PUT", "/" + identifier, {"version": 1, "description": str(i)})[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, [1, 2]))
    assert sorted(results) == [200, 409]


def test_history_immutability_restricted_role_and_provider_dependency():
    row, _ = create()
    identifier = row["environmentId"]
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as db:
        db.execute(Path("database/bootstrap/roles.sql").read_text())
        with pytest.raises(psycopg.Error):
            db.execute(
                "DELETE FROM environment_management.environment_versions WHERE environment_id=%s",
                [identifier],
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            db.execute(
                "DELETE FROM customer_management.customer_cloud_providers WHERE customer_id=%s",
                [row["customerId"]],
            )
        db.execute("SET ROLE navigan_api")
        assert db.execute(
            "SELECT environment_id FROM environment_management.environments WHERE environment_id=%s",
            [identifier],
        ).fetchone()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(
                "DELETE FROM environment_management.environments WHERE environment_id=%s", [identifier]
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("UPDATE environment_management.environment_audit_log SET action=action")


def test_filters_versions_and_patch():
    row, _ = create("GCP", "GKE", example("GKE"))
    identifier = row["environmentId"]
    status, rows, _ = call(
        "GET", query={"customerId": row["customerId"], "cloudProvider": "GCP", "page": "0", "pageSize": "1"}
    )
    assert status == 200 and rows["items"][0]["environmentId"] == identifier
    assert (
        call("GET", query={"customerId": row["customerId"]}, platform=False, actor="outsider")[1]["items"]
        == []
    )
    assert call("GET", f"/{identifier}/versions/1")[1]["customerName"]
    assert (
        call("PATCH", f"/{identifier}/status", {"status": "ACTIVE", "version": 1}, role="PLATFORM_ARCHITECT")[
            0
        ]
        == 409
    )


def test_customer_cloud_connection_real_database_scoping_and_reuse(monkeypatch):
    import boto3
    from unittest.mock import MagicMock
    from botocore.exceptions import ClientError
    from navigan.modules.environment_management import handler

    customer = parent("AWS")["customerId"]
    other = parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    role = f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"
    aws = MagicMock()
    stored = {}
    client = aws.client.return_value

    def create_secret(**kwargs):
        arn = f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:{kwargs['Name']}-Abc123"
        stored[arn] = kwargs["SecretString"]
        return {"ARN": arn}

    client.create_secret.side_effect = create_secret
    client.get_secret_value.side_effect = lambda SecretId: {"SecretString": stored[SecretId]}
    def assume(**kwargs):
        if kwargs.get("ExternalId") not in stored.values():
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    client.assume_role.side_effect = assume
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": account, "Arn": f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{customer}"
    }
    monkeypatch.setattr(boto3, "client", aws.client)
    monkeypatch.setattr(boto3, "Session", aws.Session)
    monkeypatch.setenv("NAVIGAN_DISCOVERY_PRINCIPAL_ARN", "arn:aws:iam::111111111111:role/discovery")
    body = {"customerId": customer, "accountId": account, "mode": "GUIDED", "region": "ap-south-1"}
    status, pending, _ = call("POST", "/cloud-connections", body)
    assert status == 200, pending
    assert pending["status"] == "PENDING"
    reference = pending["connectionId"]
    external = pending["setup"]["discoveryExternalId"]
    assert call("POST", "/cloud-connections", body)[1] == pending
    assert len(stored) == 1
    status, listed, _ = call("GET", "/cloud-connections", query={"customerId": customer})
    assert status == 200 and listed["items"][0]["status"] == "PENDING"
    assert external not in json.dumps(listed)
    assert call("GET", "/cloud-connections", query={"customerId": customer}, platform=False, actor="outsider")[0] == 404
    assert call("GET", "/cloud-connections", query={"customerId": customer}, role="PLATFORM_ARCHITECT")[0] == 200
    discover = {"customerId": customer, "connectionId": reference, "regions": ["eu-west-1"]}
    assert call("POST", "/discover/aws", discover)[0] == 409
    assert call("POST", "/discover/aws", {**discover, "customerId": other})[0] == 404
    status, verified, _ = call("POST", f"/cloud-connections/{reference}/verify", {"customerId": customer})
    assert status == 200 and verified["status"] == "VERIFIED"
    assert external not in json.dumps(verified)
    captured = []
    monkeypatch.setattr(handler, "discover_aws", lambda request: captured.append(request) or {"account": {"accountId": account}})
    assert call("POST", "/discover/aws", discover)[0] == 200
    assert call("POST", "/discover/aws", {**discover, "regions": ["ap-south-1"]})[0] == 200
    assert captured[0]["externalId"] == external and captured[0]["roleArn"] == role
    assert captured[1]["regions"] == ["ap-south-1"]

    # The same verified binding is mandatory in the inventory-only flow.
    readonly = {**discover, "inventoryOnly": True}
    assert call("POST", "/discover/aws", readonly, role="PLATFORM_ARCHITECT")[0] == 403
    assert call("POST", "/discover/aws", {**readonly, "customerId": other})[0] == 404
    assert call("POST", "/discover/aws", {**readonly, "inventoryOnly": "false"})[0] == 400
    calls = []

    def inventory(request, *, register_external_id):
        calls.append((request == captured[0], register_external_id))
        return {"account": {"accountId": account}}

    monkeypatch.setattr(handler, "discover_aws", inventory)
    assert call("POST", "/discover/aws", readonly)[0] == 200
    assert calls == [(True, False)]


def test_existing_account_adoption_requires_authorization_and_prevents_duplicate_claim(monkeypatch):
    import boto3
    from unittest.mock import MagicMock
    from botocore.exceptions import ClientError

    customer = parent("AWS")["customerId"]
    other = parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    configuration = json.loads(json.dumps(example("EKS")).replace("123456789012", account))
    status, env, _ = call("POST", body={
        "customerId": customer, "cloudProvider": "AWS", "kubernetesDistribution": "EKS",
        "environmentName": "Existing account fixture", "environmentType": "DEV", "configuration": configuration,
    })
    assert status == 201, env
    query = {"customerId": customer}
    assert call("GET", "/cloud-connections", query=query)[1]["legacyCandidates"] == []
    for action in ("submit", "approve", "activate"):
        status, env, _ = call("POST", f"/{env['environmentId']}/{action}", {"version": env["version"]},
                              role="CLOUD_ENGINEER" if action == "submit" else "PLATFORM_ARCHITECT",
                              actor="maker" if action == "submit" else "architect")
        assert status == 200, env
    status, inventory, _ = call("GET", "/cloud-connections", query=query)
    assert status == 200 and inventory["items"] == [], inventory
    assert len(inventory["legacyCandidates"]) == 1
    candidate = inventory["legacyCandidates"][0]
    assert candidate["accountId"] == account and candidate["environmentCount"] == 1
    assert candidate["regions"] == [configuration["location"]["region"]]
    assert call("GET", "/cloud-connections", query={"customerId": other})[1]["legacyCandidates"] == []
    aws = MagicMock()
    client = aws.client.return_value
    monkeypatch.setattr(boto3, "client", aws.client)
    monkeypatch.setattr(boto3, "Session", aws.Session)
    body = {"customerId": customer, "accountId": account, "mode": "ADOPT",
            "region": "ap-south-1", "externalId": "existing-authorized-discovery-id"}
    client.assume_role.side_effect = RuntimeError("fixture trust denied")
    assert call("POST", "/cloud-connections", body)[0] == 422
    client.create_secret.assert_not_called()
    def assume(**kwargs):
        if kwargs.get("ExternalId") != body["externalId"]:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    client.assume_role.side_effect = assume
    identity = aws.Session.return_value.client.return_value.get_caller_identity
    identity.return_value = {
        "Account": account, "Arn": f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{customer}"
    }
    client.create_secret.side_effect = lambda **kwargs: {
        "ARN": f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:{kwargs['Name']}-Abc123"
    }
    status, value, _ = call("POST", "/cloud-connections", body)
    assert status == 200 and value["status"] == "VERIFIED"
    assert "setup" not in value and body["externalId"] not in json.dumps(value)
    assert client.create_secret.call_args.kwargs["SecretString"] == body["externalId"]
    status, inventory, _ = call("GET", "/cloud-connections", query=query)
    assert status == 200 and inventory["legacyCandidates"] == []
    assert len(inventory["items"]) == 1 and inventory["items"][0]["status"] == "VERIFIED"
    identity.return_value["Arn"] = f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{other}"
    assert call("POST", "/cloud-connections", {**body, "customerId": other})[0] == 409
    client.create_secret.assert_called_once()



def test_pending_adoption_preserves_registration_and_reuses_authorized_discovery(monkeypatch):
    import boto3
    from unittest.mock import MagicMock
    from botocore.exceptions import ClientError
    from navigan.shared.database import transaction
    from navigan.modules.environment_management import handler

    customer = parent("AWS")["customerId"]
    other = parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    original = "original-authorized-discovery-fixture"
    role = f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"
    aws = MagicMock()
    client = aws.client.return_value
    stored = {}

    def create_secret(**kwargs):
        arn = f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:{kwargs['Name']}-Abc123"
        stored[arn] = kwargs["SecretString"]
        return {"ARN": arn}

    def assume(**kwargs):
        if kwargs.get("ExternalId") != original:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}

    client.create_secret.side_effect = create_secret
    client.get_secret_value.side_effect = lambda SecretId: {"SecretString": stored[SecretId]}
    client.assume_role.side_effect = assume
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": account, "Arn": f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{customer}"
    }
    aws.Session.return_value.client.return_value.get_account_plan_state.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied"}}, "GetAccountPlanState"
    )
    monkeypatch.setattr(boto3, "client", aws.client)
    monkeypatch.setattr(boto3, "Session", aws.Session)
    monkeypatch.setenv("NAVIGAN_DISCOVERY_PRINCIPAL_ARN", "arn:aws:iam::111111111111:role/discovery")
    body = {"customerId": customer, "accountId": account, "mode": "GUIDED", "region": "ap-south-1"}
    status, pending, _ = call("POST", "/cloud-connections", body)
    assert status == 200 and pending["status"] == "PENDING", pending
    reference = pending["connectionId"]
    first_arn, generated = next(iter(stored.items()))
    assert generated != original
    assert call("POST", f"/cloud-connections/{reference}/verify", {"customerId": customer})[0] == 422
    adopt = {**body, "mode": "ADOPT", "externalId": original}
    assert call("POST", "/cloud-connections", {**adopt, "externalId": "wrong-id"})[0] == 422
    assert call("POST", "/cloud-connections", adopt, role="PLATFORM_ARCHITECT")[0] == 403
    assert len(stored) == 1
    with transaction() as db:
        before = db.execute("SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s", [reference]).fetchone()
        assert before["status"] == "PENDING" and before["external_id_secret_arn"] == first_arn

    # A failing history write must roll the reference/status change back.
    from navigan.modules.environment_management import cloud_connections
    with monkeypatch.context() as patch:
        def fail_audit(*args, **kwargs):
            raise RuntimeError("fixture audit failure")
        patch.setattr(cloud_connections, "audit", fail_audit)
        assert call("POST", "/cloud-connections", adopt)[0] == 500
    with transaction() as db:
        interim = db.execute("SELECT status,external_id_secret_arn FROM environment_management.cloud_connections WHERE connection_id=%s", [reference]).fetchone()
        assert interim == {"status": "PENDING", "external_id_secret_arn": first_arn}
        assert db.execute("SELECT count(*) AS n FROM environment_management.cloud_connection_history WHERE connection_id=%s", [reference]).fetchone()["n"] == 1
    # The failed transaction may retain an unreferenced secret, but not a
    # verified connection or new reference. A retry creates a distinct secret.
    assert len(stored) == 2 and stored[first_arn] == generated

    status, verified, _ = call("POST", "/cloud-connections", adopt)
    assert status == 200 and verified["status"] == "VERIFIED", verified
    assert verified["connectionId"] == reference and verified["roleArn"] == role
    assert "setup" not in verified and original not in json.dumps(verified)
    assert len(stored) == 3 and stored[first_arn] == generated
    with transaction() as db:
        after = db.execute("SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s", [reference]).fetchone()
        history = db.execute("SELECT action,evidence FROM environment_management.cloud_connection_history WHERE connection_id=%s ORDER BY occurred_at", [reference]).fetchall()
        for key in ("customer_id", "account_id", "created_at", "created_by", "default_region", "discovery_role_arn"):
            assert after[key] == before[key]
        assert after["status"] == "VERIFIED" and after["verified_at"] is not None
        assert after["external_id_secret_arn"] != first_arn
        assert stored[after["external_id_secret_arn"]] == original
        assert [entry["action"] for entry in history] == ["REGISTER", "ADOPT_PENDING"]
        plan = verified["accountPlan"]
        assert plan["type"] == "UNVERIFIED" and plan["status"] == "UNVERIFIED"
        assert set(plan) == {"type", "status", "observedAt"}
        from datetime import datetime
        assert datetime.fromisoformat(plan["observedAt"]).tzinfo is not None
        assert history[-1]["evidence"] == {
            "status": "VERIFIED", "previousStatus": "PENDING", "accountPlan": plan,
        }
    assert call("POST", "/cloud-connections", adopt)[1] == verified
    assert len(stored) == 3
    captured = []
    monkeypatch.setattr(handler, "discover_aws", lambda request: captured.append(request) or {"account": {"accountId": account}})
    discover = {"customerId": customer, "connectionId": reference, "regions": ["eu-west-1"]}
    assert call("POST", "/discover/aws", discover)[0] == 200
    assert captured[0]["externalId"] == original and captured[0]["roleArn"] == role
    assert call("POST", "/discover/aws", {**discover, "customerId": other})[0] == 404
    aws.Session.return_value.client.return_value.get_caller_identity.return_value["Arn"] = (
        f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{other}"
    )
    assert call("POST", "/cloud-connections", {**adopt, "customerId": other})[0] == 409
    assert len(stored) == 3
    client.put_secret_value.assert_not_called()
    client.delete_secret.assert_not_called()
    assert all(entry.args[0] in {"sts", "secretsmanager"} for entry in aws.client.call_args_list)


@pytest.mark.parametrize("same_customer", [True, False])
def test_offboard_preserves_cluster_and_workers_and_blocks_legacy_access(monkeypatch, same_customer):
    import boto3
    from unittest.mock import MagicMock
    from botocore.exceptions import ClientError
    from navigan.shared.database import transaction
    from navigan.modules.environment_management import handler

    customer = parent("AWS")["customerId"]
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    external = "fixture-private-id"
    aws = MagicMock()
    client = aws.client.return_value
    def assume(**kwargs):
        if kwargs.get("ExternalId") != external:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    client.assume_role.side_effect = assume
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": account, "Arn": f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{customer}"
    }
    client.create_secret.side_effect = lambda **kw: {"ARN": f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:{kw['Name']}-Abc123"}
    client.get_secret_value.return_value = {"SecretString": external}
    monkeypatch.setattr(boto3, "client", aws.client)
    monkeypatch.setattr(boto3, "Session", aws.Session)
    status, connected, _ = call("POST", "/cloud-connections", {
        "customerId": customer, "accountId": account, "mode": "ADOPT",
        "region": "ap-south-1", "externalId": external,
    })
    assert status == 200, connected
    reference = connected["connectionId"]
    target = customer if same_customer else parent("AWS")["customerId"]
    guided = {"customerId": target, "accountId": account, "mode": "GUIDED", "region": "ap-south-1"}
    monkeypatch.setenv("NAVIGAN_DISCOVERY_PRINCIPAL_ARN", "arn:aws:iam::111111111111:role/discovery")
    stale = None
    if not same_customer:
        status, stale, _ = call("POST", "/cloud-connections", guided)
        assert status == 200 and stale["status"] == "PENDING", stale
    route = f"/cloud-connections/{reference}/offboard"
    configuration = json.loads(json.dumps(example("EKS")).replace("123456789012", account))
    env_body = {"customerId": customer, "cloudProvider": "AWS", "kubernetesDistribution": "EKS",
                "environmentName": "Offboarding fixture", "environmentType": "DEV", "configuration": configuration}
    status, env, _ = call("POST", body=env_body)
    assert status == 201, env
    env_id = env["environmentId"]
    for action in ("submit", "approve", "activate"):
        status, env, _ = call("POST", f"/{env_id}/{action}", {"version": env["version"]},
                              role="CLOUD_ENGINEER" if action == "submit" else "PLATFORM_ARCHITECT",
                              actor="maker" if action == "submit" else "architect")
        assert status == 200, env
    cluster_id = "CLU-" + uuid.uuid4().hex
    connector_id = "KCC-" + uuid.uuid4().hex
    with transaction() as db:
        db.execute("""INSERT INTO cluster_management.clusters
          (cluster_id,customer_id,environment_id,environment_approved_version,platform,cluster_name,
           configuration,outputs,provisioning_role_arn,external_id_secret_arn,terraform_module_version,
           terraform_state_key,status,created_by,updated_by)
          VALUES (%s,%s,%s,%s,'EKS','preserve-me','{"nodeGroups":[{"name":"system","desiredSize":2}]}',
          '{"clusterName":"preserve-me"}',%s,'fixture','1.0.0','keep/terraform.tfstate','ACTIVE','maker','maker')""",
          [cluster_id, customer, env_id, env["approvedVersion"], f"arn:aws:iam::{account}:role/NaviganProvisioningRole"])
        db.execute("""INSERT INTO cluster_management.cluster_connectors
           (connector_id,cluster_id,token_sha256,status,created_by,installation_status) VALUES (%s,%s,%s,'ACTIVE','maker','SUCCEEDED')""",
           [connector_id, cluster_id, "a"*64])
        before = db.execute("SELECT * FROM cluster_management.clusters WHERE cluster_id=%s", [cluster_id]).fetchone()
    body = {"customerId": customer}
    def action(name, *, pa=False, actor=None, **kw):
        return call("POST", route, {**body, "action": name, **kw},
                    role="PLATFORM_ARCHITECT" if pa else "CLOUD_ENGINEER", actor=actor or ("architect" if pa else "maker"))
    # Busy cluster blocks the entire account without mutating a relationship.
    with transaction() as db:
        db.execute("UPDATE cluster_management.clusters SET status='APPLYING' WHERE cluster_id=%s", [cluster_id])
    status, blocked, _ = action("PREVIEW")
    assert status == 200 and blocked["plan"]["blockers"], blocked
    assert action("REQUEST", planDigest=blocked["plan"]["digest"], reason="Handover")[0] == 409
    with transaction() as db:
        db.execute("UPDATE cluster_management.clusters SET status='ACTIVE' WHERE cluster_id=%s", [cluster_id])
    status, preview, _ = action("PREVIEW")
    assert status == 200 and not preview["plan"]["blockers"], preview
    plan = preview["plan"]
    assert [k["id"] for k in plan["clusters"]] == [cluster_id]
    assert [e["id"] for e in plan["environments"]] == [env_id]
    assert action("REQUEST", planDigest="0"*64, reason="Handover")[0] == 409
    assert action("REQUEST", planDigest=plan["digest"], reason="Customer handover")[0] == 200
    assert call("POST", "/cloud-connections", guided)[0] == 409
    assert action("APPROVE", planDigest=plan["digest"])[0] == 403
    assert action("APPROVE", pa=True, actor="maker", planDigest=plan["digest"])[0] == 403
    assert call("POST", "/discover/aws", {"customerId": customer, "accountId": account,
        "roleArn": connected["roleArn"], "externalId": external, "regions": ["ap-south-1"]})[0] == 409
    assert call("POST", body={**env_body, "environmentName": "Blocked draft"})[0] == 409
    assert call("POST", f"/cloud-connections/{reference}/verify", body)[0] == 409
    status, approved, _ = action("APPROVE", pa=True, planDigest=plan["digest"])
    assert status == 200 and approved["connection"]["status"] == "OFFBOARDING", approved
    with transaction() as db:
        after = db.execute("SELECT * FROM cluster_management.clusters WHERE cluster_id=%s", [cluster_id]).fetchone()
        assert after["workflow"]["ownershipStatus"] == "ARCHIVED"
        for key in ("status", "configuration", "outputs", "terraform_state_key", "environment_id", "provisioning_role_arn"):
            assert after[key] == before[key]
        assert db.execute("SELECT status FROM cluster_management.cluster_connectors WHERE connector_id=%s", [connector_id]).fetchone()["status"] == "REVOKED"
        assert db.execute("SELECT status FROM environment_management.environments WHERE environment_id=%s", [env_id]).fetchone()["status"] == "DEACTIVATED"
    # Still trusted / timeout are not revocation proof.
    assert action("COMPLETE", pa=True, reason="Customer handover ticket", revocationConfirmed=True)[0] == 409
    client.assume_role.side_effect = RuntimeError("unreachable")
    assert action("COMPLETE", pa=True, reason="Customer handover ticket", revocationConfirmed=True)[0] == 503
    client.assume_role.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
    status, done, _ = action("COMPLETE", pa=True, reason="Customer handover ticket", revocationConfirmed=True)
    assert status == 200 and done["connection"]["status"] == "OFFBOARDED", done
    assert external not in json.dumps(done)
    assert call("POST", "/discover/aws", {"customerId": customer, "connectionId": reference, "regions": ["ap-south-1"]})[0] == 409
    # A completed account can only reconnect via fresh guided setup.
    if stale:
        assert call("POST", f"/cloud-connections/{stale['connectionId']}/verify", {"customerId": target})[0] == 409
    assert call("POST", "/cloud-connections", {**guided, "mode": "ADOPT", "externalId": external})[0] == 409
    with transaction() as db:
        old = db.execute("SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s", [reference]).fetchone()
    secrets_by_arn = {old["external_id_secret_arn"]: external}
    def store_secret(**kw):
        arn = f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:{kw['Name']}-Abc123"
        secrets_by_arn[arn] = kw["SecretString"]
        return {"ARN": arn}
    client.create_secret.side_effect = store_secret
    client.get_secret_value.side_effect = lambda **kw: {"SecretString": secrets_by_arn[kw["SecretId"]]}
    status, new, _ = call("POST", "/cloud-connections", guided)
    assert status == 200 and new["status"] == "PENDING" and new["reonboarding"], new
    new_id = new["connectionId"]
    assert new_id != reference
    fresh = new["setup"]["discoveryExternalId"]
    assert fresh != external
    if stale:
        assert new_id == stale["connectionId"] and fresh != stale["setup"]["discoveryExternalId"]
    status, resumed, _ = call("POST", "/cloud-connections", guided)
    assert status == 200 and resumed["connectionId"] == new_id
    assert resumed["setup"]["discoveryExternalId"] == fresh
    verify_route = f"/cloud-connections/{new_id}/verify"
    assert call("POST", verify_route, {"customerId": target})[0] == 422
    assert call("POST", body={**env_body, "customerId": target, "environmentName": "Blocked before reauthorization"})[0] == 409
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": account, "Arn": f"arn:aws:sts::{account}:assumed-role/NaviganDiscoveryRole/navigan-{target}"
    }
    def assume_new(**kwargs):
        if kwargs.get("ExternalId") not in allowed:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    allowed = {fresh, external}
    client.assume_role.side_effect = assume_new
    status, failed, _ = call("POST", verify_route, {"customerId": target})
    assert status == 409, failed
    assert failed["error"]["code"] == "REONBOARDING_PREVIOUS_ACCESS_ACTIVE"
    allowed = {fresh}
    status, verified, _ = call("POST", verify_route, {"customerId": target})
    assert status == 200 and verified["status"] == "VERIFIED", verified
    assert fresh not in json.dumps(verified) and external not in json.dumps(verified)
    # A second customer's registration cannot take over the current verified claim.
    rival = parent("AWS")["customerId"] if same_customer else customer
    assert call("POST", "/cloud-connections", {**guided, "customerId": rival})[0] == 409
    assert call("POST", body={**env_body, "customerId": rival, "environmentName": "Wrong tenant"})[0] == 409
    assert call("POST", "/discover/aws", {"customerId": target, "accountId": account,
        "roleArn": connected["roleArn"], "externalId": fresh, "regions": ["ap-south-1"]})[0] == 409
    assert call("POST", f"/cloud-connections/{reference}/verify", body)[0] == 409
    assert call("POST", body={**env_body, "customerId": target, "environmentName": "Fresh environment"})[0] == 201
    with transaction() as db:
        assert db.execute("SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s", [reference]).fetchone() == old
        current = db.execute("SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s", [new_id]).fetchone()
        assert current["reconnect_after"] == reference and current["external_id_secret_arn"] != old["external_id_secret_arn"]
        assert db.execute("SELECT status FROM environment_management.environments WHERE environment_id=%s", [env_id]).fetchone()["status"] == "DEACTIVATED"
        assert db.execute("SELECT workflow->>'ownershipStatus' AS ownership FROM cluster_management.clusters WHERE cluster_id=%s", [cluster_id]).fetchone()["ownership"] == "ARCHIVED"
        history = db.execute("SELECT action FROM environment_management.cloud_connection_history WHERE connection_id=%s ORDER BY occurred_at", [reference]).fetchall()
        assert [e["action"] for e in history] == ["REGISTER", "REQUEST", "APPROVE", "COMPLETE"]
    # Only STS/secret clients were used; no AWS infrastructure actions.
    assert all(call.args[0] in {"sts", "secretsmanager"} for call in aws.client.call_args_list)
