import json
from contextlib import nullcontext
from unittest.mock import MagicMock
from pathlib import Path

import pytest

from navigan.shared.access import EffectiveAccess, Scope
from navigan.shared.auth import Principal
from navigan.shared.errors import ApiError
from navigan.modules.cluster_management import handler as cluster_handler
from navigan.modules.cluster_management.service import Service
from navigan.modules.cluster_management.repository import Repository, serialize
from navigan.modules.cluster_management.handler import identity_subjects
from navigan.modules.environment_management.provisioning_options import provisioning_options


LOCAL_FUNCTION = "arn:aws:lambda:ap-south-1:123456789012:function:cluster"
PLATFORM_FUNCTION = "arn:aws:lambda:ap-south-1:905000000001:function:cluster:live"


def request():
    return {
        "environmentId": "ENV-test",
        "environmentApprovedVersion": 7,
        "blueprintName": "default",
        "clusterName": "navigan-dev-01",
        "kubernetesVersion": "1.33",
        "endpointAccess": "PRIVATE",
        "nodeGroups": blueprint_configuration()["nodeGroups"],
        "tags": {"CostCenter": "CC-100"},
        "provisioningRoleArn": provisioning_configuration()["roleArn"],
        "externalIdSecretArn": provisioning_configuration()["externalIdSecretArn"],
        "githubOrganization": "customer-platform",
    }


def provisioning_configuration():
    return {
        "roleArn": "arn:aws:iam::123456789012:role/NaviganProvisioningRole",
        "externalIdSecretArn": (
            "arn:aws:secretsmanager:ap-south-1:123456789012:secret:"
            "navigan/provisioning/customer-abc"
        ),
    }


def blueprint_configuration(name="default"):
    return {
        "name": name,
        "kubernetesVersion": "1.33",
        "endpointAccess": "PRIVATE",
        "nodeGroups": [{
            "name": "general", "instanceTypes": ["m6i.large", "m6a.large"],
            "capacityType": "ON_DEMAND", "desiredSize": 2,
            "minSize": 2, "maxSize": 4, "diskSizeGiB": 50,
        }],
        "tags": {"CostCenter": "CC-100"},
        "provisioning": provisioning_configuration(),
    }


def environment_snapshot(missing_cluster=False):
    configuration = {
        "account": {"accountId": "123456789012"},
        "location": {"region": "ap-south-1"},
        "extensions": {
            "provisioningContract": {
                "kubernetesVersions": [
                    {
                        "version": "1.33",
                        "support": "STANDARD_SUPPORT",
                        "default": True,
                    },
                    {
                        "version": "1.34",
                        "support": "EXTENDED_SUPPORT",
                        "default": False,
                    },
                    {
                        "version": "1.35",
                        "support": "UNSUPPORTED",
                        "default": False,
                    },
                ],
                "instanceTypes": [
                    {"instanceType": "m6i.large"},
                    {"instanceType": "m6a.large"},
                ],
            }
        },
    }
    if not missing_cluster:
        configuration["clusters"] = [blueprint_configuration()]
    return {"configuration": configuration}


def row(status="DRAFT", user="engineer"):
    value = {
        "cluster_id": "CLU-test", "customer_id": "CUS-test",
        "environment_id": "ENV-test", "environment_approved_version": 7,
        "platform": "EKS", "cluster_name": "navigan-dev-01",
        "description": "Blue-green migration cluster for checkout service.",
        "configuration": {
            "blueprintName": "default",
            "kubernetesVersion": "1.33",
            "endpointAccess": "PRIVATE",
            "nodeGroups": blueprint_configuration()["nodeGroups"],
            "tags": {"CostCenter": "CC-100"},
        },
        "provisioning_role_arn": provisioning_configuration()["roleArn"],
        "external_id_secret_arn": provisioning_configuration()["externalIdSecretArn"],
        "terraform_module_version": "1.0.0", "terraform_state_key": "state/key",
        "status": status, "version": 1, "workflow": {}, "outputs": {},
        "plan_artifact_key": None, "plan_sha256": None,
        "provider_execution_id": None, "execution_artifact_prefix": None,
        "created_by": user, "created_at": "now", "updated_by": user, "updated_at": "now",
    }
    return value


def repository(role, value=None, user="engineer", missing_cluster=False):
    repo = MagicMock()
    repo.principal = Principal(user, frozenset({role}), frozenset(), True)
    repo.get.return_value = value or row()
    repo.active_environment_snapshot.return_value = (
        {
            "environment_id": "ENV-test",
            "customer_id": "CUS-test",
            "customer_name": "Customer Platform",
            "approved_version": 7,
        },
        environment_snapshot(missing_cluster),
    )
    repo.pinned_environment_snapshot.return_value = (
        {"environment_id": "ENV-test", "customer_id": "CUS-test", "approved_version": 9},
        environment_snapshot(missing_cluster),
    )
    repo.active_application_node_groups.return_value = []
    repo.active_github_connection.return_value = {
        "connection_id": "GHC-test",
        "installation_id": 123,
    }
    return repo


def platform_request(repo, platform="905000000001"):
    environment, snapshot = repo.active_environment_snapshot.return_value
    baseline = snapshot["configuration"]
    account = baseline["account"]["accountId"]
    name = f"navigan/provisioning/{environment['customer_id']}/{account}/external-id"
    arn = f"arn:aws:secretsmanager:ap-south-1:{platform}:secret:{name}-Ab12Cd"
    contract = baseline["extensions"]["provisioningContract"]
    contract["provisioningSecrets"] = [{"name": name, "arn": arn}]
    return {**request(), "blueprintName": "environment-default", "externalIdSecretArn": arn}


@pytest.fixture
def cluster_draft_api(monkeypatch):
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    body = platform_request(repo)
    environment, snapshot = repo.active_environment_snapshot.return_value
    baseline = snapshot["configuration"]
    contract = baseline["extensions"]["provisioningContract"]
    secret = contract.pop("provisioningSecrets")[0]
    aws = MagicMock()
    paginator = aws.client.return_value.get_paginator.return_value
    paginator.paginate.return_value = [{"SecretList": [{"Name": secret["name"], "ARN": secret["arn"]}]}]
    contract.update(provisioning_options(environment["customer_id"], baseline["account"]["accountId"], aws))
    aws.client.return_value.get_secret_value.assert_not_called()
    customer_repo = MagicMock()
    customer_repo.idempotency_get.return_value = None
    monkeypatch.setattr(cluster_handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(cluster_handler, "Repository", lambda *_: repo)
    monkeypatch.setattr(cluster_handler, "CustomerRepository", lambda *_: customer_repo)
    monkeypatch.setattr(cluster_handler, "AccessEvaluator", lambda _: MagicMock())
    event = {
        "rawPath": "/api/v1/clusters",
        "headers": {"Content-Type": "application/json", "Idempotency-Key": "platform-secret-test"},
        "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": {
            "sub": "engineer", "roles": ["CLOUD_ENGINEER"], "customer_ids": ["CUS-test"],
        }}}},
        "body": json.dumps(body),
    }
    return repo, customer_repo, event, body


def test_cluster_api_accepts_registered_platform_secret_and_replays_only_once(cluster_draft_api):
    repo, customer_repo, event, body = cluster_draft_api
    context = MagicMock(invoked_function_arn=PLATFORM_FUNCTION)
    result = cluster_handler.lambda_handler(event, context)
    assert result["statusCode"] == 201, result
    saved = repo.save.call_args.args[0]
    assert saved["status"] == "DRAFT"
    assert saved["external_id_secret_arn"] == body["externalIdSecretArn"]
    assert saved["provisioning_role_arn"] == body["provisioningRoleArn"]
    assert saved["environment_approved_version"] == 7
    customer_repo.idempotency_get.return_value = customer_repo.idempotency_put.call_args.args[3]
    replay = cluster_handler.lambda_handler(event, context)
    assert replay["headers"]["Idempotency-Replayed"] == "true"
    repo.save.assert_called_once()
    customer_repo.idempotency_put.assert_called_once()


