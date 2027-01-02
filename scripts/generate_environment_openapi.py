"""Generate the Environment module contract independently from Customer Management."""

import json
import re
from pathlib import Path
from navigan.modules.environment_management.models import (
    Action,
    AwsDiscoveryRequest,
    RegisteredAwsDiscoveryRequest,
    CreateBootstrapRemediation,
    CreateCloudConnection,
    VerifyCloudConnection,
    OffboardCloudConnection,
    CreateEnvironment,
    UpdateEnvironment,
)
from navigan.modules.environment_management.service import TRANSITIONS
from navigan.modules.environment_management.configuration import schema

root = Path(__file__).resolve().parents[1]
components = {
    m.__name__: m.model_json_schema(ref_template="#/components/schemas/{model}")
    for m in [CreateBootstrapRemediation, CreateEnvironment, UpdateEnvironment, Action, AwsDiscoveryRequest, RegisteredAwsDiscoveryRequest, CreateCloudConnection, VerifyCloudConnection, OffboardCloudConnection]
}
for dist in ["EKS", "AKS", "GKE", "OKE"]:
    components[dist + "Configuration"] = schema(dist, "1.0")
components["OnboardingReadiness"] = {
    "type": "object",
    "required": ["schemaVersion", "customerId", "accountId", "roleArn", "fetchedAt", "status", "checks"],
    "properties": {
        "schemaVersion": {"const": "1.0"},
        "customerId": {"type": "string"},
        "accountId": {"type": "string"},
        "roleArn": {"type": "string"},
        "fetchedAt": {"type": "string", "format": "date-time"},
        "status": {"enum": ["BLOCKED", "REVIEW_REQUIRED"]},
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["code", "group", "scope", "status", "message", "action"],
                "properties": {
                    "code": {"type": "string"},
                    "group": {"type": "string"},
                    "scope": {"enum": ["ACCOUNT", "REGION", "VPC"]},
                    "region": {"type": "string"},
                    "vpcId": {"type": "string"},
                    "status": {"enum": ["VERIFIED", "OBSERVED", "BLOCKED", "UNKNOWN"]},
                    "message": {"type": "string"},
                    "action": {"type": "string"},
                },
            },
        },
    },
}
components["Error"] = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {
            "type": "object",
            "required": ["code", "message", "details", "correlationId"],
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {"type": "object"},
                "correlationId": {"type": "string"},
            },
        }
    },
}
components["Environment"] = {
    "type": "object",
    "required": [
        "environmentId",
        "customerId",
        "customerName",
        "cloudProvider",
        "kubernetesDistribution",
        "environmentName",
        "environmentType",
        "status",
        "version",
        "configuration",
        "configurationSchemaVersion",
        "createdAt",
        "createdBy",
        "workflow",
    ],
    "properties": {
        **components["CreateEnvironment"]["properties"],
        "environmentId": {"type": "string"},
        "customerName": {"type": "string"},
        "status": {
            "type": "string",
            "enum": [
                "DRAFT",
                "SUBMITTED",
                "UNDER_REVIEW",
                "APPROVED",
                "REJECTED",
                "ACTIVE",
                "SUSPENDED",
                "DEACTIVATED",
            ],
        },
        "version": {"type": "integer"},
        "approvedVersion": {"type": ["integer", "null"]},
        "workflow": {"type": "object"},
        "createdBy": {"type": "string"},
        "createdAt": {"type": "string", "format": "date-time"},
        "updatedAt": {"type": ["string", "null"], "format": "date-time"},
    },
}
components["Page"] = {
    "type": "object",
    "required": ["items", "pagination"],
    "properties": {
        "items": {"type": "array", "items": {"type": "object"}},
        "pagination": {
            "type": "object",
            "required": ["page", "pageSize", "totalElements", "totalPages"],
            "properties": {
                k: {"type": "integer", "minimum": 0}
                for k in ["page", "pageSize", "totalElements", "totalPages"]
            },
        },
    },
}
paths = {}
operations = [
    ("post", "", "CreateEnvironment"),
    ("get", "", None),
    ("get", "/{environmentId}", None),
    ("put", "/{environmentId}", "UpdateEnvironment"),
    ("get", "/metadata", None),
    ("get", "/configuration-schemas/{distribution}/{schemaVersion}", None),
    ("post", "/discover/aws", "AwsDiscoveryRequest"),
    ("patch", "/{environmentId}/status", "Action"),
]
operations += [("post", "/{environmentId}/" + a, "Action") for a in TRANSITIONS]
operations += [
    ("get", "/{environmentId}/" + a, None)
    for a in ["versions", "versions/{version}", "status-history", "reviews", "audit-log"]
]
for method, suffix, model in operations:
    path = "/api/v1/environments" + suffix
    params = [
        {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
        for name in re.findall(r"{(\w+)}", path)
    ]
    if model and model != "AwsDiscoveryRequest":
        params += [
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "maxLength": 128},
            }
        ]
        if model != "CreateEnvironment":
            params += [
                {
                    "name": "If-Match",
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string"},
                    "description": "Optional when body.version is supplied; both must agree.",
                }
            ]
    elif method == "get" and (
        not suffix or suffix.endswith(("versions", "status-history", "reviews", "audit-log"))
    ):
        for name in ["page", "pageSize"]:
            params.append(
                {
                    "name": name,
                    "in": "query",
                    "schema": {
                        "type": "integer",
                        "minimum": 0 if name == "page" else 1,
                        "maximum": 1000000 if name == "page" else 100,
                        "default": 0 if name == "page" else 20,
                    },
                }
            )
        if not suffix:
            params += [
                {"name": n, "in": "query", "schema": {"type": "string"}}
                for n in [
                    "customerId",
                    "customerName",
                    "cloudProvider",
                    "kubernetesDistribution",
                    "environmentName",
                    "environmentType",
                    "status",
                    "region",
                    "creationWorkflow",
                    "createdBy",
                    "createdFrom",
                    "createdTo",
                    "search",
                    "sort",
                ]
            ]
    success = "201" if model == "CreateEnvironment" else "200"
    output = (
        {"$ref": "#/components/schemas/Environment"}
        if (model and model != "AwsDiscoveryRequest")
        or suffix == "/{environmentId}"
        or suffix.endswith("/{version}")
        else {"$ref": "#/components/schemas/Page"}
        if not suffix or suffix.endswith(("versions", "status-history", "reviews", "audit-log"))
        else {"type": "object"}
    )
    if suffix == "/discover/aws":
        output = {
            "type": "object",
            "properties": {"onboardingReadiness": {"$ref": "#/components/schemas/OnboardingReadiness"}},
        }
    op = {
        "operationId": method + "Environment" + "".join(w.title() for w in re.findall(r"\w+", suffix)),
        "summary": (
            "Create environment"
            if not suffix and model
            else "List environments"
            if not suffix
            else method.upper() + " " + suffix
        ),
        "security": [{"Cognito": ["navigan/api"]}],
        "parameters": params,
        "responses": {
            success: {"description": "Success", "content": {"application/json": {"schema": output}}},
            **{
                str(s): {
                    "description": t,
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                }
                for s, t in [
                    (400, "Invalid request"),
                    (401, "Unauthenticated"),
                    (403, "Forbidden"),
                    (404, "Not found"),
                    (409, "Conflict"),
                    (422, "Configuration validation failed"),
                    (500, "Internal failure with correlation ID"),
                ]
            },
        },
    }
    if model:
        op["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/" + model}}},
        }
    paths.setdefault(path, {})[method] = op
