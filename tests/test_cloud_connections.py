import json
import uuid
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from botocore.session import get_session
from botocore.validate import validate_parameters

from navigan.modules.environment_management.cloud_connections import CloudConnections, public
from navigan.modules.environment_management.models import CreateCloudConnection, RegisteredAwsDiscoveryRequest
from navigan.shared.errors import ApiError

CUSTOMER = "CUS-test"
ACCOUNT = "123456789012"
CONNECTION = "CAC-" + "a" * 32
ROLE = f"arn:aws:iam::{ACCOUNT}:role/NaviganDiscoveryRole"
SECRET = f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:navigan/discovery/{CUSTOMER}/{CONNECTION}-Abc123"


def row(status="VERIFIED"):
    return {
        "connection_id": CONNECTION, "customer_id": CUSTOMER, "account_id": ACCOUNT,
        "discovery_role_arn": ROLE, "external_id_secret_arn": SECRET,
        "default_region": "ap-south-1", "status": status, "verified_at": "date" if status == "VERIFIED" else None,
    }


def fixture():
    repo = MagicMock()
    aws = MagicMock()
    aws.client.return_value.get_secret_value.return_value = {"SecretString": "private-discovery-id"}
    return CloudConnections(repo, aws=aws), repo, aws


def test_registered_discovery_resolves_only_scoped_reference_and_no_external_id_in_public():
    service, repo, aws = fixture()
    repo.db.execute.return_value.fetchone.return_value = row()
    body = {"customerId": CUSTOMER, "connectionId": CONNECTION, "regions": ["eu-west-1"]}
    resolved = service.discovery_input(body)
    repo.principal.require.assert_called_once_with("CLOUD_ENGINEER")
    repo.validate_parent.assert_called_once_with(CUSTOMER, "AWS", active=True)
    assert repo.db.execute.call_args.args[1] == [CUSTOMER, CONNECTION]
    assert resolved == {"customerId": CUSTOMER, "accountId": ACCOUNT, "roleArn": ROLE,
                        "externalId": "private-discovery-id", "regions": ["eu-west-1"]}
    assert "private-discovery-id" not in json.dumps(public(row()))
    assert SECRET not in json.dumps(public(row()))
    aws.client.return_value.get_secret_value.assert_called_once_with(SecretId=SECRET)


@pytest.mark.parametrize("found,status", [(False, 404), (True, 409)])
def test_pending_or_foreign_reference_cannot_read_secret(found, status):
    service, repo, aws = fixture()
    repo.db.execute.return_value.fetchone.return_value = row("PENDING") if found else None
    with pytest.raises(ApiError) as exc:
        service.discovery_input({"customerId": CUSTOMER, "connectionId": CONNECTION, "regions": ["ap-south-1"]})
    assert exc.value.status == status
    aws.client.assert_not_called()


def test_customer_scope_guard_precedes_secret_access():
    service, repo, aws = fixture()
    repo.validate_parent.side_effect = ApiError(404, "CUSTOMER_NOT_FOUND", "Not found")
    with pytest.raises(ApiError):
        service.list("CUS-other")
    repo.db.execute.assert_not_called()
    aws.client.assert_not_called()


def test_sts_checks_exact_role_account_and_session():
    service, _, aws = fixture()
    credentials = {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    def assume(**kwargs):
        if kwargs.get("ExternalId") != "fixture":
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return credentials
    aws.client.return_value.assume_role.side_effect = assume
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/NaviganDiscoveryRole/navigan-{CUSTOMER}"
    }
    body = {"customerId": CUSTOMER, "accountId": ACCOUNT, "roleArn": ROLE, "externalId": "fixture"}
    service._verify(body)
    kwargs = aws.client.return_value.assume_role.call_args_list[0].kwargs
    assert kwargs["DurationSeconds"] == 900 and kwargs["RoleArn"] == ROLE
    assert aws.client.return_value.assume_role.call_count == 3
    aws.Session.return_value.client.return_value.get_caller_identity.return_value["Account"] = "999999999999"
    with pytest.raises(ApiError) as exc:
        service._verify(body)
    assert exc.value.status == 422