@pytest.mark.parametrize("case, status, code", [
    ("spoofed-header", 503, "PROVISIONING_CONTEXT_UNAVAILABLE"),
    ("target-owner", 422, "PROVISIONING_SECRET_ACCOUNT_MISMATCH"),
    ("wrong-tenant", 422, "PROVISIONING_SECRET_NOT_APPROVED"),
    ("malformed", 400, "VALIDATION_ERROR"),
])
def test_cluster_api_does_not_persist_invalid_reference(cluster_draft_api, case, status, code):
    repo, customer_repo, event, body = cluster_draft_api
    context = MagicMock(invoked_function_arn=PLATFORM_FUNCTION)
    if case == "spoofed-header":
        event["headers"]["X-Function-Arn"] = PLATFORM_FUNCTION
        event["requestContext"]["accountId"] = "905000000001"
        context = None
    elif case == "target-owner":
        body["externalIdSecretArn"] = body["externalIdSecretArn"].replace("905000000001", "123456789012")
    elif case == "wrong-tenant":
        body["externalIdSecretArn"] = body["externalIdSecretArn"].replace("CUS-test", "CUS-other")
    else:
        body["externalIdSecretArn"] = "invalid-reference"
    event["body"] = json.dumps(body)
    result = cluster_handler.lambda_handler(event, context)
    assert result["statusCode"] == status
    assert json.loads(result["body"])["error"]["code"] == code
    assert body["externalIdSecretArn"] not in result["body"]
    repo.save.assert_not_called()
    repo.record.assert_not_called()
    repo.create_system_repository.assert_not_called()
    customer_repo.idempotency_put.assert_not_called()


@pytest.mark.parametrize("source", ["arn", "ARN", "secretArn", "string"])
def test_uses_platform_region_even_when_customer_region_differs(source):
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    body = platform_request(repo)
    baseline = repo.active_environment_snapshot.return_value[1]["configuration"]
    baseline["location"]["region"] = "eu-west-1"
    arn = body["externalIdSecretArn"]
    contract = baseline["extensions"]["provisioningContract"]
    contract["provisioningSecrets"] = [arn if source == "string" else {source: arn}]
    Service(repo, "correlation").create(body, function_arn=PLATFORM_FUNCTION)
    repo.save.assert_called_once()


def assert_draft_rejected(repo, body, code, function_arn=PLATFORM_FUNCTION, status=422):
    with pytest.raises(ApiError) as error:
        Service(repo, "correlation").create(body, function_arn=function_arn)
    assert (error.value.status, error.value.code) == (status, code)
    assert body["externalIdSecretArn"] not in json.dumps(error.value.payload("correlation"))
    repo.active_github_connection.assert_not_called()
    repo.save.assert_not_called()
    repo.create_system_repository.assert_not_called()
    repo.record.assert_not_called()


@pytest.mark.parametrize("old, new, reason", [
    ("905000000001", "123456789012", "ACCOUNT_MISMATCH"),
    ("905000000001", "999999999999", "ACCOUNT_MISMATCH"),
    ("arn:aws:", "arn:aws-cn:", "ACCOUNT_MISMATCH"),
    ("ap-south-1", "us-east-1", "ACCOUNT_MISMATCH"),
    ("provisioning/", "discovery/", "ACCOUNT_MISMATCH"),
    ("CUS-test", "CUS-test-other", "NOT_APPROVED"),
    ("CUS-test", "CUS-Test", "NOT_APPROVED"),
    ("123456789012", "999999999999", "NOT_APPROVED"),
    ("external-id", "nested/external-id", "NOT_APPROVED"),
    ("external-id", "external-id-copy", "NOT_APPROVED"),
    ("-Ab12Cd", "", "NOT_APPROVED"),
    ("-Ab12Cd", "-Ab12Cd7", "NOT_APPROVED"),
])
def test_invalid_secret_rejected_even_when_in_approved_list(old, new, reason):
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    body = platform_request(repo)
    arn = body["externalIdSecretArn"].replace(old, new)
    body["externalIdSecretArn"] = arn
    baseline = repo.active_environment_snapshot.return_value[1]["configuration"]
    baseline["extensions"]["provisioningContract"]["provisioningSecrets"] = [arn]
    assert_draft_rejected(repo, body, "PROVISIONING_SECRET_" + reason)


@pytest.mark.parametrize("case", ["missing", "empty", "invalid", "recreated", "wrong-name", "null-contract"])
def test_secret_must_match_the_approved_snapshot(case):
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    body = platform_request(repo)
    extensions = repo.active_environment_snapshot.return_value[1]["configuration"]["extensions"]
    contract = extensions["provisioningContract"]
    if case == "missing":
        del contract["provisioningSecrets"]
    elif case == "empty":
        contract["provisioningSecrets"] = []
    elif case == "invalid":
        contract["provisioningSecrets"] = [None, {}, 42]
    elif case == "recreated":
        body["externalIdSecretArn"] = body["externalIdSecretArn"].replace("Ab12Cd", "ReNew1")
    elif case == "wrong-name":
        contract["provisioningSecrets"][0]["name"] += "-other"
    else:
        extensions["provisioningContract"] = None
    assert_draft_rejected(repo, body, "PROVISIONING_SECRET_NOT_APPROVED")


@pytest.mark.parametrize("context_arn", [None, "", "arn:aws:lambda:ap-south-1:905000000001", 123])
def test_missing_or_invalid_platform_identity_fails_closed(context_arn):
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    body = platform_request(repo)
    assert_draft_rejected(repo, body, "PROVISIONING_CONTEXT_UNAVAILABLE", context_arn, 503)


@pytest.mark.parametrize("old, new", [("123456789012", "905000000001"), ("arn:aws:", "arn:aws-cn:")])
def test_platform_secret_does_not_relax_target_role_validation(old, new):
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    body = platform_request(repo)
    body["provisioningRoleArn"] = body["provisioningRoleArn"].replace(old, new)
    assert_draft_rejected(repo, body, "PROVISIONING_ROLE_ACCOUNT_MISMATCH")


@pytest.mark.parametrize("case", ["other-secret", "other-role", "empty-catalogue", "foreign-owner"])
def test_legacy_blueprint_requires_exact_pair_and_cannot_override_catalogue(case):
    repo = repository("CLOUD_ENGINEER")
    baseline = repo.active_environment_snapshot.return_value[1]["configuration"]
    body = request()
    function = LOCAL_FUNCTION
    if case == "other-secret":
        body["externalIdSecretArn"] += "-other"
    elif case == "other-role":
        body["provisioningRoleArn"] = body["provisioningRoleArn"].replace("role/", "role/other/")
    elif case == "empty-catalogue":
        baseline["extensions"]["provisioningContract"]["provisioningSecrets"] = []
    else:
        function = PLATFORM_FUNCTION
        arn = body["externalIdSecretArn"].replace("123456789012", "905000000001")
        body["externalIdSecretArn"] = arn
        baseline["clusters"][0]["provisioning"]["externalIdSecretArn"] = arn
    assert_draft_rejected(repo, body, "PROVISIONING_SECRET_NOT_APPROVED", function)


def test_cross_account_blueprint_accepts_scoped_pinned_pair():
    repo = repository("CLOUD_ENGINEER")
    body = platform_request(repo)
    body["blueprintName"] = "default"
    baseline = repo.active_environment_snapshot.return_value[1]["configuration"]
    del baseline["extensions"]["provisioningContract"]["provisioningSecrets"]
    baseline["clusters"][0]["provisioning"]["externalIdSecretArn"] = body["externalIdSecretArn"]
    Service(repo, "correlation").create(body, function_arn=PLATFORM_FUNCTION)
    repo.save.assert_called_once()


def create_draft(repo, body):
    return Service(repo, "correlation", MagicMock()).create(body, function_arn=LOCAL_FUNCTION)


def test_create_pins_active_environment_approved_version(monkeypatch):
    monkeypatch.setenv("TERRAFORM_ARTIFACT_BUCKET", "state-bucket")
    monkeypatch.setenv("TERRAFORM_STATE_KMS_KEY_ARN", "arn:aws:kms:ap-south-1:123456789012:key/test")
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    repo = repository("CLOUD_ENGINEER")
    created = create_draft(repo, request())
    assert created["environmentApprovedVersion"] == 7
    assert created["terraformStateKey"].endswith("navigan-dev-01/terraform.tfstate")
    saved = repo.save.call_args.args[0]
    assert saved["workflow"]["terraformBackend"] == {
        "bucket": "state-bucket",
        "key": saved["terraform_state_key"],
        "region": "ap-south-1",
        "kmsKeyArn": "arn:aws:kms:ap-south-1:123456789012:key/test",
    }
    repo.active_environment_snapshot.assert_called_once_with("ENV-test", 7)
    repo.save.assert_called_once()
    repo.create_system_repository.assert_called_once_with(
        created["clusterId"],
        "CUS-test",
        "customer-platform",
        "customer-platform-navigan-dev-01-system",
    )