# Keep the implemented summary endpoint in generated contracts.
paths["/api/v1/environments/summary"] = {'get': {'summary': 'Tenant-scoped environment metrics by lifecycle and cloud provider',
         'operationId': 'GetEnvironmentSummary',
         'security': [{'Cognito': ['navigan/api']}],
         'responses': {'200': {'description': 'Metrics for environments visible to the caller',
                               'content': {'application/json': {'schema': {'type': 'object',
                                                                           'required': ['total',
                                                                                        'byStatus',
                                                                                        'byProvider'],
                                                                           'properties': {'total': {'type': 'integer',
                                                                                                    'minimum': 0},
                                                                                          'byStatus': {'type': 'object',
                                                                                                       'additionalProperties': {'type': 'integer',
                                                                                                                                'minimum': 0}},
                                                                                          'byProvider': {'type': 'object',
                                                                                                         'additionalProperties': {'type': 'integer',
                                                                                                                                  'minimum': 0}}}}}}},
                       '401': {'description': 'Unauthenticated'},
                       '403': {'description': 'Forbidden'}}}}
# Registered discovery accepts a tenant-bound reference instead of raw role inputs.
paths["/api/v1/environments/discover/aws"]["post"]["requestBody"]["content"]["application/json"]["schema"] = {
    "oneOf": [{"$ref": "#/components/schemas/AwsDiscoveryRequest"},
              {"$ref": "#/components/schemas/RegisteredAwsDiscoveryRequest"}]
}
components["AwsAccountPlan"] = {
    "type": "object", "required": ["type", "status"],
    "properties": {
        "type": {"enum": ["FREE", "PAID", "UNVERIFIED"]},
        "status": {"enum": ["ACTIVE", "EXPIRED", "NOT_STARTED", "UNVERIFIED"]},
        "observedAt": {"type": "string", "format": "date-time"},
        "expiresAt": {"type": "string", "format": "date-time"},
        "acknowledgedBy": {"type": "string"},
        "acknowledgedAt": {"type": ["string", "null"], "format": "date-time"},
    },
}
components["CloudConnection"] = {
    "type": "object",
    "required": ["connectionId", "customerId", "cloudProvider", "accountId", "roleArn", "defaultRegion", "status", "verifiedAt"],
    "properties": {
        **{key: {"type": "string"} for key in ["connectionId", "customerId", "accountId", "roleArn", "defaultRegion"]},
        "cloudProvider": {"const": "AWS"},
        "status": {"enum": ["PENDING", "VERIFIED", "OFFBOARD_REQUESTED", "OFFBOARDING", "OFFBOARDED"]},
        "verifiedAt": {"type": ["string", "null"]},
        "offboarding": {"type": "object"},
        "reonboarding": {"type": "boolean"},
        "accountPlan": {"$ref": "#/components/schemas/AwsAccountPlan"},
    },
}
for method, suffix, model, result in [
    ("get", "/cloud-connections", None, {"type": "object", "properties": {"items": {"type": "array", "items": {"$ref": "#/components/schemas/CloudConnection"}}}}),
    ("post", "/cloud-connections", "CreateCloudConnection", {"allOf": [{"$ref": "#/components/schemas/CloudConnection"}, {"type": "object", "properties": {"setup": {"type": "object", "properties": {"discoveryExternalId": {"type": "string"}, "naviganDiscoveryPrincipalArn": {"type": "string"}}}}}]}),
    ("post", "/cloud-connections/{connectionId}/verify", "VerifyCloudConnection", {"$ref": "#/components/schemas/CloudConnection"}),
    ("post", "/cloud-connections/{connectionId}/offboard", "OffboardCloudConnection", {"type": "object", "required": ["connection"], "properties": {"connection": {"$ref": "#/components/schemas/CloudConnection"}, "plan": {"type": "object"}}}),
]:
    operation = {
        "operationId": method + "".join(w.title() for w in re.findall(r"\w+", suffix)),
        "security": [{"Cognito": ["navigan/api"]}],
        "responses": {"200": {"description": "Success", "content": {"application/json": {"schema": result}}}},
    }
    for status in ["400", "401", "403", "404", "409", "422", "503"]:
        operation["responses"][status] = {"description": "Connection not available or authorized", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
    if model:
        operation["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/" + model}}}}
    if method == "get":
        operation["parameters"] = [{"name": "customerId", "in": "query", "required": True, "schema": {"type": "string"}}]
    elif "{connectionId}" in suffix:
        operation["parameters"] = [{"name": "connectionId", "in": "path", "required": True, "schema": {"type": "string"}}]
    paths.setdefault("/api/v1/environments" + suffix, {})[method] = operation


