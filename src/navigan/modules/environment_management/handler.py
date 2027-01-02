"""Explicit HTTP API v2 routes; all authorization derives from verified JWT claims."""

from navigan.shared.diagnostics import emit, phase, invocation

emit("environment_module_import", "started")
import base64
import hashlib
import json
import re
import uuid
from datetime import datetime
from pydantic import ValidationError
from navigan.shared.auth import Principal
from navigan.shared.database import transaction
from navigan.shared.errors import ApiError
from .configuration import DISTRIBUTIONS, schema
from .models import (
    CreateEnvironment,
    UpdateEnvironment,
    Action,
    AwsDiscoveryRequest,
    RegisteredAwsDiscoveryRequest,
    CreateCloudConnection,
    VerifyCloudConnection,
    OffboardCloudConnection,
    BlueprintReadinessRequest,
    CreateBootstrapRemediation,
    BootstrapRemediationDecision,
    VerifyBootstrapRemediation,
)
from .repository import Repository, serialize
from .cloud_connections import CloudConnections
from .cloud_offboarding import assert_account_available
from .service import Service, TRANSITIONS
from .discovery import discover_aws
from .readiness import assess_eks_blueprints
from .remediation import BootstrapRemediationService
from .provisioning_options import provisioning_options

emit("environment_module_import", "completed")
BASE = "/api/v1/environments"


def resource_path(event):
    path = event.get("rawPath", "")
    stage = event.get("requestContext", {}).get("stage")
    prefix = "/" + stage if stage and stage != "$default" else ""
    if prefix and (path == prefix + BASE or path.startswith(prefix + BASE + "/")):
        path = path[len(prefix) :]
    return path


def response(status, body, correlation):
    headers = {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        "X-Correlation-ID": correlation,
    }
    if isinstance(body, dict) and body.get("version"):
        headers["ETag"] = str(body["version"])
    return {
        "statusCode": status,
        "headers": headers,
        "body": json.dumps(body, default=lambda v: v.isoformat()),
    }


def query_params(params):
    query = dict(params or {})
    allowed = {
        "page",
        "pageSize",
        "sort",
        "customerId",
        "customerName",
        "cloudProvider",
        "kubernetesDistribution",
        "environmentName",
        "environmentType",
        "status",
        "approvedStatus",
        "region",
        "creationWorkflow",
        "createdBy",
        "createdFrom",
        "createdTo",
        "search",
    }
    if set(query) - allowed or any(not isinstance(v, str) or len(v) > 200 for v in query.values()):
        raise ApiError(400, "INVALID_QUERY", "Unknown or invalid query parameter.")
    try:
        query["page"] = int(query.get("page", "0"))
        query["pageSize"] = int(query.get("pageSize", "20"))
        if not 0 <= query["page"] <= 1000000 or not 1 <= query["pageSize"] <= 100:
            raise ValueError()
        for name in ["createdFrom", "createdTo"]:
            if query.get(name):
                date = datetime.fromisoformat(query[name].replace("Z", "+00:00"))
                if date.tzinfo is None:
                    raise ValueError()
    except ValueError:
        raise ApiError(400, "INVALID_QUERY", "Check pagination and ISO timestamps with timezone.") from None
    query.setdefault("sort", "createdAt,desc")
    if query["sort"] not in {
        f"{f},{d}" for f in ["environmentName", "createdAt", "updatedAt", "status"] for d in ["asc", "desc"]
    }:
        raise ApiError(400, "INVALID_QUERY", "Unsupported sort.")
    return query