def test_active_approved_baseline_remains_usable_during_revision():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {
            "environment_id": "ENV-test",
            "customer_id": "CUS-test",
            "customer_status": "ACTIVE",
            "status": "DRAFT",
            "approved_status": "ACTIVE",
            "approved_version": 7,
        },
        {"snapshot": environment_snapshot()},
    ]
    principal = Principal("engineer", frozenset({"CLOUD_ENGINEER"}), frozenset(), True)
    environment, snapshot = Repository(db, principal).active_environment_snapshot("ENV-test", 7)
    assert environment["approved_version"] == 7
    assert snapshot == environment_snapshot()


def test_cluster_serialization_exposes_sanitized_identity_state():
    value = row("ACTIVE")
    value.update(
        {
            "identity_status": "FAILED",
            "identity_last_verified_at": None,
            "identity_failure_code": "OIDC_PROVIDER_UNAVAILABLE",
        }
    )

    result = serialize(value)

    assert result["identityIntegration"] == {
        "status": "FAILED",
        "lastVerifiedAt": None,
        "failureCode": "OIDC_PROVIDER_UNAVAILABLE",
    }
    assert "identityStatus" not in result


def test_missing_identity_record_returns_not_configured():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {**row("ACTIVE"), "customer_name": "Customer", "environment_name": "Environment"},
        None,
    ]
    principal = Principal(
        "engineer",
        frozenset({"CLOUD_ENGINEER"}),
        frozenset({"CUS-test"}),
        False,
    )

    result = Repository(db, principal).identity("CLU-test")

    assert result["status"] == "NOT_CONFIGURED"
    assert result["customerId"] == "CUS-test"


def test_save_never_writes_joined_identity_fields_to_cluster_table():
    db = MagicMock()
    principal = Principal(
        "engineer",
        frozenset({"CLOUD_ENGINEER"}),
        frozenset({"CUS-test"}),
        False,
    )
    value = row("ACTIVE")
    value.update(
        {
            "customer_name": "Customer",
            "environment_name": "Environment",
            "identity_status": "READY",
            "identity_last_verified_at": "now",
            "identity_failure_code": None,
        }
    )

    Repository(db, principal).save(value)

    sql = db.execute.call_args.args[0]
    assert "identity_status=" not in sql
    assert "identity_last_verified_at=" not in sql
    assert "identity_failure_code=" not in sql


def test_kubernetes_access_assignment_is_created_pending_and_audited():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {**row("ACTIVE"), "customer_name": "Customer", "environment_name": "Environment"},
        {
            "profile_id": "KAP-NAMESPACE-VIEWER",
            "profile_code": "NAMESPACE_VIEWER",
            "profile_name": "Namespace Viewer",
            "scope_type": "NAMESPACE",
        },
        {"namespace": "apps"},
        None,
    ]
    principal = Principal(
        "architect",
        frozenset({"PLATFORM_ARCHITECT"}),
        frozenset(),
        True,
    )

    result = Repository(db, principal).create_kubernetes_access(
        "CLU-test",
        {
            "subjectType": "GROUP",
            "subjectId": "NAVIGAN_CUSTOMER_CUS-test",
            "profileCode": "NAMESPACE_VIEWER",
            "namespace": "apps",
            "reason": "Application support",
        },
        "correlation",
    )

    assert result["status"] == "PENDING"
    assert result["namespace"] == "apps"
    statements = [call.args[0] for call in db.execute.call_args_list]
    assert any("kubernetes_access_assignments" in sql and "INSERT" in sql for sql in statements)
    assert any("access_audit_log" in sql and "INSERT" in sql for sql in statements)


def test_namespace_profile_requires_namespace():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {**row("ACTIVE"), "customer_name": "Customer", "environment_name": "Environment"},
        {
            "profile_id": "KAP-NAMESPACE-VIEWER",
            "profile_code": "NAMESPACE_VIEWER",
            "profile_name": "Namespace Viewer",
            "scope_type": "NAMESPACE",
        },
    ]
    principal = Principal(
        "architect",
        frozenset({"PLATFORM_ARCHITECT"}),
        frozenset(),
        True,
    )

    with pytest.raises(ApiError) as error:
        Repository(db, principal).create_kubernetes_access(
            "CLU-test",
            {
                "subjectType": "GROUP",
                "subjectId": "NAVIGAN_CUSTOMER_CUS-test",
                "profileCode": "NAMESPACE_VIEWER",
                "reason": "Application support",
            },
            "correlation",
        )

    assert error.value.code == "NAMESPACE_REQUIRED"


def test_namespace_profile_rejects_namespace_not_in_verified_inventory():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {**row("ACTIVE"), "customer_name": "Customer", "environment_name": "Environment"},
        {
            "profile_id": "KAP-NAMESPACE-VIEWER",
            "profile_code": "NAMESPACE_VIEWER",
            "profile_name": "Namespace Viewer",
            "scope_type": "NAMESPACE",
        },
        None,
    ]
    principal = Principal(
        "architect",
        frozenset({"PLATFORM_ARCHITECT"}),
        frozenset(),
        True,
    )

    with pytest.raises(ApiError) as error:
        Repository(db, principal).create_kubernetes_access(
            "CLU-test",
            {
                "subjectType": "GROUP",
                "subjectId": "NAVIGAN_CUSTOMER_CUS-test",
                "profileCode": "NAMESPACE_VIEWER",
                "namespace": "unknown",
                "reason": "Application support",
            },
            "correlation",
        )

    assert error.value.code == "NAMESPACE_NOT_DISCOVERED"


def test_namespace_inventory_is_not_configured_until_connector_reports():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {**row("ACTIVE"), "customer_name": "Customer", "environment_name": "Environment"},
        None,
    ]
    principal = Principal(
        "architect",
        frozenset({"PLATFORM_ARCHITECT"}),
        frozenset(),
        True,
    )

    result = Repository(db, principal).kubernetes_namespaces("CLU-test")

    assert result["status"] == "NOT_CONFIGURED"
    assert result["namespaces"] == []


def test_platform_component_inventory_includes_unreported_required_components():
    db = MagicMock()
    cluster = {
        **row("BOOTSTRAPPING"),
        "customer_name": "Customer",
        "environment_name": "Environment",
    }
    cluster["configuration"]["platformBaseline"] = {
        "requiredComponents": ["connector", "argocd", "prometheus"],
    }
    db.execute.return_value.fetchone.side_effect = [
        cluster,
        {
            "status": "DEGRADED",
            "connector_id": "KCC-test",
            "source_revision": 4,
            "observed_at": None,
        },
        None,
    ]
    db.execute.return_value.fetchall.return_value = [
        {
            "component_code": "connector",
            "status": "READY",
            "version": None,
            "sync_status": None,
            "health_status": "Healthy",
            "observed_at": None,
            "source_revision": 4,
        },
        {
            "component_code": "argocd",
            "status": "READY",
            "version": None,
            "sync_status": "Synced",
            "health_status": "Healthy",
            "observed_at": None,
            "source_revision": 4,
        },
    ]
    principal = Principal(
        "architect",
        frozenset({"PLATFORM_ARCHITECT"}),
        frozenset(),
        True,
    )

    result = Repository(db, principal).platform_components("CLU-test")

    assert result["status"] == "DEGRADED"
    assert result["components"][-1] == {
        "componentCode": "prometheus",
        "status": "MISSING",
        "version": None,
        "syncStatus": "Unknown",
        "healthStatus": "Not reported",
        "observedAt": None,
        "sourceRevision": None,
    }


def test_cognito_directory_uses_stable_user_subjects(monkeypatch):
    client = MagicMock()
    client.list_users.return_value = {
        "Users": [
            {
                "Username": "person@example.com",
                "Enabled": True,
                "UserStatus": "CONFIRMED",
                "Attributes": [
                    {"Name": "sub", "Value": "stable-user-subject"},
                    {"Name": "email", "Value": "person@example.com"},
                    {"Name": "name", "Value": "Example Person"},
                ],
            }
        ]
    }
    client.list_groups.return_value = {
        "Groups": [
            {
                "GroupName": "NAVIGAN_CUSTOMER_CUS-test",
                "Description": "Customer engineering team",
            }
        ]
    }
    monkeypatch.setenv("IDENTITY_USER_POOL_ID", "ap-south-1_example")
    monkeypatch.setattr(
        "navigan.modules.cluster_management.handler.boto3.client",
        lambda service: client,
    )

    result = identity_subjects()

    assert result["users"][0]["id"] == "stable-user-subject"
    assert result["users"][0]["displayName"] == "Example Person"
    assert "person@example.com" in result["users"][0]["aliases"]
    assert result["groups"][0]["id"] == "NAVIGAN_CUSTOMER_CUS-test"
    assert result["truncated"] is False


