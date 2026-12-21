"""Scoped workers answer short-lived DB challenges. No worker can attest itself."""

import json
import os
from http.client import HTTPSConnection
from threading import Thread
from urllib.parse import urlsplit

from botocore.exceptions import ClientError

from navigan.shared.database import transaction
from .target_discovery import resolve_private_eks_target
from .validation_eks_credentials import EksTokenProvider
from .validation_eks_transport import DRY_RUN, EksValidationTransport
from .validation_preparation import DNS, require

SECRETS = {"admission": "VALIDATOR_DB_SECRET_ARN", "preflight": "STAGING_DB_SECRET_ARN"}


def report(kind, target, state):
    print(
        json.dumps(
            {"operation": "migration-readiness", "capability": kind, "target": target, "state": state}
        ),
        flush=True,
    )


def identity(session, cluster, region, role):
    return EksTokenProvider(
        session=session, cluster_name=cluster.rsplit("/", 1)[1], region=region, expected_role_arn=role
    )


def private_get(session, cluster, region, role):
    """TLS to the registered private endpoint. Callers supply only fixed, validated paths."""
    endpoint, tls = resolve_private_eks_target(
        registered_arn=cluster,
        region=region,
        client=session.client("eks", region_name=region),
        private_only=True,
    )
    token = identity(session, cluster, region, role)()

    def get(path, *, allow_missing=False):
        conn = HTTPSConnection(urlsplit(endpoint).hostname, timeout=8, context=tls)
        try:
            conn.request(
                "GET", path, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
            )
            response = conn.getresponse()
            if allow_missing and response.status == 404:
                return None
            require(response.status == 200, "READINESS_GET_DENIED")
            data = response.read(2_000_001)
            require(len(data) <= 2_000_000, "READINESS_GET_LIMIT")
            value = json.loads(data)
            require(isinstance(value, dict), "READINESS_GET_INVALID")
            return value
        finally:
            conn.close()

    return get


def active_namespace(value, ns):
    require(
        value.get("kind") == "Namespace"
        and value["metadata"]["name"] == ns
        and value["status"]["phase"] == "Active",
        "READINESS_NAMESPACE_UNAVAILABLE",
    )


def admission(session, request, region):
    transport = EksValidationTransport(
        registered_arn=request["cluster"],
        region=region,
        namespaces=request["namespaces"],
        client=session.client("eks", region_name=region),
        token_provider=identity(session, request["cluster"], region, request["role"]),
        private_only=True,
    )
    for ns in request["namespaces"]:
        path = f"/api/v1/namespaces/{ns}"
        active_namespace(transport.request("GET", path, body=None, query={}), ns)
        name = "navigan-readiness-" + request["challenge"]
        body = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": ns}}
        value = transport.request("POST", path + "/configmaps", body=body, query=dict(DRY_RUN))
        require(
            value.get("kind") == "ConfigMap"
            and value["metadata"]["name"] == name
            and value["metadata"]["namespace"] == ns,
            "READINESS_DRY_RUN_FAILED",
        )


def registry(session, request, region):
    # Request a nonexistent digest. Never log, retain or inspect image contents.
    client = session.client("ecr", region_name=region)
    account = request["cluster"].split(":")[4]
    prefix = f"{account}.dkr.ecr.{region}.amazonaws.com/"

    def check(name):
        return client.batch_get_image(
            registryId=account, repositoryName=name, imageIds=[{"imageDigest": "sha256:" + "0" * 64}]
        )

    require(request["repositories"], "READINESS_REGISTRY_EMPTY")
    for repo in request["repositories"]:
        require(repo.startswith(prefix), "READINESS_REGISTRY_REGION")
        response = check(repo[len(prefix) :])
        require(
            not response.get("images")
            and [x["failureCode"] for x in response["failures"]] == ["ImageNotFound"],
            "READINESS_REGISTRY_GET",
        )
    try:
        check("navigan-unregistered-" + request["challenge"])
    except ClientError as error:
        if error.response["Error"]["Code"] in ("AccessDeniedException", "AccessDenied"):
            return
        raise
    raise ValueError("READINESS_REGISTRY_DENIAL_MISSING")


def preflight(session, request, region):
    get = private_get(session, request["cluster"], region, request["role"])
    for ns in request["namespaces"]:
        require(DNS.fullmatch(ns) and "." not in ns and len(ns) <= 63, "READINESS_NAMESPACE_INVALID")
        path = f"/api/v1/namespaces/{ns}"
        active_namespace(get(path), ns)
        require(
            get(path + "/configmaps/navigan-readiness-" + request["challenge"], allow_missing=True) is None,
            "READINESS_SENTINEL_EXISTS",
        )
    registry(session, request, region)


def answer(session, kind, target, cluster, region, role):
    secret = SECRETS[kind]
    with transaction(secret) as db:
        req = db.execute(
            "SELECT migration_management.worker_readiness_request(%s,%s) AS request", [target, kind]
        ).fetchone()["request"]
    if not req:
        return
    passed = False
    try:
        require(
            (req["kind"], req["target"], req["cluster"], req["role"]) == (kind, target, cluster, role)
            and req["namespaces"],
            "READINESS_IDENTITY_CHANGED",
        )
        {"admission": admission, "preflight": preflight}[kind](session, req, region)
        passed = True
    finally:
        with transaction(secret) as db:
            accepted = db.execute(
                "SELECT migration_management.record_worker_probe(%s,%s) AS ok", [req["challenge"], passed]
            ).fetchone()["ok"]
        require(accepted, "READINESS_CHALLENGE_EXPIRED")
    report(kind, target, "PROVED")


def start_probe(stopped, kind, target, cluster, region, role):
    # Never occupy the regular heartbeat or lease loop during a network timeout.
    if os.getenv("MIGRATION_READINESS_PROBES") != "true":
        return

    def poll():
        import boto3

        session = boto3.Session(region_name=region)
        while not stopped.is_set():
            try:
                answer(session, kind, target, cluster, region, role)
            except Exception:
                report(kind, target, "PROBE_FAILED")
            stopped.wait(30)

    Thread(target=poll, name="readiness-probe", daemon=True).start()
