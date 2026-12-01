from unittest.mock import Mock

import pytest

from navigan.modules.migration_management import validation_eks_transport as transport
from navigan.modules.migration_management.validation_core import CheckError


@pytest.fixture
def worker(monkeypatch):
    tls = Mock()
    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection.getresponse.return_value.read.return_value = b'{"kind":"Deployment"}'
    monkeypatch.setattr(
        transport, "resolve_private_eks_target", lambda **_: ("https://cluster.example", tls),
    )
    connect = Mock(return_value=connection)
    monkeypatch.setattr(transport, "HTTPSConnection", connect)
    token = Mock(return_value="k8s-aws-v1.fixture")
    client = transport.EksValidationTransport(
        registered_arn="fixture", region="ap-south-1", namespaces=["apps"], token_provider=token,
    )
    return client, token, connect, connection, tls


def test_sends_strict_dry_run_to_resolved_tls_endpoint(worker):
    client, token, connect, connection, tls = worker
    document = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"namespace": "apps", "name": "demo"},
    }
    result = client.request(
        "POST", "/apis/apps/v1/namespaces/apps/deployments",
        body=document, query=transport.DRY_RUN,
    )
    assert result == {"kind": "Deployment"}
    token.assert_called_once_with()
    connect.assert_called_once_with("cluster.example", timeout=8, context=tls)
    assert connection.request.call_args.args[1].endswith("?dryRun=All&fieldValidation=Strict")
    connection.close.assert_called_once_with()


def test_denies_unscoped_reads_and_non_dry_run_writes_before_token(worker):
    client, token, connect, _, _ = worker
    with pytest.raises(CheckError, match="EKS_VALIDATION_REQUEST_DENIED"):
        client.request("GET", "/api/v1/namespaces/other/resourcequotas", body=None, query={})
    with pytest.raises(CheckError, match="EKS_VALIDATION_REQUEST_DENIED"):
        client.request("POST", "/api/v1/namespaces/apps/services", body={}, query={})
    token.assert_not_called()
    connect.assert_not_called()