def test_create_owns_configuration_and_provisioning_on_cluster_request():
    repo = repository("CLOUD_ENGINEER")
    created = create_draft(repo, request())
    assert created["configuration"]["kubernetesVersion"] == "1.33"
    assert created["configuration"]["blueprintName"] == "default"
    assert created["configuration"]["nodeGroups"][0]["purpose"] == "SYSTEM"
    assert created["configuration"]["platformBaseline"]["requiredComponents"] == [
        "connector",
        "argocd",
        "falco",
        "prometheus",
        "grafana",
        "headlamp",
    ]
    assert "connector" in created["configuration"]["platformBaseline"]["components"]
    assert created["provisioningRoleArn"].endswith("NaviganProvisioningRole")
    assert created["externalIdSecretArn"] == provisioning_configuration()["externalIdSecretArn"]
    assert "ebsCsi" not in created["configuration"]
    assert created["terraformModuleVersion"] == "1.1.0"


@pytest.mark.parametrize("controller_role, expected_error", [
    ("arn:aws:iam::123456789012:role/ApprovedEbsCsiController", None),
    ("arn:aws:iam::999999999999:role/ApprovedEbsCsiController", "EBS_CSI_CONTROLLER_ROLE_INVALID"),
    (provisioning_configuration()["roleArn"], "EBS_CSI_CONTROLLER_ROLE_INVALID"),
    (None, "EBS_CSI_NOT_APPROVED"),
])
def test_cluster_storage_requires_an_explicit_approved_environment_capability(controller_role, expected_error):
    repo = repository("CLOUD_ENGINEER")
    _, approved = repo.active_environment_snapshot.return_value
    if controller_role is not None:
        approved["configuration"]["extensions"]["provisioningContract"]["ebsCsi"] = {
            "addonVersion": "v1.61.0-eksbuild.1",
            "podIdentityAgentVersion": "v1.3.10-eksbuild.1",
            "controllerRoleArn": controller_role,
        }
    body = {**request(), "enableEbsCsi": True}
    service = Service(repo, "correlation")
    if expected_error:
        with pytest.raises(ApiError) as error:
            service.create(body, function_arn=LOCAL_FUNCTION)
        assert error.value.code == expected_error
    else:
        created = service.create(body, function_arn=LOCAL_FUNCTION)
        assert created["terraformModuleVersion"] == "1.1.0"
        assert created["configuration"]["ebsCsi"] == (
            approved["configuration"]["extensions"]["provisioningContract"]["ebsCsi"]
        )


def test_create_accepts_another_version_from_the_approved_contract():
    repo = repository("CLOUD_ENGINEER")
    created = create_draft(repo, {**request(), "kubernetesVersion": "1.34"})
    assert created["configuration"]["kubernetesVersion"] == "1.34"


def test_create_rejects_version_outside_the_approved_contract():
    repo = repository("CLOUD_ENGINEER")
    with pytest.raises(ApiError) as error:
        create_draft(repo, {**request(), "kubernetesVersion": "1.36"})
    assert error.value.code == "KUBERNETES_VERSION_NOT_APPROVED"


def test_create_rejects_unsupported_version_from_the_approved_contract():
    repo = repository("CLOUD_ENGINEER")
    with pytest.raises(ApiError) as error:
        create_draft(repo, {**request(), "kubernetesVersion": "1.35"})
    assert error.value.code == "KUBERNETES_VERSION_NOT_APPROVED"


def test_private_blueprint_rejects_public_endpoint_access():
    repo = repository("CLOUD_ENGINEER")
    with pytest.raises(ApiError) as error:
        create_draft(repo, {**request(), "endpointAccess": "PUBLIC_AND_PRIVATE"})
    assert error.value.code == "ENDPOINT_ACCESS_NOT_APPROVED"


def test_create_captures_optional_description():
    repo = repository("CLOUD_ENGINEER")
    created = create_draft(repo, {**request(), "description": "Blue-green migration cluster."})
    assert created["description"] == "Blue-green migration cluster."

    repo_without = repository("CLOUD_ENGINEER")
    created_without = create_draft(repo_without, request())
    assert created_without["description"] is None


def test_create_requires_environment_cluster_blueprint():
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    with pytest.raises(ApiError) as error:
        create_draft(repo, request())
    assert error.value.code == "CLUSTER_BLUEPRINT_NOT_APPROVED"


def test_create_uses_approved_environment_catalogue_without_named_blueprint():
    repo = repository("CLOUD_ENGINEER", missing_cluster=True)
    created = create_draft(repo, platform_request(repo, platform="123456789012"))
    assert created["configuration"]["blueprintName"] == "environment-default"
    assert created["configuration"]["kubernetesVersion"] == "1.33"
    assert created["configuration"]["nodeGroups"][0]["instanceTypes"] == [
        "m6i.large",
        "m6a.large",
    ]


def test_create_rejects_undersized_system_node_group():
    repo = repository("CLOUD_ENGINEER")
    snapshot = environment_snapshot()
    snapshot["configuration"]["clusters"][0]["nodeGroups"][0].update(
        {"minSize": 1, "desiredSize": 1}
    )
    repo.active_environment_snapshot.return_value = (
        {"approved_version": 7, "customer_id": "CUS-test", "environment_id": "ENV-test"},
        snapshot,
    )

    with pytest.raises(ApiError) as error:
        create_draft(repo, request())

    assert error.value.code == "SYSTEM_NODE_GROUP_CAPACITY_REQUIRED"


def test_create_rejects_micro_system_node_group():
    repo = repository("CLOUD_ENGINEER")
    snapshot = environment_snapshot()
    snapshot["configuration"]["clusters"][0]["nodeGroups"][0]["instanceTypes"] = [
        "t3.micro"
    ]
    repo.active_environment_snapshot.return_value = (
        {"approved_version": 7, "customer_id": "CUS-test", "environment_id": "ENV-test"},
        snapshot,
    )

    with pytest.raises(ApiError) as error:
        create_draft(repo, request())

    assert error.value.code == "SYSTEM_NODE_GROUP_INSTANCE_TYPE_UNSUPPORTED"


def application_node_group():
    return {
        "name": "checkout-workers",
        "purpose": "APPLICATION",
        "instanceTypes": ["m6i.large", "m6a.large"],
        "capacityType": "ON_DEMAND",
        "minSize": 1,
        "desiredSize": 2,
        "maxSize": 4,
        "diskSizeGiB": 80,
    }


def node_group_request_row(status="DRAFT", user="engineer"):
    return {
        "request_id": "KNG-0123456789abcdef0123456789abcdef",
        "cluster_id": "CLU-test",
        "customer_id": "CUS-test",
        "node_group": application_node_group(),
        "reason": "Checkout application onboarding",
        "status": status,
        "version": 1,
        "plan_artifact_key": None,
        "plan_sha256": None,
        "provider_execution_id": None,
        "execution_artifact_prefix": None,
        "workflow": {},
        "created_by": user,
        "created_at": "now",
        "updated_by": user,
        "updated_at": "now",
    }


def test_cloud_engineer_can_create_application_node_group_request():
    repo = repository("CLOUD_ENGINEER", row("ACTIVE"))

    created = Service(repo, "correlation", MagicMock()).create_node_group_request(
        "CLU-test",
        {
            "nodeGroup": application_node_group(),
            "reason": "Checkout application onboarding",
        },
    )

    assert created["status"] == "DRAFT"
    assert created["nodeGroup"]["purpose"] == "APPLICATION"
    repo.save_node_group_request.assert_called_once()


def test_node_group_request_requires_active_cluster():
    repo = repository("CLOUD_ENGINEER", row("BOOTSTRAPPING"))

    with pytest.raises(ApiError) as error:
        Service(repo, "correlation", MagicMock()).create_node_group_request(
            "CLU-test",
            {
                "nodeGroup": application_node_group(),
                "reason": "Checkout application onboarding",
            },
        )

    assert error.value.code == "CLUSTER_NOT_READY"