def remediation_query_params(params):
    query = dict(params or {})
    allowed = {"page", "pageSize", "status", "customerId", "search"}
    if set(query) - allowed or any(not isinstance(v, str) or len(v) > 200 for v in query.values()):
        raise ApiError(400, "INVALID_QUERY", "Unknown or invalid query parameter.")
    try:
        query["page"] = int(query.get("page", "0"))
        query["pageSize"] = int(query.get("pageSize", "20"))
        if not 0 <= query["page"] <= 1000000 or not 1 <= query["pageSize"] <= 100:
            raise ValueError()
    except ValueError:
        raise ApiError(400, "INVALID_QUERY", "Check pagination values.") from None
    statuses = {
        "REQUESTED",
        "APPROVED",
        "REJECTED",
        "PLAN_RUNNING",
        "PLAN_READY",
        "APPLY_RUNNING",
        "COMPLETED",
        "FAILED",
    }
    if query.get("status") and query["status"] not in statuses:
        raise ApiError(400, "INVALID_QUERY", "Unsupported remediation status.")
    return query


def body_json(event):
    try:
        raw = event.get("body") or "{}"
        if len(raw) > 90000:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "Maximum request size is 64 KiB.")
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw, validate=True).decode()
        if len(raw.encode()) > 65536:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "Maximum request size is 64 KiB.")
        body = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(body, dict):
            raise ValueError()
        return body
    except (ValueError, UnicodeError):
        raise ApiError(400, "INVALID_JSON", "A valid JSON object is required.") from None


