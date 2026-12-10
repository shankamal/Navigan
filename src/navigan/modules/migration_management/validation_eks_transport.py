"""Restricted HTTPS transport for the dedicated EKS validation worker."""

import json
import re
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode, urlsplit

from .target_discovery import resolve_private_eks_target
from .validation_core import CheckError, require, scope_path
from .validation_preparation import DNS, NAMESPACED, validate_admission_document

DRY_RUN = {"dryRun": "All", "fieldValidation": "Strict"}
MAX_RESPONSE_BYTES = 2_000_000
CLUSTER_READS = {
    "/version",
    "/api/v1/nodes",
    "/apis/storage.k8s.io/v1/storageclasses",
    "/apis/storage.k8s.io/v1/csidrivers",
}
AUTHORIZATION_REVIEW = "/apis/authorization.k8s.io/v1/subjectaccessreviews"


class EksValidationTransport:
    """Use worker-owned registration, namespaces and short-lived credentials."""

    def __init__(self, *, registered_arn, region, namespaces, token_provider, client=None, private_only=False):
        self.namespaces = frozenset(namespaces)
        require(
            self.namespaces and all(
                isinstance(ns, str) and len(ns) <= 63 and DNS.fullmatch(ns)
                and "." not in ns and ns not in {"kube-system", "kube-public", "kube-node-lease"}
                for ns in self.namespaces
            ),
            "EKS_VALIDATION_NAMESPACE_SCOPE_INVALID",
        )
        endpoint, self.tls = resolve_private_eks_target(
            registered_arn=registered_arn, region=region, client=client, private_only=private_only,
        )
        self.host = urlsplit(endpoint).hostname
        self.token_provider = token_provider
        self.read_paths = CLUSTER_READS | {
            f"/api/v1/namespaces/{ns}{suffix}"
            for ns in self.namespaces
            for suffix in ("", "/resourcequotas", "/limitranges")
        }

    def request(self, method, path, *, body, query):
        require(isinstance(query, dict), "EKS_VALIDATION_REQUEST_DENIED")
        if method == "GET":
            require(
                path in self.read_paths and body is None and not query,
                "EKS_VALIDATION_REQUEST_DENIED",
            )
        elif method == "POST" and path == AUTHORIZATION_REVIEW:
            attributes = body.get("spec", {}).get("resourceAttributes", {}) if isinstance(body, dict) else {}
            require(
                not query and isinstance(body, dict)
                and body.get("kind") == "SubjectAccessReview"
                and body.get("apiVersion") == "authorization.k8s.io/v1"
                and attributes.get("namespace") in self.namespaces,
                "EKS_VALIDATION_REQUEST_DENIED",
            )
        else:
            require(method == "POST" and query == DRY_RUN, "EKS_VALIDATION_REQUEST_DENIED")
            api, kind, namespace, _ = validate_admission_document(body)
            require(
                namespace in self.namespaces and path == scope_path(api, namespace, NAMESPACED[(api, kind)]),
                "EKS_VALIDATION_REQUEST_DENIED",
            )

        token = self.token_provider()
        require(
            isinstance(token, str) and re.fullmatch(r"k8s-aws-v1[.][A-Za-z0-9_-]+", token),
            "EKS_VALIDATION_TOKEN_INVALID",
        )
        connection = HTTPSConnection(self.host, timeout=8, context=self.tls)
        try:
            url = f"{path}?{urlencode(query)}" if query else path
            connection.request(
                method, url,
                body=json.dumps(body).encode("utf-8") if body is not None else None,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            require(200 <= response.status < 300, f"EKS_VALIDATION_HTTP_{response.status}")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            require(len(raw) <= MAX_RESPONSE_BYTES, "EKS_VALIDATION_RESPONSE_TOO_LARGE")
            try:
                payload = json.loads(raw)
            except (UnicodeError, ValueError):
                raise CheckError("EKS_VALIDATION_RESPONSE_INVALID") from None
            require(isinstance(payload, dict), "EKS_VALIDATION_RESPONSE_INVALID")
            return payload
        except (OSError, HTTPException):
            raise CheckError("EKS_VALIDATION_CONNECTION_FAILED") from None
        finally:
            connection.close()