def test_creation_generates_private_id_and_resume_does_not_overwrite(monkeypatch):
    monkeypatch.setenv("NAVIGAN_DISCOVERY_PRINCIPAL_ARN", "arn:aws:iam::111111111111:role/discovery")
    service, repo, aws = fixture()
    repo.db.execute.return_value.fetchone.side_effect = [None, None, row("PENDING")]
    aws.client.return_value.create_secret.return_value = {"ARN": SECRET}
    body = {"customerId": CUSTOMER, "accountId": ACCOUNT, "region": "ap-south-1", "mode": "GUIDED"}
    result = service.create(body)
    kwargs = aws.client.return_value.create_secret.call_args.kwargs
    assert kwargs["SecretString"] == result["setup"]["discoveryExternalId"]
    assert len(kwargs["SecretString"]) >= 48
    assert kwargs["Name"].startswith(f"navigan/discovery/{CUSTOMER}/CAC-")
    assert kwargs["SecretString"] not in str(repo.db.execute.call_args.args[1])
    repo.db.execute.return_value.fetchone.side_effect = [row("PENDING"), None]
    service.create(body)
    aws.client.return_value.create_secret.assert_called_once()


def test_secret_binding_and_input_model_fail_closed():
    service, _, aws = fixture()
    with pytest.raises(ApiError):
        service._external_id({**row(), "external_id_secret_arn": SECRET.replace(CUSTOMER, "CUS-other")})
    aws.client.assert_not_called()
    with pytest.raises(Exception):
        RegisteredAwsDiscoveryRequest.model_validate({
            "customerId": CUSTOMER, "connectionId": CONNECTION, "regions": ["ap-south-1"], "externalId": "override"
        })
    with pytest.raises(Exception):
        CreateCloudConnection.model_validate({"customerId": CUSTOMER, "accountId": ACCOUNT,
            "region": "ap-south-1", "mode": "GUIDED", "externalId": "client-generated"})
    with pytest.raises(Exception):
        CreateCloudConnection.model_validate({"customerId": CUSTOMER, "accountId": ACCOUNT,
            "region": "ap-south-1", "mode": "ADOPT"})


def test_external_id_mandatory_for_new_connection():
    service, _, aws = fixture()
    aws.client.return_value.assume_role.return_value = {"Credentials": {
        "AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/NaviganDiscoveryRole/navigan-{CUSTOMER}"
    }
    with pytest.raises(ApiError) as exc:
        service._verify({"customerId": CUSTOMER, "accountId": ACCOUNT, "roleArn": ROLE, "externalId": "fixture"})
    assert exc.value.code == "CLOUD_CONNECTION_EXTERNAL_ID_NOT_ENFORCED"


def test_legacy_candidates_are_scoped_deduplicated_and_never_verified():
    service, repo, aws = fixture()
    repo.principal.roles = ["CLOUD_ENGINEER"]
    repo.db.execute.side_effect = [
        MagicMock(**{"fetchall.return_value": [row()]}),
        MagicMock(**{"fetchall.return_value": [
            {"account_id": ACCOUNT, "region": "ap-south-1", "environment_id": "ENV-known"},
            {"account_id": "222222222222", "region": "ap-south-1", "environment_id": "ENV-a"},
            {"account_id": "222222222222", "region": "eu-west-1", "environment_id": "ENV-b"},
            {"account_id": "bad", "region": "ap-south-1", "environment_id": "ENV-invalid"},
            {"account_id": "333333333333", "region": None, "environment_id": "ENV-no-region"},
        ]}),
    ]
    result = service.list(CUSTOMER)
    assert result["items"] == [public(row())]
    assert result["legacyCandidates"] == [{
        "customerId": CUSTOMER, "accountId": "222222222222", "cloudProvider": "AWS",
        "defaultRegion": "ap-south-1", "regions": ["ap-south-1", "eu-west-1"],
        "environmentCount": 2,
    }]
    assert repo.db.execute.call_args_list[1].args[1] == [CUSTOMER]
    query = repo.db.execute.call_args_list[1].args[0]
    assert "v.version=e.approved_version" in query
    assert "e.customer_id=%s" in query
    assert "e.approved_status IN ('ACTIVE','SUSPENDED')" in query
    aws.client.assert_not_called()


ADOPT_BODY = {
    "customerId": CUSTOMER, "accountId": ACCOUNT, "region": "ap-south-1",
    "mode": "ADOPT", "externalId": "original-authorized-fixture",
}
ADOPTED_SECRET = SECRET.replace("-Abc123", "/adoption-" + "b" * 32 + "-Abc123")


def pending_adoption(monkeypatch, *, conflict=False, offboarding=False, updated=True):
    import uuid

    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(hex="b" * 32))
    service, repo, aws = fixture()
    client = aws.client.return_value
    adopted = {**row(), "external_id_secret_arn": ADOPTED_SECRET}
    repo.db.execute.return_value.fetchone.side_effect = [
        row("PENDING"), {"blocked": True} if offboarding else None,
        {"conflict": True} if conflict else None, adopted if updated else None,
    ]

    def assume(**kwargs):
        if kwargs.get("ExternalId") != ADOPT_BODY["externalId"]:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}

    client.assume_role.side_effect = assume
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/NaviganDiscoveryRole/navigan-{CUSTOMER}"
    }
    aws.Session.return_value.client.return_value.get_account_plan_state.return_value = {
        "accountId": ACCOUNT, "accountPlanType": "PAID", "accountPlanStatus": "ACTIVE"
    }
    client.create_secret.return_value = {"ARN": ADOPTED_SECRET}
    return service, repo, aws, adopted