def execute(event, principal, correlation, tx=transaction):
    method = event.get("requestContext", {}).get("http", {}).get("method")
    path = resource_path(event)
    suffix = path[len(BASE) :] if path == BASE or path.startswith(BASE + "/") else None
    if suffix is None:
        raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
    parts = suffix.strip("/").split("/") if suffix else []
    if parts == ["summary"]:
        if method != "GET":
            raise ApiError(405, "METHOD_NOT_ALLOWED", "Method not supported for this endpoint.")
        with tx() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return response(200, Repository(db, principal).summary(), correlation)
    if method == "GET" and len(parts) == 3 and parts[0] == "configuration-schemas":
        return response(200, schema(parts[1], parts[2]), correlation)
    if method == "GET" and parts == ["metadata"]:
        with tx() as db:
            types = db.execute(
                "SELECT code FROM environment_management.environment_types WHERE active ORDER BY display_order,code"
            ).fetchall()
        return response(
            200,
            {
                "environmentTypes": [r["code"] for r in types],
                "distributions": [
                    {"cloudProvider": p, "kubernetesDistribution": d, "schemaVersions": ["1.0"]}
                    for p, d in DISTRIBUTIONS.items()
                ],
            },
            correlation,
        )
    if parts and parts[0] == "cloud-connections":
        if method == "GET" and parts == ["cloud-connections"]:
            query = event.get("queryStringParameters") or {}
            customer = query.get("customerId", "")
            if set(query) != {"customerId"} or not re.fullmatch(r"CUS-[A-Za-z0-9-]{1,46}", customer):
                raise ApiError(400, "INVALID_QUERY", "Select a customer.")
            with tx() as db:
                return response(200, CloudConnections(Repository(db, principal)).list(customer), correlation)
        if method == "POST":
            headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
            if not headers.get("content-type", "").lower().startswith("application/json"):
                raise ApiError(400, "INVALID_CONTENT_TYPE", "Use application/json.")
            raw = body_json(event)
            with tx() as db:
                connections = CloudConnections(Repository(db, principal))
                if parts == ["cloud-connections"]:
                    value = connections.create(CreateCloudConnection.model_validate(raw).model_dump())
                elif len(parts) == 3 and parts[2] == "verify" and re.fullmatch(r"CAC-[a-f0-9]{32}", parts[1]):
                    verification = VerifyCloudConnection.model_validate(raw)
                    value = connections.verify(verification.customerId, parts[1], verification.acknowledgeFreePlan)
                elif len(parts) == 3 and parts[2] == "offboard" and re.fullmatch(r"CAC-[a-f0-9]{32}", parts[1]):
                    offboarding = OffboardCloudConnection.model_validate(raw).model_dump()
                    value = connections.offboard(offboarding["customerId"], parts[1], offboarding, correlation)
                else:
                    raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
                return response(200, value, correlation)
        raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
    if method == "POST" and parts == ["discover", "aws"]:
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        if not headers.get("content-type", "").lower().startswith("application/json"):
            raise ApiError(400, "INVALID_CONTENT_TYPE", "Use application/json.")
        raw = body_json(event)
        principal.require("CLOUD_ENGINEER")
        with tx() as db:
            repo = Repository(db, principal)
            inventory_only = False
            if "connectionId" in raw:
                registered = RegisteredAwsDiscoveryRequest.model_validate(raw).model_dump()
                inventory_only = registered.pop("inventoryOnly")
                repo.validate_parent(registered["customerId"], "AWS", active=True)
                account = db.execute(
                    "SELECT account_id FROM environment_management.cloud_connections WHERE customer_id=%s AND connection_id=%s",
                    [registered["customerId"], registered["connectionId"]],
                ).fetchone()
                if not account:
                    raise ApiError(404, "CLOUD_CONNECTION_NOT_FOUND", "Cloud account connection not found.")
                assert_account_available(db, account["account_id"], registered["customerId"])
                body = CloudConnections(repo).discovery_input(registered)
            else:
                body = AwsDiscoveryRequest.model_validate(raw).model_dump()
                repo.validate_parent(body["customerId"], "AWS", active=True)
                assert_account_available(db, body["accountId"])
            from .bootstrap_control import governed_run, governed_required
            governed = (governed_run(db, account_id=body["accountId"], customer_id=body["customerId"])
                        or governed_required(db, account_id=body["accountId"], customer_id=body["customerId"], discovery=True))
            with phase("environment_aws_discovery"):
                # Keep the account lock until this potentially secret-registering
                # legacy discovery finishes. A governed run defers registration
                # to its explicit verification transition.
                if governed or inventory_only:
                    return response(200, discover_aws(body, register_external_id=False), correlation)
                return response(200, discover_aws(body), correlation)
    if method == "POST" and parts == ["blueprint-readiness"]:
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        if not headers.get("content-type", "").lower().startswith("application/json"):
            raise ApiError(400, "INVALID_CONTENT_TYPE", "Use application/json.")
        body = BlueprintReadinessRequest.model_validate(body_json(event))
        principal.require("CLOUD_ENGINEER")
        if body.kubernetesDistribution != "EKS":
            raise ApiError(422, "READINESS_UNSUPPORTED", "Blueprint readiness currently supports EKS.")
        with phase("environment_blueprint_readiness"):
            return response(200, assess_eks_blueprints(body.configuration), correlation)
    if (
        method == "GET"
        and len(parts) == 2
        and re.fullmatch(r"ENV-[A-Fa-f0-9]{32}", parts[0])
        and parts[1] == "provisioning-options"
    ):
        principal.require("CLOUD_ENGINEER")
        with tx() as db:
            repo = Repository(db, principal)
            environment = repo.get(parts[0])
            cfg = environment.get("configuration") or {}
            version = environment.get("approved_version")
            if version:
                saved = db.execute(
                    "SELECT snapshot FROM environment_management.environment_versions WHERE environment_id=%s AND version=%s",
                    [parts[0], version],
                ).fetchone()
                if not saved:
                    raise ApiError(409, "APPROVED_VERSION_MISSING", "Approved environment revision is unavailable.")
                cfg = saved["snapshot"]["configuration"]
            account_id = str(cfg.get("account", {}).get("accountId", ""))
            if not re.fullmatch(r"[0-9]{12}", account_id):
                raise ApiError(409, "AWS_ACCOUNT_NOT_CONFIGURED", "The approved environment has no valid AWS account association.")
            assert_account_available(db, account_id, environment["customer_id"])
            options = provisioning_options(environment["customer_id"], account_id)
            if version and environment.get("distribution_code", "EKS") == "EKS":
                options["capacityEligibility"] = CloudConnections(repo).capacity_options(environment["customer_id"], cfg)
                options["environmentApprovedVersion"] = version
        return response(200, options, correlation)
    if parts and parts[0] == "bootstrap-remediations":
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        request_id = parts[1] if len(parts) > 1 else None
        decision = parts[2] if len(parts) > 2 else None
        if request_id and not re.fullmatch(r"BRQ-[A-Fa-f0-9]{32}", request_id):
            raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
        if request_id and decision == "execution" and len(parts) == 3 and method in {"GET", "POST"}:
            from .bootstrap_control import GovernedBootstrap
            from .bootstrap_contract import BootstrapContractError
            try:
                controller = GovernedBootstrap(tx, principal, correlation)
                if method == "GET":
                    value = controller.get(request_id)
                else:
                    if not headers.get("content-type", "").lower().startswith("application/json"):
                        raise ApiError(400, "INVALID_CONTENT_TYPE", "Use application/json.")
                    value = controller.post(request_id, body_json(event))
                return response(200, value, correlation)
            except BootstrapContractError as error:
                code = str(error)
                if not re.fullmatch(r"[A-Z0-9_]{1,100}", code):
                    code = "BOOTSTRAP_VALIDATION_FAILED"
                messages = {
                    "UNSUPPORTED_NODE_POLICY_ACTION": "Navigan cannot validate the node policy for this plan. Keep the draft and contact Navigan support. No customer IAM edits are needed.",
                    "INVALID_MANAGED_POLICY": "The recorded AWS policy could not be verified. Keep the draft and contact Navigan support.",
                    "BOOTSTRAP_AUTHORIZATION_CONFLICT": "An authorization secret already exists without a matching grant. Keep the draft and contact Navigan support before retrying.",
                    "BOOTSTRAP_SECRET_MISMATCH": "Navigan could not verify the saved authorization. Keep the draft and contact Navigan support before retrying.",
                    "GRANT_RESOURCE_SCOPE_MISMATCH": "The authorization template differs from the approved resources. Keep the draft and contact Navigan support.",
                    "BOOTSTRAP_RELEASE_CHANGED": "The bootstrap release changed. Keep this draft and contact Navigan support before requesting a fresh plan.",
                    "SHARED_INVENTORY_CHANGED": "Shared resources have changed. Ask the AWS administrator to review them.",
                    "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED": "This plan cannot be renewed. Refresh its status and ask the Platform Architect to review it.",
                    "BOOTSTRAP_STATE_ALREADY_EXISTS": "Terraform state already exists. Ask the Platform Architect to review it.",
                    "BOOTSTRAP_STATE_LOCKED": "Terraform state is locked. Wait for the active operation to finish.",
                    "DEDICATED_INVENTORY_CHANGED": "AWS resources changed. Stop tracking and check AWS again before requesting a new plan.",
                    "DEDICATED_NAME_CONFLICT": "An existing name needs review. Ask the AWS administrator to check it.",
                    "DEDICATED_PLAN_ONLY": "This request only permits planning. Create a new request for execution review.",
                    "BOOTSTRAP_VERIFICATION_INCOMPLETE": "AWS has not confirmed all approved resources yet. Retry verification without applying again.",
                    "CREATED_KEY_MISMATCH": "The key differs from the saved result. Ask the customer administrator to verify the alias.",
                    "BOOTSTRAP_CERTIFICATE_EXPIRED": "There is insufficient time to apply this plan. Request a new plan after expiry.",
                    "BOOTSTRAP_GRANT_EXPIRED": "The authorization window is too short or has expired. Check the request before continuing.",
                }
                raise ApiError(409, code, messages.get(
                    code, "Bootstrap operation cannot proceed. Review the current request status."
                )) from None
        if (
            (method == "POST" and not request_id and len(parts) == 1)
            or (
                method == "POST"
                and request_id
                and decision in {"approve", "reject", "verify"}
                and len(parts) == 3
            )
        ):
            if not headers.get("content-type", "").lower().startswith("application/json"):
                raise ApiError(400, "INVALID_CONTENT_TYPE", "Use application/json.")
            key = headers.get("idempotency-key")
            if not key or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
                raise ApiError(400, "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key.")
            raw = body_json(event)
            model = (
                CreateBootstrapRemediation
                if not request_id
                else VerifyBootstrapRemediation
                if decision == "verify"
                else BootstrapRemediationDecision
            )
            body = model.model_validate(raw).model_dump(exclude_none=True)
            operation = method + " " + path
            fingerprint = hashlib.sha256(
                json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            with tx() as db:
                repo = Repository(db, principal)
                replay = repo.customers.idempotency_get(operation, key, fingerprint)
                if replay:
                    result = response(replay["status"], replay["body"], correlation)
                    result["headers"]["Idempotency-Replayed"] = "true"
                    return result
                service = BootstrapRemediationService(repo, correlation)
                if not request_id:
                    value = service.create(body)
                elif decision == "verify":
                    current = service.get(request_id)
                    assert_account_available(db, current["accountId"], current["customerId"])
                    from .bootstrap_control import governed_run, governed_required
                    if current.get("dedicatedEnvironment") or governed_run(db, request_id=request_id) or governed_required(db, request_id=request_id):
                        raise ApiError(409, "GOVERNED_BOOTSTRAP_REQUIRED",
                                       "Verify this request through its governed execution workflow.")
                    discovery = discover_aws(
                        {
                            "customerId": current["customerId"],
                            "accountId": current["accountId"],
                            "roleArn": current["discoveryRoleArn"],
                            "externalId": body["externalId"],
                            "regions": [current["region"]],
                        }
                    )
                    value = service.verify(request_id, body, discovery)
                else:
                    if decision == "approve":
                        current = service.get(request_id)
                        assert_account_available(db, current["accountId"], current["customerId"])
                    value = service.decide(request_id, decision, body)
                status = 201 if not request_id else 200
                repo.customers.idempotency_put(
                    operation, key, fingerprint, {"status": status, "body": value}
                )
                return response(status, value, correlation)
        if method == "GET" and not request_id and len(parts) == 1:
            with tx() as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                return response(
                    200,
                    BootstrapRemediationService(Repository(db, principal), correlation).list(
                        remediation_query_params(event.get("queryStringParameters"))
                    ),
                    correlation,
                )
        if method == "GET" and request_id and len(parts) == 2:
            with tx() as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                return response(
                    200,
                    BootstrapRemediationService(Repository(db, principal), correlation).get(request_id),
                    correlation,
                )
        raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
    identifier = parts[0] if parts else None
    if identifier and not re.fullmatch(r"ENV-[A-Za-z0-9-]{1,46}", identifier):
        raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
    action = "/".join(parts[1:]) if identifier else ""
    is_read = method == "GET" and (
        not action
        or action in {"versions", "status-history", "reviews", "audit-log"}
        or re.fullmatch(r"versions/[1-9][0-9]{0,17}", action)
    )
    is_write = (
        (method == "POST" and ((not identifier and not action) or action in TRANSITIONS))
        or (method == "PUT" and identifier and not action)
        or (method == "PATCH" and action == "status")
    )
    if not is_read and not is_write:
        raise ApiError(404, "ROUTE_NOT_FOUND", "Endpoint not found.")
    query = query_params(event.get("queryStringParameters"))
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    body = {}
    if is_write:
        if not headers.get("content-type", "").lower().startswith("application/json"):
            raise ApiError(400, "INVALID_CONTENT_TYPE", "Use application/json.")
        body = body_json(event)
        if identifier and "version" not in body and headers.get("if-match"):
            try:
                body["version"] = int(headers["if-match"].strip('"'))
            except ValueError:
                raise ApiError(400, "INVALID_VERSION", "Use an integer version.") from None
        model = CreateEnvironment if not identifier else UpdateEnvironment if method == "PUT" else Action
        body = model.model_validate(body).model_dump(exclude_none=True)
        if identifier and headers.get("if-match") and headers["if-match"].strip('"') != str(body["version"]):
            raise ApiError(400, "INVALID_VERSION", "Version and If-Match must agree.")
        if method == "PATCH":
            action = {"SUSPENDED": "suspend", "DEACTIVATED": "deactivate", "ACTIVE": "reactivate"}.get(
                body.get("status")
            )
            if not action:
                raise ApiError(400, "INVALID_STATUS_TRANSITION", "Select SUSPENDED, ACTIVE or DEACTIVATED.")
        key = headers.get("idempotency-key")
        if not key or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
            raise ApiError(400, "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key for every write.")
    with tx() as db:
        if is_read:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        repo = Repository(db, principal)
        if is_read:
            if not identifier:
                result = repo.list(query)
            elif not action:
                result = serialize(repo.get(identifier))
            else:
                if action == "audit-log":
                    principal.require("PLATFORM_ARCHITECT")
                result = repo.records(
                    identifier,
                    action.split("/")[0],
                    query["page"],
                    query["pageSize"],
                    int(action.split("/")[1]) if action.startswith("versions/") else None,
                )
            return response(200, result, correlation)
        # Check current scope even on an idempotent replay. Mutations recheck role and workflow.
        if identifier:
            repo.get(identifier)
        else:
            repo.customers.get(body["customerId"])
        if not identifier:
            principal.require("CLOUD_ENGINEER")
        else:
            required_role = TRANSITIONS[action][2] if action in TRANSITIONS else None
            if required_role == "ENVIRONMENT_AUTHOR":
                principal.require("CLOUD_ENGINEER")
            else:
                principal.require(required_role or "CLOUD_ENGINEER")
        operation = method + " " + path
        fingerprint = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        replay = repo.customers.idempotency_get(operation, key, fingerprint)
        if replay:
            result = response(replay["status"], replay["body"], correlation)
            result["headers"]["Idempotency-Replayed"] = "true"
            return result
        service = Service(repo, correlation)
        with phase("environment_" + ("create" if not identifier else action or "update")):
            value = (
                service.create(body)
                if not identifier
                else service.change(identifier, action or "update", body)
            )
        status = 201 if not identifier else 200
        repo.customers.idempotency_put(operation, key, fingerprint, {"status": status, "body": value})
        return response(status, value, correlation)


@invocation
def lambda_handler(event, context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    correlation = headers.get("x-correlation-id", "")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", correlation):
        correlation = str(uuid.uuid4())
    try:
        with phase("environment_identity_validation", correlationId=correlation):
            principal = Principal.from_event(event)
        with phase("environment_operation", correlationId=correlation):
            return execute(event, principal, correlation)
    except ApiError as error:
        return response(error.status, error.payload(correlation), correlation)
    except ValidationError as error:
        return response(
            400,
            ApiError(
                400,
                "VALIDATION_ERROR",
                "Check the request fields.",
                {
                    "fields": [
                        {"field": ".".join(map(str, e["loc"])), "message": e["type"]} for e in error.errors()
                    ]
                },
            ).payload(correlation),
            correlation,
        )
    except Exception as error:
        state = getattr(error, "sqlstate", None)
        if state == "23505":
            mapped = ApiError(
                409,
                "DUPLICATE_ENVIRONMENT",
                "An environment with this name already exists for the customer and provider.",
            )
        elif state in {"40001", "40P01", "55P03"}:
            mapped = ApiError(409, "CONCURRENT_UPDATE", "Concurrent update; reload and retry.")
        elif state == "23503":
            mapped = ApiError(
                409, "DEPENDENCY_CHANGED", "A related customer or provider changed; reload and retry."
            )
        else:
            mapped = ApiError(
                500,
                "INTERNAL_ERROR",
                "An unexpected error occurred. Use the reference to locate diagnostic logs.",
            )
        return response(mapped.status, mapped.payload(correlation), correlation)