def test_node_group_approval_plans_existing_and_proposed_groups():
    cluster = row("ACTIVE")
    request_row = node_group_request_row("SUBMITTED")
    repo = repository("PLATFORM_ARCHITECT", cluster, "architect")
    repo.get_node_group_request.return_value = request_row
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", "executions/node-group")

    updated = Service(repo, "correlation", provisioner).change_node_group_request(
        "CLU-test",
        request_row["request_id"],
        "approve",
        {"version": 1, "comments": "Approved application capacity"},
    )

    assert updated["status"] == "PLAN_RUNNING"
    execution_cluster = provisioner.start.call_args.args[1]
    assert [group["name"] for group in execution_cluster["configuration"]["nodeGroups"]] == [
        "general",
        "checkout-workers",
    ]
    repo.pinned_environment_snapshot.assert_called_once_with("ENV-test", 7)


@pytest.mark.parametrize("prior", ["FAILED", "PASSED", None])
def test_node_group_regenerates_plan_after_failed_certification(prior):
    row_to_retry = node_group_request_row("PLAN_READY")
    approval = {"by": "architect", "at": "now"}
    row_to_retry["workflow"] = {"approved": approval, "certification": {"status": prior}}
    row_to_retry.update(plan_sha256="old-hash", provider_execution_id="old-build")
    repo = repository("PLATFORM_ARCHITECT", row("ACTIVE"), "architect")
    repo.get_node_group_request.return_value = row_to_retry
    provisioner = MagicMock()
    provisioner.start.return_value = ("new-build", "executions/node-group")
    service = Service(repo, "correlation", provisioner)

    with pytest.raises(ApiError) as error:
        service.change_node_group_request("CLU-test", row_to_retry["request_id"], "apply", {"version": 1})
    assert error.value.code == "PLAN_NOT_CERTIFIED"
    provisioner.start.assert_not_called()

    updated = service.change_node_group_request(
        "CLU-test", row_to_retry["request_id"], "retry", {"version": 1}
    )

    assert updated["status"] == "PLAN_RUNNING"
    assert updated["version"] == 2
    assert updated["planSha256"] is None
    assert updated["workflow"]["certification"] == {"status": "PENDING"}
    assert updated["workflow"]["approved"] == approval
    assert updated["workflow"]["currentExecution"]["retryOf"] == "old-build"
    provisioner.start.assert_called_once()
    assert provisioner.start.call_args.args[0] == "plan"
    repo.record_node_group_request.assert_called_once()


@pytest.mark.parametrize(
    ("status", "certification", "approver", "cluster_status", "role", "error_code"),
    [
        ("PLAN_READY", "PASSED", "architect", "ACTIVE", "PLATFORM_ARCHITECT", "INVALID_STATUS_TRANSITION"),
        ("PLAN_RUNNING", "FAILED", "architect", "ACTIVE", "PLATFORM_ARCHITECT", "INVALID_STATUS_TRANSITION"),
        ("PLAN_READY", "FAILED", None, "ACTIVE", "PLATFORM_ARCHITECT", "INDEPENDENT_REVIEW_REQUIRED"),
        ("PLAN_READY", "FAILED", "engineer", "ACTIVE", "PLATFORM_ARCHITECT", "INDEPENDENT_REVIEW_REQUIRED"),
        ("PLAN_READY", "FAILED", "architect", "DELETING", "PLATFORM_ARCHITECT", "CLUSTER_NOT_READY"),
        ("PLAN_READY", "FAILED", "architect", "ACTIVE", "CLOUD_ENGINEER", "FORBIDDEN"),
    ],
)
def test_node_group_regenerate_rejects_ineligible_request(
    status, certification, approver, cluster_status, role, error_code, plan_evidence
):
    row_to_retry = node_group_request_row(status)
    row_to_retry["workflow"] = {"certification": {"status": certification}}
    if certification == "PASSED":
        bound = {**row_to_retry, "configuration": row("ACTIVE")["configuration"],
                 "terraform_module_version": row("ACTIVE")["terraform_module_version"],
                 "application_group": row_to_retry["node_group"]["name"]}
        plan_evidence(bound)
        row_to_retry.update(bound)
    if approver:
        row_to_retry["workflow"]["approved"] = {"by": approver}
    repo = repository(role, row(cluster_status), "reviewer")
    repo.get_node_group_request.return_value = row_to_retry
    provisioner = MagicMock()

    with pytest.raises(ApiError) as error:
        Service(repo, "correlation", provisioner).change_node_group_request(
            "CLU-test", row_to_retry["request_id"], "retry", {"version": 1}
        )

    assert error.value.code == error_code
    provisioner.start.assert_not_called()
    repo.save_node_group_request.assert_not_called()


def test_system_node_group_migration_preserves_application_groups():
    cluster = row("ACTIVE")
    cluster["configuration"]["nodeGroups"].append(
        {
            "name": "app-node-grp1",
            "purpose": "APPLICATION",
            "instanceTypes": ["t3.micro"],
            "capacityType": "ON_DEMAND",
            "desiredSize": 1,
            "minSize": 1,
            "maxSize": 3,
            "diskSizeGiB": 50,
        }
    )
    repo = repository("PLATFORM_ARCHITECT", cluster, "architect")
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", "executions/system-migration")

    updated = Service(repo, "correlation", provisioner).migrate_system_node_group(
        "CLU-test",
        {
            "version": 1,
            "legacyNodeGroupName": "general",
            "targetNodeGroup": {
                "name": "navigan-system-v1",
                "purpose": "SYSTEM",
                "managementMode": "ADOPTED",
                "instanceTypes": ["t3.medium"],
                "capacityType": "ON_DEMAND",
                "desiredSize": 2,
                "minSize": 2,
                "maxSize": 4,
                "diskSizeGiB": 40,
            },
            "reason": "Adopt the approved system node group",
        },
    )

    groups = updated["configuration"]["nodeGroups"]
    assert [group["name"] for group in groups] == [
        "navigan-system-v1",
        "app-node-grp1",
    ]
    assert groups[0]["managementMode"] == "ADOPTED"
    assert updated["status"] == "PLAN_RUNNING"
    execution = provisioner.start.call_args.args[1]
    assert execution["configuration"]["systemNodeGroupMigration"][
        "legacyNodeGroupName"
    ] == "general"


def test_system_node_group_migration_accepts_legacy_first_group_without_purpose():
    cluster = row("ACTIVE")
    cluster["configuration"]["nodeGroups"][0].pop("purpose", None)
    repo = repository("PLATFORM_ARCHITECT", cluster, "architect")
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", "executions/system-migration")

    updated = Service(repo, "correlation", provisioner).migrate_system_node_group(
        "CLU-test",
        {
            "version": 1,
            "legacyNodeGroupName": "general",
            "targetNodeGroup": {
                "name": "navigan-system-v1",
                "purpose": "SYSTEM",
                "managementMode": "ADOPTED",
                "instanceTypes": ["t3.medium"],
                "capacityType": "ON_DEMAND",
                "desiredSize": 2,
                "minSize": 2,
                "maxSize": 4,
                "diskSizeGiB": 40,
            },
            "reason": "Replace the implicit legacy system group",
        },
    )

    assert updated["configuration"]["nodeGroups"][0]["name"] == "navigan-system-v1"


def test_system_migration_preserves_active_application_request_capacity():
    cluster = row("ACTIVE")
    repo = repository("PLATFORM_ARCHITECT", cluster, "architect")
    repo.active_application_node_groups.return_value = [
        {
            "name": "app-node-grp1",
            "purpose": "APPLICATION",
            "instanceTypes": ["t3.micro"],
            "capacityType": "ON_DEMAND",
            "desiredSize": 1,
            "minSize": 1,
            "maxSize": 3,
            "diskSizeGiB": 50,
        }
    ]
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", "executions/system-migration")

    Service(repo, "correlation", provisioner).migrate_system_node_group(
        "CLU-test",
        {
            "version": 1,
            "legacyNodeGroupName": "general",
            "targetNodeGroup": {
                "name": "navigan-system-v1",
                "purpose": "SYSTEM",
                "managementMode": "ADOPTED",
                "instanceTypes": ["t3.medium"],
                "capacityType": "ON_DEMAND",
                "desiredSize": 2,
                "minSize": 2,
                "maxSize": 4,
                "diskSizeGiB": 40,
            },
            "reason": "Preserve active application capacity during migration",
        },
    )

    execution = provisioner.start.call_args.args[1]
    assert [group["name"] for group in execution["configuration"]["nodeGroups"]] == [
        "navigan-system-v1",
        "app-node-grp1",
    ]