def test_pending_adoption_reuses_connection_and_verified_secret(monkeypatch):
    service, repo, aws, adopted = pending_adoption(monkeypatch)
    client = aws.client.return_value
    result = service.create(ADOPT_BODY)
    assert result == public({**adopted, "account_plan": result["accountPlan"]})
    assert result["accountPlan"]["type"] == "PAID"
    assert result["accountPlan"]["status"] == "ACTIVE"
    assert result["connectionId"] == CONNECTION
    assert "setup" not in result and ADOPT_BODY["externalId"] not in json.dumps(result)
    assert ADOPTED_SECRET not in json.dumps(result)
    assert client.assume_role.call_count == 3
    assert client.assume_role.call_args_list[0].kwargs["RoleArn"] == ROLE
    kwargs = client.create_secret.call_args.kwargs
    assert kwargs["Name"] == f"navigan/discovery/{CUSTOMER}/{CONNECTION}/adoption-" + "b" * 32
    assert kwargs["SecretString"] == ADOPT_BODY["externalId"]
    assert kwargs["Tags"] == [{"Key": "CustomerId", "Value": CUSTOMER}, {"Key": "ConnectionId", "Value": CONNECTION}]
    client.create_secret.assert_called_once()
    client.get_secret_value.assert_not_called()
    client.put_secret_value.assert_not_called()
    client.delete_secret.assert_not_called()
    statements = repo.db.execute.call_args_list
    updates = [c.args for c in statements if c.args[0].startswith("UPDATE ")]
    assert len(updates) == 1
    assert "status='PENDING'" in updates[0][0] and "external_id_secret_arn=%s RETURNING" in updates[0][0]
    assert updates[0][1] == [ADOPTED_SECRET, CUSTOMER, CONNECTION, SECRET]
    assert statements[-1].args[1][1:3] == [CONNECTION, "ADOPT_PENDING"]
    assert json.loads(statements[-1].args[1][-1]) == {"status": "VERIFIED", "previousStatus": "PENDING", "accountPlan": result["accountPlan"]}
    assert ADOPT_BODY["externalId"] not in str(statements)

    repo.db.execute.return_value.fetchone.side_effect = None
    repo.db.execute.return_value.fetchone.return_value = {**adopted, "account_plan": result["accountPlan"]}
    client.get_secret_value.return_value = {"SecretString": ADOPT_BODY["externalId"]}
    resolved = service.discovery_input({"customerId": CUSTOMER, "connectionId": CONNECTION, "regions": ["eu-west-1"]})
    assert resolved["externalId"] == ADOPT_BODY["externalId"] and resolved["roleArn"] == ROLE
    client.get_secret_value.assert_called_once_with(SecretId=ADOPTED_SECRET)
    assert service.create(ADOPT_BODY) == result
    client.create_secret.assert_called_once()


