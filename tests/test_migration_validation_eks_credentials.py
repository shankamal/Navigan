import base64
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.credentials import Credentials

from navigan.modules.migration_management.validation_core import CheckError
from navigan.modules.migration_management.validation_eks_credentials import EksTokenProvider


ROLE = "arn:aws:iam::111111111111:role/navigan/validation-worker"


def worker_session():
    session = Mock()
    sts = session.client.return_value
    sts.meta.endpoint_url = "https://sts.ap-south-1.amazonaws.com"
    sts.get_caller_identity.return_value = {
        "Account": "111111111111",
        "Arn": "arn:aws:sts::111111111111:assumed-role/validation-worker/worker-session",
    }
    return session


def test_signs_regional_sts_request_for_cluster_using_worker_credentials():
    session = worker_session()
    session.get_credentials.return_value = Credentials(
        "fixture-access-key", "fixture-secret", "fixture-session-token",
    )
    provider = EksTokenProvider(
        session=session, cluster_name="demo-eks", region="ap-south-1", expected_role_arn=ROLE,
    )

    token = provider()

    prefix, encoded = token.split(".", 1)
    target = urlsplit(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode())
    query = parse_qs(target.query)
    assert prefix == "k8s-aws-v1"
    assert target.scheme == "https" and target.hostname == "sts.ap-south-1.amazonaws.com"
    assert query["Action"] == ["GetCallerIdentity"]
    assert query["X-Amz-Expires"] == ["60"]
    assert query["X-Amz-SignedHeaders"] == ["host;x-k8s-aws-id"]
    assert query["X-Amz-Security-Token"] == ["fixture-session-token"]
    assert query["X-Amz-Signature"]
    session.get_credentials.assert_called_once_with()


def test_fails_when_worker_credentials_are_unavailable():
    session = worker_session()
    session.get_credentials.return_value = None
    provider = EksTokenProvider(
        session=session, cluster_name="demo-eks", region="ap-south-1", expected_role_arn=ROLE,
    )

    with pytest.raises(CheckError, match="EKS_VALIDATION_CREDENTIALS_UNAVAILABLE"):
        provider()


def test_rejects_other_worker_identity_before_signing():
    session = worker_session()
    session.client.return_value.get_caller_identity.return_value["Arn"] = (
        "arn:aws:sts::111111111111:assumed-role/another-role/worker-session"
    )
    provider = EksTokenProvider(
        session=session, cluster_name="demo-eks", region="ap-south-1", expected_role_arn=ROLE,
    )

    with pytest.raises(CheckError, match="EKS_VALIDATION_ROLE_MISMATCH"):
        provider()
    session.get_credentials.assert_not_called()