# Dedicated governed execution is opt-in, and never turns planning approval
# into an apply. Action payloads are a closed union; no plan, IAM policy or
# Terraform source can be supplied by the client.
components["CreateBootstrapRemediation"].update({
    "description": "To request a dedicated plan, include both dedicated fields and only the missing EKS roles "
                   "and KMS key with their matching generated names and actions. dedicatedApply enables separate certified execution review. No execution is authorized.",
    "dependentRequired": {"dedicatedEnvironment": ["dedicatedConnectionId"],
                          "dedicatedConnectionId": ["dedicatedEnvironment"]},
})
paths["/api/v1/environments/bootstrap-remediations"] = {"post": {
    "operationId": "CreateBootstrapRemediation",
    "security": [{"Cognito": ["navigan/api"]}],
    "parameters": [{"name": "Idempotency-Key", "in": "header", "required": True,
                    "schema": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,128}$"}}],
    "requestBody": {"required": True, "content": {"application/json": {
        "schema": {"$ref": "#/components/schemas/CreateBootstrapRemediation"}}}},
    "responses": {
        "201": {"description": "Request recorded for independent review",
                "content": {"application/json": {"schema": {
                    "type": "object", "required": ["requestId", "version", "status"],
                    "properties": {"requestId": {"type": "string"}, "version": {"type": "integer"},
                                   "status": {"const": "REQUESTED"},
                                   "dedicatedApply": {"type": "boolean"},
                                   "dedicatedEnvironment": {"type": ["string", "null"]},
                                   "dedicatedConnectionId": {"type": ["string", "null"]}}}}}},
        **{code: {"description": "Request unavailable, invalid or not authorized",
                  "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
           for code in ["400", "401", "403", "404", "409", "413", "500", "503"]},
    },
}}
renewal_fields = {"certificateSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                  "reviewId": {"type": "string", "pattern": "^[0-9]+$"}}
execution_actions = {
    "requestFreshPlan": renewal_fields,
    "reviewFreshPlan": {**renewal_fields, "approved": {"type": "boolean"},
                        "reason": {"type": "string", "minLength": 1, "maxLength": 2000}},
    "initializeDedicated": {},
    "initialize": {"kmsKeyArn": {"type": "string"}},
    "authorization": {},
    "confirm": {"templateSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"}, "confirmed": {"const": True}},
    "start": {},
    "refresh": {},
    "decide": {"approved": {"type": "boolean"}, "certificateSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
               "reason": {"type": "string", "minLength": 1, "maxLength": 2000}},
    "verify": {},
    "requestOwnershipReview": {"evidenceReference": {"type": "string", "pattern": "^([A-Z][A-Z0-9]{1,15}-[0-9]{1,15})?$"}},
    "confirmOwnershipRetirement": {"reviewId": {"type": "string", "pattern": "^[0-9]+$"},
                                   "evidenceSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"}},
    "recordOwnershipReview": {"reviewId": {"type": "string", "pattern": "^[0-9]+$"},
                              "outcome": {"enum": ["STATE_RETIREMENT_EVIDENCE_REQUIRED", "OWNERSHIP_CONFLICT"]}},
}
components["GovernedBootstrapAction"] = {"oneOf": [
    {"type": "object", "additionalProperties": False, "required": ["action", "version", *fields],
     "properties": {"action": {"const": action}, "version": {"type": "integer", "minimum": 1}, **fields}}
    for action, fields in execution_actions.items()
]}
components["GovernedBootstrapOwnership"] = {
    "type": "object",
    "required": ["previousOwnership", "recordedDiscoveryRevocation", "priorBootstrapRecord",
                 "stateRetirementVerified", "status"],
    "properties": {
        "previousOwnership": {"type": "boolean"},
        "recordedDiscoveryRevocation": {"type": "boolean"},
        "priorBootstrapRecord": {"type": "boolean"},
        "stateRetirementVerified": {"type": "boolean"},
        "priorGovernedLineage": {"type": "boolean"},
        "registeredEvidenceSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "receiptSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "kmsKeyArn": {"type": "string"},
        "custodianActor": {"type": "string"},
        "status": {"enum": ["NOT_REQUESTED", "AWAITING_REVIEW", "REVIEW_RECORDED"]},
        "reviewId": {"type": "string"},
        "actor": {"type": "string"},
        "evidenceReference": {"type": "string"},
        "outcome": {"type": ["string", "null"]},
        "factsSha256": {"type": "string"},
    },
}
components["PlanningWindow"] = {
    "type": "object", "required": ["startBefore", "expiresAt"],
    "description": "Existing dedicated planning grant only. Dispatch must precede startBefore. Reopening never extends the grant.",
    "properties": {name: {"type": "string", "format": "date-time"} for name in ("startBefore", "expiresAt")},
}
components["GovernedBootstrapExecution"] = {
    "type": "object", "required": ["enabled", "status"],
    "properties": {
        "enabled": {"type": "boolean"},
        "status": {"enum": ["UNAVAILABLE", "NOT_STARTED", "AWAITING_PLAN_AUTHORIZATION", "READY_TO_PLAN",
                            "PLAN_STARTING", "PLAN_RUNNING", "PLAN_READY", "AWAITING_APPLY_AUTHORIZATION",
                            "READY_TO_APPLY", "APPLY_STARTING", "APPLY_RUNNING", "VERIFY_REQUIRED",
                            "COMPLETED", "REJECTED", "FAILED", "RECONCILIATION_REQUIRED"]},
        "version": {"type": "integer", "minimum": 1},
        "dedicatedApply": {"type": "boolean"},
        "dedicatedEnvironment": {"type": "string"},
        "requestVersion": {"type": "integer", "minimum": 1},
        "freshPlanReview": {"type": "object", "required": ["status", "reviewId", "canRequest"],
            "properties": {"status": {"enum": ["AVAILABLE", "FRESH_PLAN_REQUESTED", "FRESH_PLAN_DECLINED"]},
                           "reviewId": {"type": "string", "pattern": "^[0-9]+$"}, "canRequest": {"type": "boolean"}}},
        "planGeneration": {"type": "integer", "minimum": 1},
        "planningWindow": {"$ref": "#/components/schemas/PlanningWindow"},
        "blocker": {"type": ["string", "null"]},
        "ownership": {"$ref": "#/components/schemas/GovernedBootstrapOwnership"},
        "certificate": {"type": "object",
            "required": ["sha256", "planSha256", "resourceCount", "expiresAt", "planActor"],
            "properties": {
                "sha256": {"type": "string"}, "planSha256": {"type": "string"},
                "resourceCount": {"type": "integer"}, "expiresAt": {"type": "string", "format": "date-time"},
                "planActor": {"type": "string"},
                "resources": {"type": "array", "items": {"type": "object", "required": ["address", "name", "action"],
                  "properties": {"address": {"type": "string"}, "resourceType": {"type": "string"},
                                 "name": {"type": "string"}, "action": {"const": "create"}}}},
            }},
    },
}
components["GovernedBootstrapAuthorization"] = {
    "type": "object",
    "required": ["phase", "accountId", "region", "stackName", "template", "templateSha256"],
    "properties": {
        "phase": {"enum": ["PLAN", "APPLY"]},
        **{name: {"type": "string"} for name in ["accountId", "region", "stackName", "template", "templateSha256"]},
        "launchUrl": {"type": "string", "format": "uri"},
        "launchStatus": {
            "type": "string",
            "enum": ["READY", "EXTENDED_URL", "PUBLISH_FAILED", "VERIFICATION_FAILED", "SIGNING_FAILED", "URL_TOO_LONG"],
            "description": "Optional Quick Create outcome. EXTENDED_URL is a dedicated planning link within the CloudFormation API limit that may exceed the console limit. Failures omit launchUrl and expiresInSeconds. No link is issued for a stack update.",
        },
        "expiresInSeconds": {"type": "integer", "minimum": 1},
        "planningWindow": {"$ref": "#/components/schemas/PlanningWindow"},
        "stackUpdateRequired": {"type": "boolean"},
    },
    "description": "Private, short-lived customer authorization template. Do not log or persist the response in browser storage.",
}
execution_path = "/api/v1/environments/bootstrap-remediations/{requestId}/execution"
for method in ["get", "post"]:
    operation = {
        "operationId": "GetGovernedBootstrapExecution" if method == "get" else "AdvanceGovernedBootstrapExecution",
        "security": [{"Cognito": ["navigan/api"]}],
        "parameters": [{"name": "requestId", "in": "path", "required": True,
                        "schema": {"type": "string", "pattern": "^BRQ-[a-f0-9]{32}$"}}],
        "responses": {
            "200": {"description": "Scoped execution status or separately issued customer grant",
                    "content": {"application/json": {"schema":
                       {"$ref": "#/components/schemas/GovernedBootstrapExecution"} if method == "get" else {"oneOf": [
                           {"$ref": "#/components/schemas/GovernedBootstrapExecution"},
                           {"$ref": "#/components/schemas/GovernedBootstrapAuthorization"}]}}}},
            **{code: {"description": "Request unavailable, invalid or not authorized",
                      "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
               for code in ["400", "401", "403", "404", "409", "413", "500", "503"]},
        },
    }
    if method == "post":
        operation["requestBody"] = {"required": True, "content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/GovernedBootstrapAction"}}}}
    paths.setdefault(execution_path, {})[method] = operation

out = {
    "openapi": "3.1.0",
    "info": {
        "title": "Navigan Environment Management",
        "version": "1.1.0",
        "description": "Provider-specific infrastructure baselines, governance and immutable version history. Opt-in governed prerequisite bootstrap; no environment or cluster provisioning by this API.",
    },
    "servers": [{"url": "https://q0i8bcekw1.execute-api.ap-south-1.amazonaws.com/v1"}],
    "paths": paths,
    "components": {
        "schemas": components,
        "securitySchemes": {
            "Cognito": {
                "type": "oauth2",
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": "https://YOUR_COGNITO_DOMAIN/oauth2/authorize",
                        "tokenUrl": "https://YOUR_COGNITO_DOMAIN/oauth2/token",
                        "scopes": {"navigan/api": "Platform API access"},
                    }
                },
            }
        },
    },
}
(root / "docs/environment-openapi.json").write_text(json.dumps(out, indent=2) + "\n")
