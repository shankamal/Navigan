"""Read-only AWS EKS control-plane target discovery.

EKS DescribeCluster is intentionally not represented as proof of Kubernetes
API access, storage class support, node capacity or workload compatibility.
"""
import base64
import binascii
import re
import ssl
from datetime import datetime, timezone

import boto3
from botocore.config import Config


def _describe_eks_cluster(name, region, client):
    if not name or not region:
        raise ValueError("A registered EKS cluster name and region are required")
    eks = client or boto3.client(
        "eks", region_name=region,
        config=Config(connect_timeout=3, read_timeout=7, retries={"max_attempts": 1}),
    )
    cluster = eks.describe_cluster(name=name)["cluster"]
    if cluster.get("name") != name:
        raise ValueError("Unexpected EKS cluster identity")
    return cluster


def discover_eks_control_plane(*, name, region, client=None):
    cluster = _describe_eks_cluster(name, region, client)
    return {
        "provider": "AWS",
        "platform": "EKS",
        "clusterName": name,
        "region": region,
        "arn": cluster.get("arn"),
        "kubernetesVersion": cluster.get("version"),
        "clusterStatus": cluster.get("status"),
        "endpointAccess": {
            "public": bool(cluster.get("resourcesVpcConfig", {}).get("endpointPublicAccess")),
            "private": bool(cluster.get("resourcesVpcConfig", {}).get("endpointPrivateAccess")),
        },
        "observedAt": datetime.now(timezone.utc).isoformat(),
        "evidenceLevel": "CONTROL_PLANE_ONLY",
        "coverageComplete": False,
        "unverified": [
            "Kubernetes API authorization", "Node allocatable capacity",
            "StorageClass and CSI compatibility", "Ingress and networking",
            "Workload identity", "Container registry pull access",
            "Admission policies and required operators",
        ],
    }


def resolve_private_eks_target(*, registered_arn, region, client=None, private_only=False):
    """Resolve TLS settings from EKS using a server-owned target registration."""
    match = re.fullmatch(
        r"arn:[a-z0-9-]+:eks:([a-z0-9-]+):[0-9]{12}:cluster/([A-Za-z0-9][A-Za-z0-9_-]{0,99})",
        registered_arn or "",
    )
    if match is None or match[1] != region:
        raise ValueError("EKS_TARGET_REGISTRATION_INVALID")

    cluster = _describe_eks_cluster(match[2], region, client)
    if cluster.get("arn") != registered_arn:
        raise ValueError("EKS_TARGET_IDENTITY_MISMATCH")
    if cluster.get("status") != "ACTIVE":
        raise ValueError("EKS_TARGET_NOT_ACTIVE")
    vpc = cluster.get("resourcesVpcConfig") or {}
    if private_only and vpc.get("endpointPublicAccess") is not False:
        raise ValueError("EKS_PRIVATE_ONLY_REQUIRED")
    if vpc.get("endpointPrivateAccess") is not True:
        raise ValueError("EKS_PRIVATE_ENDPOINT_UNAVAILABLE")

    endpoint = cluster.get("endpoint")
    if not isinstance(endpoint, str) or not re.fullmatch(
        r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z][a-z0-9-]{0,62}",
        endpoint,
        flags=re.IGNORECASE,
    ):
        raise ValueError("EKS_TARGET_ENDPOINT_INVALID")

    encoded_ca = (cluster.get("certificateAuthority") or {}).get("data")
    try:
        if not isinstance(encoded_ca, str) or not 0 < len(encoded_ca) <= 65536:
            raise ValueError
        ca = base64.b64decode(encoded_ca, validate=True).decode("ascii")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_verify_locations(cadata=ca)
    except (binascii.Error, ValueError, ssl.SSLError):
        raise ValueError("EKS_TARGET_CA_INVALID") from None

    return endpoint, tls