def test_eks_module_attaches_a_shared_managed_security_group_to_every_node_pool():
    module = (
        Path(__file__).parents[1] / "terraform" / "modules" / "aws-eks" / "main.tf"
    ).read_text(encoding="utf-8")

    assert 'resource "aws_security_group" "managed_nodes"' in module
    assert "managed_nodes_self" in module
    assert "distinct(concat(" in module
    assert "[aws_security_group.managed_nodes.id]" in module


def test_create_rejects_provisioning_role_from_another_account():
    repo = repository("CLOUD_ENGINEER")
    with pytest.raises(ApiError) as error:
        create_draft(
            repo, {
                **request(),
                "provisioningRoleArn":
                    "arn:aws:iam::999999999999:role/NaviganProvisioningRole",
            }
        )
    assert error.value.status == 422
    assert error.value.code == "PROVISIONING_ROLE_ACCOUNT_MISMATCH"


def test_architect_cannot_author_cluster_request():
    repo = repository("PLATFORM_ARCHITECT", user="architect")
    with pytest.raises(ApiError) as error:
        create_draft(repo, request())
    assert error.value.status == 403


def test_request_author_cannot_review_own_request():
    value = row("SUBMITTED", "maker")
    value["workflow"] = {"submitted": {"by": "maker"}}
    repo = repository("PLATFORM_ARCHITECT", value, "maker")
    with pytest.raises(ApiError) as error:
        Service(repo, "correlation", MagicMock()).change("CLU-test", "review", {"version": 1})
    assert error.value.code == "INDEPENDENT_REVIEW_REQUIRED"


def test_apply_uses_only_the_saved_plan(plan_evidence, installer_sessions):
    value = row("PLAN_READY")
    value["plan_artifact_key"] = "executions/plan/terraform.tfplan"
    value["plan_sha256"] = "a" * 64
    plan_evidence(value)
    from navigan.modules.cluster_management.bootstrap_access import automatic_evidence
    value["workflow"]["bootstrapAccess"] = automatic_evidence(
        None, value, LOCAL_FUNCTION, value["plan_sha256"], value["provider_execution_id"],
    )
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", "executions/apply")
    updated = Service(repo, "correlation", provisioner).change(
        "CLU-test", "apply", {"version": 1, "comments": "approved"}
    )
    assert updated["status"] == "APPLYING"
    provisioner.start.assert_called_once()


def test_apply_rejects_uncertified_plan():
    value = row("PLAN_READY")
    value["plan_artifact_key"] = "executions/plan/terraform.tfplan"
    value["plan_sha256"] = "a" * 64
    repo = repository("PLATFORM_ARCHITECT", value, "architect")

    with pytest.raises(ApiError) as error:
        Service(repo, "correlation", MagicMock()).change(
            "CLU-test", "apply", {"version": 1, "comments": "approved"}
        )

    assert error.value.code == "PLAN_NOT_CERTIFIED"


@pytest.mark.parametrize(
    ("action", "initial", "target"),
    [("stop", "ACTIVE", "STOPPING"), ("start", "STOPPED", "STARTING")],
)
def test_cluster_capacity_lifecycle_actions(action, initial, target):
    value = row(initial)
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", f"executions/{action}")
    updated = Service(repo, "correlation", provisioner).change(
        "CLU-test", action, {"version": 1, "comments": "approved operation"}
    )
    assert updated["status"] == target
    assert updated["workflow"]["currentExecution"]["mode"] == action
    assert updated["workflow"]["currentExecution"]["buildId"] == "build-id"
    provisioner.start.assert_called_once()


def test_delete_requires_reason_and_uses_recorded_state():
    value = row("ACTIVE")
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    with pytest.raises(ApiError) as error:
        Service(repo, "correlation", MagicMock()).change(
            "CLU-test", "delete", {"version": 1}
        )
    assert error.value.code == "REASON_REQUIRED"

    provisioner = MagicMock()
    provisioner.start.return_value = ("build-id", "executions/delete")
    updated = Service(repo, "correlation", provisioner).change(
        "CLU-test", "delete", {"version": 1, "reason": "Obsolete test cluster"}
    )
    assert updated["status"] == "DELETING"
    repo.pinned_environment_snapshot.assert_called_once_with("ENV-test", 7)
    repo.active_environment_snapshot.assert_not_called()


def test_approval_automatically_starts_terraform_plan():
    value = row("UNDER_REVIEW")
    value["created_by"] = "engineer"
    value["workflow"] = {"submitted": {"by": "engineer"}}
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-plan", "executions/plan")

    updated = Service(repo, "correlation", provisioner).change(
        "CLU-test", "approve", {"version": 1, "comments": "approved"}
    )

    assert updated["status"] == "PLAN_RUNNING"
    assert updated["planArtifactKey"] == "executions/plan/terraform.tfplan"
    provisioner.start.assert_called_once_with(
        "plan", value, environment_snapshot()
    )


def test_new_cluster_approval_requires_github_organization_authorization():
    value = row("UNDER_REVIEW")
    value["created_by"] = "engineer"
    value["workflow"] = {"submitted": {"by": "engineer"}}
    value["configuration"]["platformBaseline"] = {
        "repository": {
            "organization": "customer-platform",
            "name": "customer-platform-navigan-dev-01-system",
            "connectionStatus": "AUTHORIZATION_REQUIRED",
        }
    }
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    repo.active_github_connection.return_value = None

    provisioner = MagicMock()
    with pytest.raises(ApiError) as exc:
        Service(repo, "correlation", provisioner).change(
            "CLU-test", "approve", {"version": 1, "comments": "approved"}
        )
    assert exc.value.code == "GITHUB_AUTHORIZATION_REQUIRED"
    assert value["status"] == "UNDER_REVIEW"
    assert "approved" not in value["workflow"]
    repo.save.assert_not_called()
    provisioner.start.assert_not_called()


def test_approval_can_start_directly_from_submitted():
    value = row("SUBMITTED")
    value["created_by"] = "engineer"
    value["workflow"] = {"submitted": {"by": "engineer"}}
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    provisioner = MagicMock()
    provisioner.start.return_value = ("build-plan", "executions/plan")

    updated = Service(repo, "correlation", provisioner).change(
        "CLU-test", "approve", {"version": 1, "comments": "approved"}
    )

    assert updated["status"] == "PLAN_RUNNING"


def test_update_can_only_rename_the_cluster():
    repo = repository("CLOUD_ENGINEER")
    updated = Service(repo, "correlation", MagicMock()).change(
        "CLU-test", "update",
        {"version": 1, "clusterName": "navigan-dev-02", "description": "Updated context."},
    )
    assert updated["clusterName"] == "navigan-dev-02"
    assert updated["description"] == "Updated context."
    assert updated["configuration"]["kubernetesVersion"] == "1.33"


def test_repository_get_excludes_archived_ownership_records():
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = row("ACTIVE")
    principal = Principal(
        "engineer", frozenset({"CLOUD_ENGINEER"}), frozenset(), True
    )

    Repository(db, principal).get("CLU-test")

    sql = db.execute.call_args.args[0]
    assert "workflow->>'ownershipStatus'" in sql
    assert "'ARCHIVED'" in sql


def test_repository_list_excludes_archived_ownership_records():
    db = MagicMock()
    count_result = MagicMock()
    count_result.fetchone.return_value = {"n": 0}
    rows_result = MagicMock()
    rows_result.fetchall.return_value = []
    db.execute.side_effect = [count_result, rows_result]
    principal = Principal(
        "engineer", frozenset({"CLOUD_ENGINEER"}), frozenset(), True
    )

    Repository(db, principal).list({"page": 0, "pageSize": 20})

    count_sql = db.execute.call_args_list[0].args[0]
    rows_sql = db.execute.call_args_list[1].args[0]
    assert "workflow->>'ownershipStatus'" in count_sql
    assert "workflow->>'ownershipStatus'" in rows_sql


