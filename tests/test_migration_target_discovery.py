import base64
import ssl
from unittest.mock import Mock

import pytest
from navigan.modules.migration_management.target_discovery import discover_eks_control_plane, resolve_private_eks_target


def test_eks_discovery_reads_control_plane_only():
    eks = Mock()
    eks.describe_cluster.return_value = {"cluster": {
        "name": "demo-eks", "version": "1.30", "status": "ACTIVE",
        "arn": "arn:aws:eks:ap-south-1:111111111111:cluster/demo-eks",
        "resourcesVpcConfig": {"endpointPublicAccess": False, "endpointPrivateAccess": True},
    }}
    result = discover_eks_control_plane(name="demo-eks", region="ap-south-1", client=eks)
    eks.describe_cluster.assert_called_once_with(name="demo-eks")
    assert result["clusterStatus"] == "ACTIVE"
    assert result["evidenceLevel"] == "CONTROL_PLANE_ONLY"
    assert result["coverageComplete"] is False
    assert "StorageClass and CSI compatibility" in result["unverified"]


def test_eks_discovery_rejects_unexpected_cluster():
    eks = Mock()
    eks.describe_cluster.return_value = {"cluster": {"name": "other"}}
    with pytest.raises(ValueError):
        discover_eks_control_plane(name="demo-eks", region="ap-south-1", client=eks)


ARN = "arn:aws:eks:ap-south-1:111111111111:cluster/demo-eks"


def private_eks():
    eks = Mock()
    cluster = {
        "arn": ARN,
        "name": "demo-eks",
        "status": "ACTIVE",
        "endpoint": "https://demo.ap-south-1.eks.amazonaws.com",
        "resourcesVpcConfig": {"endpointPrivateAccess": True},
        "certificateAuthority": {"data": base64.b64encode(b"test CA").decode()},
    }
    eks.describe_cluster.return_value = {"cluster": cluster}
    return eks, cluster


def test_private_target_loads_eks_ca_into_client_tls_context(monkeypatch):
    eks, cluster = private_eks()
    tls = Mock()
    context = Mock(return_value=tls)
    monkeypatch.setattr(ssl, "SSLContext", context)

    assert resolve_private_eks_target(registered_arn=ARN, region="ap-south-1", client=eks) == (
        cluster["endpoint"], tls,
    )
    context.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations.assert_called_once_with(cadata="test CA")


@pytest.mark.parametrize(("field", "value", "error"), [
    ("arn", ARN.replace("111111111111", "222222222222"), "EKS_TARGET_IDENTITY_MISMATCH"),
    ("status", "UPDATING", "EKS_TARGET_NOT_ACTIVE"),
    ("resourcesVpcConfig", {"endpointPrivateAccess": False}, "EKS_PRIVATE_ENDPOINT_UNAVAILABLE"),
    ("endpoint", "https://user@demo.example", "EKS_TARGET_ENDPOINT_INVALID"),
    ("certificateAuthority", {"data": "invalid-ca"}, "EKS_TARGET_CA_INVALID"),
])
def test_private_target_rejects_untrusted_cluster_details(field, value, error):
    eks, cluster = private_eks()
    cluster[field] = value
    with pytest.raises(ValueError, match=error):
        resolve_private_eks_target(registered_arn=ARN, region="ap-south-1", client=eks)


def test_private_target_rejects_wrong_region_before_aws_lookup():
    eks, _ = private_eks()
    with pytest.raises(ValueError, match="EKS_TARGET_REGISTRATION_INVALID"):
        resolve_private_eks_target(registered_arn=ARN, region="us-east-1", client=eks)
    eks.describe_cluster.assert_not_called()
