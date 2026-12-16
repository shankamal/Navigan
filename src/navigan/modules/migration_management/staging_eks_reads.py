"""GET-only EKS staging preflight transport.

Instantiate only in a separately authorized private staging worker, using its
server-verified target registration and task identity. Never give this worker
the admission validator's identity or grant it Secret get/list permissions.
"""
import json
import re
from http.client import HTTPSConnection, HTTPException
from urllib.parse import urlsplit

from .staging_readiness import _path
from .validation_preparation import require, validate_admission_document, PreparationError


class EksStagingReadTransport:
    def __init__(self, *, scope, target_id, registered_arn, region, allowed_namespaces,
                 role_arn, session):
        from .target_discovery import resolve_private_eks_target
        from .validation_eks_credentials import EksTokenProvider

        require(scope["plan"].binding.targetClusterId == target_id
                and scope["plan"].binding.targetPlatform == "EKS"
                and set(scope["namespaces"]) <= set(allowed_namespaces),
                "STAGING_TARGET_SCOPE_MISMATCH")
        # Reconstruct exact permitted paths. No wildcard GET, list, Secret
        # retrieval, arbitrary query, POST, PATCH, or DELETE exists here.
        permitted = {_path(validate_admission_document(d)) for d in scope["documents"]}
        permitted.update(_path(key) for key in scope["claims"])
        permitted.update(f"/api/v1/namespaces/{ns}" for ns in scope["namespaces"])
        require(frozenset(permitted) == scope["paths"], "STAGING_TARGET_SCOPE_MISMATCH")
        endpoint, self.tls = resolve_private_eks_target(
            registered_arn=registered_arn, region=region, client=session.client("eks", region_name=region),
            private_only=True,
        )
        self.host = urlsplit(endpoint).hostname
        self.paths = frozenset(permitted)
        self.token_provider = EksTokenProvider(session=session, cluster_name=registered_arn.rsplit("/", 1)[-1],
                                               region=region, expected_role_arn=role_arn)

    def get(self, path):
        require(isinstance(path, str) and path in self.paths, "STAGING_TARGET_READ_DENIED")
        token = self.token_provider()
        require(isinstance(token, str) and re.fullmatch(r"k8s-aws-v1[.][A-Za-z0-9_-]+", token),
                "STAGING_TARGET_TOKEN_INVALID")
        connection = HTTPSConnection(self.host, timeout=8, context=self.tls)
        try:
            connection.request("GET", path, headers={"Accept": "application/json",
                                                     "Authorization": f"Bearer {token}"})
            response = connection.getresponse()
            if response.status not in {200, 404}:
                return response.status, {}
            raw = response.read(2_000_001)
            require(len(raw) <= 2_000_000, "STAGING_TARGET_RESPONSE_TOO_LARGE")
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError):
                raise PreparationError("STAGING_TARGET_RESPONSE_INVALID") from None
            require(isinstance(payload, dict), "STAGING_TARGET_RESPONSE_INVALID")
            return response.status, payload
        except (OSError, HTTPException):
            raise PreparationError("STAGING_TARGET_CONNECTION_FAILED") from None
        finally:
            connection.close()