def storage_enrollment_case():
    cluster = row("ACTIVE")
    repo = repository("PLATFORM_ARCHITECT", cluster, user="architect")
    approved = environment_snapshot()
    settings = {
        "addonVersion": "v1.68.1-eksbuild.1",
        "podIdentityAgentVersion": "v1.4.1-eksbuild.3",
        "controllerRoleArn": "arn:aws:iam::123456789012:role/EbsController",
    }
    approved["configuration"]["extensions"]["provisioningContract"]["ebsCsi"] = settings
    approved["configuration"]["network"] = {"updated": True}
    repo.active_environment_snapshot.return_value = ({"approved_version": 8}, approved)
    repo.storage_enrollment_blocked.return_value = False
    repo.pinned_environment_snapshot.return_value[1]["configuration"]["network"] = {"original": True}
    provisioner = MagicMock()
    provisioner.start.return_value = ("fixture:build", "executions/fixture")
    return cluster, repo, settings, provisioner, Service(repo, "test", provisioner)


def test_storage_uses_the_existing_state_and_only_pins_new_storage_settings(plan_evidence):
    cluster, repo, settings, provisioner, service = storage_enrollment_case()
    service.change(cluster["cluster_id"], "plan", {
        "version": 1, "storageAction": "enable", "reason": "Prepare block storage",
    })

    mode, execution, snapshot = provisioner.start.call_args.args
    assert mode == "storage-plan"
    assert execution["terraform_state_key"] == cluster["terraform_state_key"]
    assert execution["terraform_module_version"] == "1.1.0"
    assert execution["configuration"]["ebsCsi"] == settings
    assert cluster["environment_approved_version"] == 7
    assert cluster["workflow"]["ebsCsiEnrollment"]["environmentApprovedVersion"] == 8
    assert "ebsCsi" not in cluster["configuration"]
    assert snapshot["configuration"]["network"] == {"original": True}
    assert snapshot["configuration"]["extensions"]["provisioningContract"]["ebsCsi"] == settings
    assert "ebsCsi" not in repo.pinned_environment_snapshot.return_value[1]["configuration"]["extensions"]["provisioningContract"]

    plan_evidence(cluster, storage=True)
    digest = cluster["plan_sha256"]
    cluster["status"] = "PLAN_READY"
    cluster["workflow"]["ebsCsiEnrollment"]["status"] = "PLAN_READY"
    with pytest.raises(ApiError) as error:
        service.change(cluster["cluster_id"], "apply", {
            "version": 2, "storagePlanSha256": "b" * 64,
        })
    assert error.value.code == "PLAN_NOT_CERTIFIED"
    assert provisioner.start.call_count == 1
    service.change(cluster["cluster_id"], "apply", {"version": 2, "storagePlanSha256": digest})
    repo.active_environment_snapshot.assert_called_with("ENV-test", 8)
    assert provisioner.start.call_args.args[0] == "storage-apply"
    assert cluster["workflow"]["ebsCsiEnrollment"]["approvedPlanSha256"] == digest
    assert cluster["workflow"]["ebsCsiEnrollment"]["approvedBy"] == "architect"


def test_storage_rejects_cross_region_approval_and_conflicting_work():
    cluster, repo, _, provisioner, service = storage_enrollment_case()
    body = {"version": 1, "storageAction": "enable", "reason": "Prepare block storage"}
    repo.active_environment_snapshot.return_value[1]["configuration"]["location"]["region"] = "eu-west-1"
    with pytest.raises(ApiError) as error:
        service.change(cluster["cluster_id"], "plan", body)
    assert error.value.code == "EBS_CSI_ENVIRONMENT_MISMATCH"
    repo.storage_enrollment_blocked.return_value = True
    with pytest.raises(ApiError) as error:
        service.change(cluster["cluster_id"], "plan", body)
    assert error.value.code == "CLUSTER_CHANGE_IN_PROGRESS"
    provisioner.start.assert_not_called()


def test_storage_gitops_review_uses_cluster_repository_and_is_idempotent():
    cluster, repo, settings, provisioner, service = storage_enrollment_case()
    cluster["configuration"]["ebsCsi"] = settings
    repo.system_repository_access.return_value = {
        "customer_id": cluster["customer_id"],
        "repository_url": "https://github.com/example/customer-eks-system",
        "default_branch": "production",
    }
    github = MagicMock()
    github.prepare_storage_review.return_value = {
        "status": "REVIEW_READY",
        "reviewUrl": "https://github.com/example/customer-eks-system/compare/production...navigan/ebs-csi-storage",
    }
    identifier = cluster["cluster_id"]
    result = service.prepare_storage_gitops(cluster, {"version": 1}, github)
    repo.system_repository_access.assert_called_once_with(identifier)
    assert result["workflow"]["ebsCsiGitOps"] == github.prepare_storage_review.return_value
    assert result["version"] == 2
    manifests = github.prepare_storage_review.call_args.args[1]
    assert set(manifests) == {"applications/25-ebs-storage.yaml", "storage-classes/ebs-gp3.yaml"}
    assert "targetRevision: production" in manifests["applications/25-ebs-storage.yaml"]
    assert service.prepare_storage_gitops(cluster, {"version": 2}, github)["version"] == 2
    repo.save.assert_called_once_with(cluster)
    repo.record.assert_called_once()
    provisioner.start.assert_not_called()


@pytest.mark.parametrize(("role", "allowed_customer", "expected_status"), [
    ("PLATFORM_ARCHITECT", "CUS-test", 200),
    ("CLOUD_ENGINEER", "CUS-test", 403),
    ("PLATFORM_ARCHITECT", "CUS-other", 403),
])
def test_storage_gitops_api_checks_access_and_stages_review_once(monkeypatch, role, allowed_customer, expected_status):
    cluster, repo, settings, _, _ = storage_enrollment_case()
    cluster["configuration"]["ebsCsi"] = settings
    repo.principal = Principal("actor", frozenset({role}), frozenset({cluster["customer_id"]}))
    repo.system_repository_access.return_value = {
        "customer_id": cluster["customer_id"],
        "repository_url": "https://github.com/example/customer-eks-system",
        "default_branch": "main",
    }
    access = EffectiveAccess("actor", "Actor", 1, frozenset({"cluster.apply"}), (Scope("CUSTOMER", allowed_customer),))
    evaluator = MagicMock()
    evaluator.evaluate.return_value = access
    idempotency, github = MagicMock(), MagicMock()
    idempotency.idempotency_get.return_value = None
    review = {"status": "REVIEW_READY", "baseBranch": "main", "reviewBranch": "navigan/ebs-csi-storage"}
    github.prepare_storage_review.return_value = review
    monkeypatch.setattr(cluster_handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(cluster_handler, "Repository", lambda *_: repo)
    monkeypatch.setattr(cluster_handler, "CustomerRepository", lambda *_: idempotency)
    monkeypatch.setattr(cluster_handler, "AccessEvaluator", lambda _: evaluator)
    monkeypatch.setattr("navigan.modules.cluster_management.service.GitHubApp", lambda: github)
    event = {
        "rawPath": f"/api/v1/clusters/{cluster['cluster_id']}/storage-gitops",
        "headers": {"Content-Type": "application/json", "Idempotency-Key": "storage-review", "If-Match": "1"},
        "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": {
            "sub": "actor", "roles": [role], "customer_ids": [cluster["customer_id"]],
        }}}},
        "body": "{}",
    }

    result = cluster_handler.lambda_handler(event, None)

    assert result["statusCode"] == expected_status
    if expected_status == 403:
        github.prepare_storage_review.assert_not_called()
        idempotency.idempotency_get.assert_not_called()
        idempotency.idempotency_put.assert_not_called()
        return

    repo.get.assert_called_once_with(cluster["cluster_id"], lock=True)
    assert result["headers"]["ETag"] == "2"
    assert json.loads(result["body"])["workflow"]["ebsCsiGitOps"] == review
    idempotency.idempotency_get.return_value = idempotency.idempotency_put.call_args.args[3]
    replay = cluster_handler.lambda_handler(event, None)
    assert replay["headers"]["Idempotency-Replayed"] == "true"
    assert json.loads(replay["body"]) == json.loads(result["body"])

    evaluator.evaluate.return_value = EffectiveAccess("actor", "Actor", 2, frozenset(), access.scopes)
    denied_replay = cluster_handler.lambda_handler(event, None)
    assert denied_replay["statusCode"] == 403
    assert "Idempotency-Replayed" not in denied_replay["headers"]
    github.prepare_storage_review.assert_called_once()