@pytest.mark.parametrize("case,code", [
    ("wrong-id", "CLOUD_CONNECTION_NOT_AUTHORIZED"),
    ("wrong-account", "AWS_ACCOUNT_MISMATCH"),
    ("no-id-enforcement", "CLOUD_CONNECTION_EXTERNAL_ID_NOT_ENFORCED"),
    ("conflict", "CLOUD_CONNECTION_CONFLICT"),
    ("offboarding", "CLOUD_ACCOUNT_OFFBOARDING"),
    ("not-authorized", "CUSTOMER_NOT_FOUND"),
])
def test_pending_adoption_denied_before_secret_creation(monkeypatch, case, code):
    service, repo, aws, _ = pending_adoption(monkeypatch, conflict=case == "conflict", offboarding=case == "offboarding")
    body = dict(ADOPT_BODY)
    if case == "wrong-id":
        body["externalId"] = "invalid-fixture"
    elif case == "wrong-account":
        aws.Session.return_value.client.return_value.get_caller_identity.return_value["Account"] = "999999999999"
    elif case == "no-id-enforcement":
        client = aws.client.return_value
        client.assume_role.side_effect = None
        client.assume_role.return_value = {"Credentials": {"AccessKeyId": "fixture", "SecretAccessKey": "fixture", "SessionToken": "fixture"}}
    elif case == "not-authorized":
        repo.validate_parent.side_effect = ApiError(404, "CUSTOMER_NOT_FOUND", "Not found")
    with pytest.raises(ApiError) as exc:
        service.create(body)
    assert exc.value.code == code
    aws.client.return_value.create_secret.assert_not_called()
    assert not any(c.args[0].startswith("UPDATE ") for c in repo.db.execute.call_args_list)


@pytest.mark.parametrize("case,code", [
    ("storage-error", "CLOUD_CONNECTION_STORAGE_UNAVAILABLE"),
    ("wrong-secret-binding", "CLOUD_CONNECTION_STORAGE_UNAVAILABLE"),
    ("changed-row", "CONCURRENT_UPDATE"),
])
def test_pending_adoption_fails_closed_on_storage_or_concurrent_update(monkeypatch, case, code):
    service, repo, aws, _ = pending_adoption(monkeypatch, updated=case != "changed-row")
    client = aws.client.return_value
    if case == "storage-error":
        client.create_secret.side_effect = RuntimeError("fixture denied")
    elif case == "wrong-secret-binding":
        client.create_secret.return_value = {"ARN": SECRET}
    with pytest.raises(ApiError) as exc:
        service.create(ADOPT_BODY)
    assert exc.value.code == code
    assert not any("INSERT INTO environment_management.cloud_connection_history" in c.args[0]
                   for c in repo.db.execute.call_args_list)
    client.put_secret_value.assert_not_called()
    client.delete_secret.assert_not_called()


@pytest.mark.parametrize("arn", [
    ADOPTED_SECRET.replace(CUSTOMER, "CUS-other"),
    ADOPTED_SECRET.replace(CONNECTION, "CAC-" + "c" * 32),
    ADOPTED_SECRET.replace("/adoption-", "/unrelated-"),
    ADOPTED_SECRET.replace("/adoption-", "/nested/adoption-"),
])
def test_adopted_secret_binding_rejects_unrelated_references(arn):
    service, _, aws = fixture()
    with pytest.raises(ApiError) as exc:
        service._external_id({**row(), "external_id_secret_arn": arn})
    assert exc.value.code == "CLOUD_CONNECTION_SECRET_UNAVAILABLE"
    aws.client.assert_not_called()


def historical_row():
    return {**row("OFFBOARDED"), "offboarding": {"completedAt": "2026-12-29T12:00:00Z",
            "completedBy": "architect", "revocationEvidence": "handover", "discoveryAssumption": "DENIED"}}


@pytest.mark.parametrize("previous_access", ["allowed", "denied", "unreachable"])
def test_reonboarding_checks_old_discovery_grant_without_leaking_credentials(previous_access):
    service, _, aws = fixture()
    client = aws.client.return_value
    if previous_access == "denied":
        client.assume_role.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")
        service._deny_previous_discovery([historical_row()])
    else:
        if previous_access == "unreachable":
            client.assume_role.side_effect = RuntimeError("private transport details")
        with pytest.raises(ApiError) as exc:
            service._deny_previous_discovery([historical_row()])
        assert exc.value.code == ("REONBOARDING_PREVIOUS_ACCESS_ACTIVE" if previous_access == "allowed"
                                  else "REONBOARDING_REVOCATION_UNVERIFIED")
        assert "private" not in str(exc.value)
    assert client.assume_role.call_args.kwargs["ExternalId"] == "private-discovery-id"
    assert client.assume_role.call_args.kwargs["RoleArn"] == ROLE


