import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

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