@pytest.mark.parametrize(("case", "error"), [
    ("stale-version", "CONCURRENT_UPDATE"),
    ("unprovisioned", "EBS_CSI_GITOPS_UNAVAILABLE"),
    ("another-customer", "SYSTEM_REPOSITORY_MISMATCH"),
])
def test_storage_gitops_rejects_an_unapproved_request_before_contacting_github(case, error):
    cluster, repo, settings, _, service = storage_enrollment_case()
    repo.system_repository_access.return_value = {"customer_id": "CUS-other"}
    if case != "unprovisioned":
        cluster["configuration"]["ebsCsi"] = settings
    github = MagicMock()
    with pytest.raises(ApiError) as caught:
        service.prepare_storage_gitops(
            cluster, {"version": 2 if case == "stale-version" else 1}, github
        )
    assert caught.value.code == error
    github.prepare_storage_review.assert_not_called()
    repo.save.assert_not_called()


@pytest.mark.parametrize("success", [True, False])
def test_storage_completion_preserves_cluster_outputs_and_connector(monkeypatch, success):
    from contextlib import nullcontext
    from io import BytesIO
    import json

    from navigan.modules.cluster_management import status_handler

    cluster, _, settings, _, _ = storage_enrollment_case()
    cluster["status"] = "APPLYING"
    cluster["outputs"] = {"cluster_endpoint": {"value": "existing"}}
    cluster["workflow"] = {
        "currentExecution": {"mode": "storage-apply"},
        "ebsCsiEnrollment": {"status": "APPLYING", "configuration": settings, "applyAttempted": True},
    }
    cluster["execution_artifact_prefix"] = "executions/fixture"
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = cluster
    monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))
    s3 = MagicMock()
    s3.get_object.return_value = {
        "Body": BytesIO(json.dumps({"mode": "storage-apply", "success": success}).encode()),
    }
    monkeypatch.setattr(status_handler, "s3", s3)
    monkeypatch.setenv("TERRAFORM_ARTIFACT_BUCKET", "fixture-bucket")
    installer = MagicMock()
    monkeypatch.setattr(status_handler, "ConnectorInstaller", installer)

    result = status_handler.lambda_handler({
        "detail": {"build-id": "fixture:build", "build-status": "SUCCEEDED"},
    }, None)

    assert result["status"] == "ACTIVE"
    _, args = db.execute.call_args_list[1].args
    assert json.loads(args[3]) == cluster["outputs"]
    workflow, configuration = json.loads(args[4]), json.loads(args[5])
    assert workflow["ebsCsiEnrollment"]["status"] == ("COMPLETE" if success else "FAILED")
    assert configuration.get("ebsCsi") == (settings if success else None)
    assert args[-2] == ("1.1.0" if success else "1.0.0")
    installer.assert_not_called()


@pytest.mark.parametrize("code,expected", [
    ("CONNECTOR_ROLE_ACCESS_DENIED", "CONNECTOR_ROLE_ACCESS_DENIED"),
    ("CONNECTOR_INSTALLER_CAPACITY_EXCEEDED", "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED"),
    ("UNRECOGNIZED", "ApiError"),
])
def test_apply_callback_records_only_safe_bootstrap_failure_codes(monkeypatch, code, expected):
    from io import BytesIO
    from navigan.modules.cluster_management import status_handler

    cluster = row("APPLYING")
    cluster["workflow"] = {"currentExecution": {"mode": "apply"}}
    cluster["execution_artifact_prefix"] = "executions/fixture"
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = cluster
    monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": BytesIO(b'{"success":true,"mode":"apply"}')}
    monkeypatch.setattr(status_handler, "s3", s3)
    monkeypatch.setenv("TERRAFORM_ARTIFACT_BUCKET", "fixture-bucket")
    repo = MagicMock()
    repo.return_value.request_connector_install.side_effect = ApiError(409, code, "private-detail")
    monkeypatch.setattr(status_handler, "Repository", repo)
    monkeypatch.setattr(status_handler, "ConnectorInstaller", MagicMock())
    result = status_handler.lambda_handler({
        "detail": {"build-id": "fixture:build", "build-status": "SUCCEEDED"},
    }, None)
    assert result["status"] == "BOOTSTRAP_FAILED"
    assert any(expected in call.args[1] for call in db.execute.call_args_list)
    assert "private-detail" not in str(db.execute.call_args_list)


@pytest.mark.parametrize("state,version,replay,customer,expected", [
    ("BOOTSTRAPPING", 1, None, "CUS-test", 409),
    ("BOOTSTRAP_FAILED", 2, None, "CUS-test", 409),
    ("BOOTSTRAP_FAILED", 1, None, "CUS-test", 202),
    ("BOOTSTRAPPING", 2, {"status": 202, "body": {"executionId": "existing"}}, "CUS-test", 202),
    ("BOOTSTRAP_FAILED", 1, {"status": 202, "body": {}}, "OTHER", 403),
])
def test_manual_bootstrap_lock_and_replay(monkeypatch, state, version, replay, customer, expected):
    repo, cache, evaluator = MagicMock(), MagicMock(), MagicMock()
    repo.get.return_value = {**row(state), "version": version}
    repo.request_connector_install.return_value = {"executionId": "new"}
    cache.idempotency_get.return_value = replay
    evaluator.evaluate.return_value = EffectiveAccess(
        "actor", "Actor", 1, frozenset({"cluster.access.manage"}), (Scope("CUSTOMER", customer),)
    )
    monkeypatch.setattr(cluster_handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(cluster_handler, "Repository", lambda *_: repo)
    monkeypatch.setattr(cluster_handler, "CustomerRepository", lambda *_: cache)
    monkeypatch.setattr(cluster_handler, "AccessEvaluator", lambda _: evaluator)
    monkeypatch.setattr(cluster_handler, "ConnectorInstaller", MagicMock())
    event = {
        "rawPath": "/api/v1/clusters/CLU-test/connector/install",
        "headers": {"Content-Type": "application/json", "Idempotency-Key": "retry-1"},
        "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": {
            "sub": "actor", "roles": ["PLATFORM_ARCHITECT"], "customer_ids": ["CUS-test"],
        }}}},
        "body": json.dumps({"version": 1, "reason": "Retry after access was verified"}),
    }
    result = cluster_handler.lambda_handler(event, None)
    assert result["statusCode"] == expected
    repo.get.assert_called_once_with("CLU-test", lock=True)
    if expected == 202 and replay is None:
        repo.request_connector_install.assert_called_once()
    else:
        repo.request_connector_install.assert_not_called()
    if expected == 403:
        cache.idempotency_get.assert_not_called()
    if expected == 202 and replay:
        assert result["headers"]["Idempotency-Replayed"] == "true"


def test_apply_callback_retains_unverified_fargate_attempt(monkeypatch):
    from io import BytesIO
    from navigan.modules.cluster_management import status_handler

    cluster = row("APPLYING")
    cluster["workflow"] = {"currentExecution": {"mode": "apply"}}
    cluster["execution_artifact_prefix"] = "executions/fixture"
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = cluster
    monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": BytesIO(b'{"success":true,"mode":"apply"}')}
    monkeypatch.setattr(status_handler, "s3", s3)
    monkeypatch.setenv("TERRAFORM_ARTIFACT_BUCKET", "fixture-bucket")
    repo = MagicMock()
    repo.return_value.request_connector_install.return_value = {
        "connectorId": "KCC-current", "executionId": None,
        "status": "REQUESTED", "failureCode": "BOOTSTRAP_EXECUTOR_START_UNVERIFIED",
        "systemRepositoryCommit": "reviewed-commit",
    }
    monkeypatch.setattr(status_handler, "Repository", repo)
    monkeypatch.setattr(status_handler, "ConnectorInstaller", MagicMock())
    result = status_handler.lambda_handler({
        "detail": {"build-id": "fixture:build", "build-status": "SUCCEEDED"},
    }, None)
    assert result["status"] == "BOOTSTRAPPING"
    workflows = [json.loads(call.args[1][0]) for call in db.execute.call_args_list
                 if "SET workflow=%s::jsonb,updated_at" in call.args[0]]
    assert workflows[-1]["platformBootstrap"]["status"] == "START_UNVERIFIED"
    assert workflows[-1]["platformBootstrap"]["executionId"] is None
    assert workflows[-1]["platformBootstrap"]["systemRepositoryCommit"] == "reviewed-commit"