def test_stale_pending_grant_needs_new_authorization_before_verify():
    service, repo, aws = fixture()
    repo.db.execute.return_value.fetchone.side_effect = [row("PENDING"), None]
    repo.db.execute.return_value.fetchall.return_value = [historical_row()]
    with pytest.raises(ApiError) as exc:
        service.verify(CUSTOMER, CONNECTION)
    assert exc.value.code == "REONBOARDING_GUIDED_REQUIRED"
    aws.client.assert_not_called()


def test_reonboarding_rejects_adoption_and_incomplete_handover():
    service, repo, aws = fixture()
    repo.db.execute.return_value.fetchone.side_effect = [None, None]
    repo.db.execute.return_value.fetchall.return_value = [historical_row()]
    with pytest.raises(ApiError) as exc:
        service.create(ADOPT_BODY)
    assert exc.value.code == "REONBOARDING_GUIDED_REQUIRED"
    aws.client.assert_not_called()
    repo.db.execute.return_value.fetchone.side_effect = [None, None]
    repo.db.execute.return_value.fetchall.return_value = [{**historical_row(), "offboarding": {}}]
    with pytest.raises(ApiError) as exc:
        service.create({**ADOPT_BODY, "mode": "GUIDED", "externalId": None})
    assert exc.value.code == "REONBOARDING_HANDOVER_UNVERIFIED"
    aws.client.assert_not_called()


@pytest.mark.parametrize("previously_offboarded", [False, True])
def test_guided_registration_validates_sdk_secret_request(monkeypatch, previously_offboarded):
    """Exercise the real botocore input model, without any AWS calls."""
    monkeypatch.setenv("NAVIGAN_DISCOVERY_PRINCIPAL_ARN", "arn:aws:iam::111111111111:role/discovery")
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID("b" * 32))
    service, repo, aws = fixture()
    customer = "CUS-new"
    connection = "CAC-" + "b" * 32
    name = f"navigan/discovery/{customer}/{connection}"
    arn = f"arn:aws:secretsmanager:ap-south-1:111111111111:secret:{name}-Abc123"
    previous = CONNECTION if previously_offboarded else None
    registered = {**row("PENDING"), "customer_id": customer, "connection_id": connection,
                  "external_id_secret_arn": arn, "reconnect_after": previous}
    repo.db.execute.return_value.fetchone.side_effect = (
        [None, None, None, registered] if previously_offboarded else [None, None, registered]
    )
    repo.db.execute.return_value.fetchall.return_value = [historical_row()] if previously_offboarded else []
    client = aws.client.return_value
    shape = get_session().get_service_model("secretsmanager").operation_model("CreateSecret").input_shape

    def create_secret(**kwargs):
        validate_parameters(kwargs, shape)
        return {"ARN": arn}

    client.create_secret.side_effect = create_secret
    result = service.create({"customerId": customer, "accountId": ACCOUNT, "region": "ap-south-1", "mode": "GUIDED"})
    client.create_secret.assert_called_once()
    kwargs = client.create_secret.call_args.kwargs
    assert kwargs["Name"] == name
    assert kwargs["Tags"] == [{"Key": "CustomerId", "Value": customer}, {"Key": "ConnectionId", "Value": connection}]
    assert kwargs["SecretString"] == result["setup"]["discoveryExternalId"]
    assert result["connectionId"] == connection and result["customerId"] == customer
    assert result["status"] == "PENDING"
    assert result.get("reonboarding", False) is previously_offboarded
    writes = [c.args for c in repo.db.execute.call_args_list if c.args[0].startswith("INSERT ")]
    assert len(writes) == 2
    assert writes[0][1][:3] == [connection, customer, ACCOUNT]
    assert writes[0][1][-1] == previous
    assert writes[1][1][2] == ("REONBOARD_REGISTER" if previously_offboarded else "REGISTER")
    assert kwargs["SecretString"] not in str(writes)
    assert not any(c.args[0].startswith("UPDATE ") for c in repo.db.execute.call_args_list)
    client.get_secret_value.assert_not_called()
    client.assume_role.assert_not_called()
