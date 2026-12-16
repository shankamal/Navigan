#!/usr/bin/env python3
"""Prepare a scoped PROD migration API change set; execute only a checked saved plan.

Default is read-only. --prepare saves rollback files, uploads versioned artifacts
and creates a CloudFormation change set without executing it. --execute PLAN
rechecks scope and production revision before execution. Source agents, connector
Lambda, collectors, frontend and authentication configuration are not updated.
"""
from __future__ import annotations

import argparse
import ast
import base64
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote
import urllib.request
import uuid
import zipfile

import boto3

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prod_storage_release", ROOT / "scripts/deploy-migration-storage-prod.py")
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)
ACCOUNT, REGION, PARENT = storage.ACCOUNT, storage.REGION, storage.PARENT
POLICY = "NaviganProdDeploymentDiscoveryPolicy"
POLICY_NAME = "NaviganProductionDeploymentDiscovery"
PERMISSION = "NaviganProdSourceInvokePermission"
ROUTES = (
    "GET /api/v1/source-clusters/{sourceClusterId}/deployment-sources",
    "PUT /api/v1/source-clusters/{sourceClusterId}/deployment-sources",
    "GET /api/v1/migrations/{migrationId}/deployment-evidence",
    "POST /api/v1/migrations/{migrationId}/deployment-evidence",
    "GET /api/v1/migrations/{migrationId}/artifact-workspaces",
    "POST /api/v1/migrations/{migrationId}/artifact-workspaces",
    "GET /api/v1/migrations/{migrationId}/artifact-workspaces/{workspaceId}",
    "POST /api/v1/migrations/{migrationId}/artifact-workspaces/{workspaceId}/collection-jobs",
    "POST /api/v1/migrations/{migrationId}/artifact-workspaces/{workspaceId}/exports",
    "POST /api/v1/source-clusters",
    "GET /api/v1/source-clusters",
    "GET /api/v1/source-clusters/{sourceClusterId}",
    "PUT /api/v1/source-clusters/{sourceClusterId}",
    "POST /api/v1/source-clusters/{sourceClusterId}/enrollments",
    "POST /api/v1/source-clusters/{sourceClusterId}/install",
)
ROUTE_IDS = {route: f"NaviganProdArtifactRoute{i}" for i, route in enumerate(ROUTES)}
VALIDATION_BASE = "/api/v1/migrations/{migrationId}/validation-plans"
VALIDATION_ROUTES = (
    f"GET {VALIDATION_BASE}",
    f"POST {VALIDATION_BASE}",
    f"GET {VALIDATION_BASE}/{{validationPlanId}}",
    *(f"POST {VALIDATION_BASE}/{{validationPlanId}}/{action}"
      for action in ("submit", "approve", "execute", "cancel")),
)
ROUTE_IDS.update({route: f"NaviganProdValidationRoute{i}" for i, route in enumerate(VALIDATION_ROUTES)})
ALLOWED_CHILD = {"MigrationFunction": "AWS::Lambda::Function", POLICY: "AWS::IAM::Policy",
                 PERMISSION: "AWS::Lambda::Permission", **{key: "AWS::ApiGatewayV2::Route" for key in ROUTE_IDS.values()}}
STAGING_ROUTES = tuple(f"POST {VALIDATION_BASE}/{{validationPlanId}}/{action}"
                       for action in ("staging-preflight", "staging-submit", "staging-approve",
                                      "staging-execute", "staging-cancel"))
STAGING_ROUTE_IDS = {route: f"NaviganProdStagingRoute{i}" for i, route in enumerate(STAGING_ROUTES)}
ALLOWED_CHILD.update({key: "AWS::ApiGatewayV2::Route" for key in STAGING_ROUTE_IDS.values()})
STAGING_FLAGS = ("MIGRATION_STAGING_PREFLIGHT_ENABLED", "MIGRATION_STAGING_EXECUTION_ENABLED")
STAGING_MIGRATIONS = ("038_scoped_validator_inventory_refresh.sql",
                      "039_scoped_staging_preflight.sql", "040_scoped_staging_execution.sql")
STAGING_ROLES = ("navigan_scoped_staging_preflight", "navigan_staging_preflight_operator",
                 "navigan_scoped_staging_writer", "navigan_staging_writer_operator")
STAGING_API_MODULES = ("handler", "validation_plans", "staging_readiness", "staging_preflight", "staging_execution")
PREFIX = "navigan/modules/migration_management/"
SCOPED_VALIDATOR_API_BASELINE = "rDcGATW2jbXjI16F9cOugJIU/1e2KQ27WW6DN7aeaoI="
SCOPED_VALIDATOR_MODULES = (
    "target_discovery", "validation_contracts", "validation_eks_transport",
    "validation_integration", "validation_jobs", "validation_plans",
    "validation_registrations", "validation_worker",
)
SCOPED_VALIDATOR_MIGRATIONS = (
    "034_migration_validation_foundation.sql",
    "035_migration_validation_evidence.sql",
    "036_target_validator_registrations.sql",
    "037_scoped_target_validation_workers.sql",
)
SCOPED_VALIDATOR_ROLES = ("navigan_scoped_validator", "navigan_validator_operator")
VALIDATOR_FLAGS = (
    "MIGRATION_RUNTIME_VALIDATION_ENABLED",
    "MIGRATION_EKS_ADMISSION_ENABLED",
    "MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED",
)


def require(condition, message):
    storage.require(condition, message)


def workspace_workers():
    spec = importlib.util.spec_from_file_location("workspace_layout_gate", ROOT / "scripts/deploy-workspace-workers-dev.py")
    workers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workers)
    return workers


def verify_layout_ready(session, *, expected_collector_sha=None, expected_lambda_packages=None):
    workspace_workers().verify_layout_ready(
        session, PARENT, expected_collector_sha=expected_collector_sha,
        expected_lambda_packages=expected_lambda_packages,
    )


def body(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise RuntimeError("Expected a processed JSON CloudFormation template; stopped before deployment") from None
    require(isinstance(value, dict) and isinstance(value.get("Resources"), dict), "Invalid processed CloudFormation template")
    require(not any(r.get("Type", "").startswith("AWS::Serverless::") for r in value["Resources"].values()),
            "Expected a processed template, not unexpanded SAM resources")
    return value


def all_items(client, operation, key, **kwargs):
    items, token = [], None
    while True:
        page = getattr(client, operation)(**kwargs, **({"NextToken": token} if token else {}))
        items.extend(page.get(key, []))
        token = page.get("NextToken")
        if not token:
            return items


def check_checkout(*, scoped_validator=False):
    storage.check_checkout(migration_api=True)
    paths = ["scripts/deploy-migration-api-prod.py",
             "scripts/deploy-workspace-workers-dev.py", "src/navigan/modules/migration_management",
             "src/navigan/modules/cluster_management/github_app.py"]
    if scoped_validator:
        paths.extend(f"database/migrations/{name}" for name in SCOPED_VALIDATOR_MIGRATIONS)
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--", *paths], cwd=ROOT, text=True)
    require(not dirty.strip(), "Review/commit local API release edits first; unrelated local files are preserved")


def check_staging_checkout():
    check_checkout(scoped_validator=True)
    require(subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True).strip() == "main",
            "Use the merged main checkout for the PROD staging release")
    require(not subprocess.check_output(["git", "status", "--porcelain", "--",
                *[f"database/migrations/{name}" for name in STAGING_MIGRATIONS],
                "database/bootstrap/roles.sql"], cwd=ROOT, text=True).strip(),
            "Staging migration inputs differ from the reviewed checkout")


def runtime(session, settings):
    cfn = session.client("cloudformation")
    parent = cfn.describe_stacks(StackName=PARENT)["Stacks"][0]
    child = cfn.describe_stacks(StackName=settings["nested"])["Stacks"][0]
    require(child["StackStatus"] in storage.STABLE, "Migration stack must be stable")
    params = {p["ParameterKey"]: p["ParameterValue"] for p in child.get("Parameters", [])}
    api = params.get("ApiId", "")
    require(bool(re.fullmatch(r"[a-z0-9]+", api)), "Missing production API ID in migration stack parameters")
    require(params.get("DatabaseName") == "navigan", "Nested stack database must be navigan")
    config = session.client("lambda").get_function_configuration(FunctionName=settings["function"])
    require(config.get("PackageType", "Zip") == "Zip" and config.get("Runtime") == "python3.12"
            and config.get("Architectures", ["x86_64"]) == ["x86_64"], "Expected Python 3.12 x86_64 ZIP Lambda")
    resources = all_items(cfn, "list_stack_resources", "StackResourceSummaries", StackName=settings["nested"])
    integration = next((r["PhysicalResourceId"] for r in resources if r["LogicalResourceId"] == "MigrationIntegration"), None)
    require(bool(integration), "Production migration integration was not found")
    gateway = session.client("apigatewayv2")
    require(gateway.get_stage(ApiId=api, StageName="v1").get("AutoDeploy") is True,
            "PROD API v1 is not auto-deployed; prepare a separately reviewed stage deployment before promotion")
    target = gateway.get_integration(ApiId=api, IntegrationId=integration)
    require(target.get("IntegrationUri") == config["FunctionArn"], "Migration integration points at an unexpected Lambda")
    routes = all_items(gateway, "get_routes", "Items", ApiId=api)
    reference = next((r for r in routes if r["RouteKey"] == "GET /api/v1/migrations/{migrationId}"), None)
    require(reference and reference.get("AuthorizationType") == "JWT" and reference.get("AuthorizerId")
            and reference.get("Target") == "integrations/" + integration, "Expected an existing JWT-protected production migration route")
    authorizer = gateway.get_authorizer(ApiId=api, AuthorizerId=reference["AuthorizerId"])
    require(authorizer.get("AuthorizerType") == "JWT", "Production route authorizer must remain JWT")
    env = dict(config.get("Environment", {}).get("Variables", {}))
    if not env.get("GITHUB_APP_ID") or not env.get("GITHUB_APP_PRIVATE_KEY_SECRET_ARN"):
        cluster = next((o["OutputValue"] for o in parent.get("Outputs", []) if o["OutputKey"] == "ClusterManagementStackId"), None)
        if cluster:
            cluster_fn = cfn.describe_stack_resource(StackName=cluster, LogicalResourceId="ClusterFunction")["StackResourceDetail"]["PhysicalResourceId"]
            existing = session.client("lambda").get_function_configuration(FunctionName=cluster_fn).get("Environment", {}).get("Variables", {})
            for key in ("GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY_SECRET_ARN"):
                if not env.get(key) and existing.get(key):
                    env[key] = existing[key]
    root_template = body(cfn.get_template(StackName=PARENT, TemplateStage="Processed")["TemplateBody"])
    child_template = body(cfn.get_template(StackName=settings["nested"], TemplateStage="Processed")["TemplateBody"])
    return parent, config, api, reference, routes, env, root_template, child_template


def policy_document(session, env):
    roles = json.loads(env.get("SOURCE_REGISTRY_ALLOWED_ROLE_ARNS", "[]"))
    require(isinstance(roles, list) and all(isinstance(role, str) and re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+", role) for role in roles),
            "Registry allowlist must contain exact role ARNs")
    statements = [
        {"Effect": "Allow", "Action": ["sts:AssumeRole"], "Resource": ["arn:aws:iam::*:role/navigan-source-discovery/*", *roles]},
        {"Effect": "Allow", "Action": ["secretsmanager:CreateSecret", "secretsmanager:PutSecretValue", "secretsmanager:GetSecretValue"],
         "Resource": f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:navigan/source-connections/*"},
    ]
    secret = env.get("GITHUB_APP_PRIVATE_KEY_SECRET_ARN")
    if secret:
        require(secret.startswith(f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:"), "Unexpected GitHub App secret account/region")
        statements.append({"Effect": "Allow", "Action": ["secretsmanager:GetSecretValue"], "Resource": secret})
        key = session.client("secretsmanager").describe_secret(SecretId=secret).get("KmsKeyId")
        if key:
            arn = session.client("kms").describe_key(KeyId=key)["KeyMetadata"]["Arn"]
            require(arn.startswith(f"arn:aws:kms:{REGION}:{ACCOUNT}:key/"), "Unexpected GitHub secret KMS key")
            statements.append({"Effect": "Allow", "Action": ["kms:Decrypt"], "Resource": arn})
    return {"Version": "2012-10-17", "Statement": statements}


def validation_routes_by_key(routes):
    """Recognize the deployed plan ID variable without accepting other route shapes."""
    plan_id_aliases = {key.replace("{validationPlanId}", "{planId}"): key for key in VALIDATION_ROUTES[2:]}
    by_key = {}
    plan_variables = set()
    for route in routes:
        live_key = route["RouteKey"]
        key = plan_id_aliases.get(live_key, live_key)
        if key not in VALIDATION_ROUTES:
            continue
        require(key not in by_key, "Ambiguous production validation route: " + key)
        by_key[key] = route
        if "{validationPlanId}" in key:
            plan_variables.add("{planId}" if live_key in plan_id_aliases else "{validationPlanId}")
    require(len(plan_variables) <= 1, "Inconsistent production validation route variables")
    return by_key, next(iter(plan_variables), "{validationPlanId}")


def child_template(original, config, api, reference, routes, env, workspace, code, policy):
    result = copy.deepcopy(original)
    resources = result["Resources"]
    require(resources.get("MigrationFunction", {}).get("Type") == "AWS::Lambda::Function", "Processed MigrationFunction is missing")
    props = resources["MigrationFunction"]["Properties"]
    props["Code"] = code
    variables = dict(env)
    variables.update(MIGRATION_SOURCE_FIRST_ENABLED="true", SOURCE_REGISTRY_PRINCIPAL_ARN=config["Role"],
                     MIGRATION_WORKSPACE_BUCKET=workspace["WorkspaceBucketName"],
                     MIGRATION_WORKSPACE_KMS_KEY=workspace["WorkspaceKmsKeyArn"], MIGRATION_WORKSPACE_BUCKET_OWNER=ACCOUNT)
    require(variables.get("DB_NAME") == "navigan", "Do not change production database identity")
    props["Environment"] = {"Variables": variables}
    dependencies = resources["MigrationFunction"].get("DependsOn", [])
    dependencies = [dependencies] if isinstance(dependencies, str) else list(dependencies)
    if POLICY not in dependencies:
        dependencies.append(POLICY)
    resources["MigrationFunction"]["DependsOn"] = dependencies
    resources[POLICY] = {"Type": "AWS::IAM::Policy", "Properties": {
        "PolicyName": POLICY_NAME, "Roles": [config["Role"].rsplit("/", 1)[-1]], "PolicyDocument": policy}}
    desired = {"AuthorizationType": "JWT", "AuthorizerId": reference["AuthorizerId"],
               "AuthorizationScopes": reference.get("AuthorizationScopes", []), "Target": reference["Target"]}
    existing = {r["RouteKey"]: r for r in routes}
    selected_routes = ROUTES
    plan_variable = "{validationPlanId}"
    if variables.get("MIGRATION_EKS_ADMISSION_ENABLED") == "true":
        validation_routes, plan_variable = validation_routes_by_key(routes)
        existing.update(validation_routes)
        selected_routes = (*ROUTES, *VALIDATION_ROUTES)
    for route in selected_routes:
        if route in existing:
            require(all(existing[route].get(k, [] if k == "AuthorizationScopes" else None) == v for k, v in desired.items()),
                    "Existing artifact route has unexpected protection/integration: " + route)
            continue
        logical = ROUTE_IDS[route]
        require(logical not in resources, "Route logical ID collision: " + logical)
        key = route.replace("{validationPlanId}", plan_variable) if route in VALIDATION_ROUTES else route
        resources[logical] = {"Type": "AWS::ApiGatewayV2::Route", "Properties": {"ApiId": api, "RouteKey": key, **desired}}
    if PERMISSION not in resources:
        resources[PERMISSION] = {"Type": "AWS::Lambda::Permission", "Properties": {
            "Action": "lambda:InvokeFunction", "FunctionName": {"Ref": "MigrationFunction"},
            "Principal": "apigateway.amazonaws.com", "SourceAccount": ACCOUNT,
            "SourceArn": f"arn:aws:execute-api:{REGION}:{ACCOUNT}:{api}/v1/*/api/v1/source-clusters*"}}
    require(all(result["Resources"].get(key) == value for key, value in original["Resources"].items()
                if key not in {"MigrationFunction", POLICY, PERMISSION}), "Unrelated nested resources changed")
    return result


def parent_template(original, url):
    result = copy.deepcopy(original)
    nested = result["Resources"].get("MigrationManagement", {})
    require(nested.get("Type") == "AWS::CloudFormation::Stack", "Expected the existing migration nested stack")
    nested["Properties"]["TemplateURL"] = url
    return result


def require_validator_dispatch_disabled(env):
    require(all(env.get(flag) in (None, "false") for flag in VALIDATOR_FLAGS)
            and not env.get("MIGRATION_EKS_ADMISSION_TARGET_ID"),
            "Scoped validator foundation requires disabled dispatch and no fixed target")


def scoped_validator_database(session, secret_arn):
    cluster = session.client("rds").describe_db_clusters(
        DBClusterIdentifier="aws-infra-platform-db")["DBClusters"][0]
    require(cluster["DBClusterArn"] ==
            f"arn:aws:rds:{REGION}:{ACCOUNT}:cluster:aws-infra-platform-db"
            and cluster.get("HttpEndpointEnabled"), "Unexpected production Data API database")
    client = session.client("rds-data")
    response = client.execute_statement(
        resourceArn=cluster["DBClusterArn"], secretArn=secret_arn,
        database="navigan", formatRecordsAs="JSON",
        sql="""SELECT current_database() AS database,
            (SELECT json_object_agg(name, checksum) FROM platform.schema_migrations) AS ledger,
            (SELECT json_object_agg(rolname, rolcanlogin) FROM pg_roles
             WHERE rolname IN ('navigan_scoped_validator', 'navigan_validator_operator')) AS roles""",
    )
    row, = json.loads(response["formattedRecords"])
    require(row["database"] == "navigan", "Expected production database navigan")
    ledger = row["ledger"] or {}
    roles = row["roles"] or {}
    # Data API may represent PostgreSQL JSON values as strings.
    if isinstance(ledger, str):
        ledger = json.loads(ledger)
    if isinstance(roles, str):
        roles = json.loads(roles)
    checksums = {name: hashlib.sha256(
        (ROOT / "database/migrations" / name).read_text().encode()).hexdigest()
        for name in SCOPED_VALIDATOR_MIGRATIONS}
    for name in SCOPED_VALIDATOR_MIGRATIONS[:2]:
        require(name in ledger, "Missing production database prerequisite: " + name)
    if SCOPED_VALIDATOR_MIGRATIONS[3] in ledger:
        require(SCOPED_VALIDATOR_MIGRATIONS[2] in ledger, "Production validator migration ledger has a gap")
    for name in checksums.keys() & ledger.keys():
        require(ledger[name] == checksums[name], "Production migration checksum drift: " + name)
    require(all(value is False for value in roles.values()), "Scoped validator group roles must be NOLOGIN")
    return {
        "database": row["database"],
        "migrations": checksums,
        "pending": [name for name in SCOPED_VALIDATOR_MIGRATIONS[2:] if name not in ledger],
        "missingGroupRoles": [role for role in SCOPED_VALIDATOR_ROLES if role not in roles],
    }


def scoped_validator_template(original, code):
    result = copy.deepcopy(original)
    function = result["Resources"]["MigrationFunction"]
    require(function.get("Type") == "AWS::Lambda::Function", "Expected the deployed MigrationFunction")
    properties = function["Properties"]
    require_validator_dispatch_disabled(properties["Environment"]["Variables"])
    properties["Code"] = code
    return result


def scoped_activation_template(original):
    result = copy.deepcopy(original)
    function = result["Resources"]["MigrationFunction"]
    require(function.get("Type") == "AWS::Lambda::Function", "Expected the deployed MigrationFunction")
    variables = function["Properties"]["Environment"]["Variables"]
    require_validator_dispatch_disabled(variables)
    variables.update(dict.fromkeys(VALIDATOR_FLAGS, "true"))
    return result


def verify_activation_routes(routes, reference):
    by_key, _ = validation_routes_by_key(routes)
    for key in VALIDATION_ROUTES:
        actual = by_key.get(key, {})
        require(
            actual.get("AuthorizationType") == "JWT"
            and actual.get("AuthorizerId") == reference.get("AuthorizerId")
            and actual.get("AuthorizationScopes", []) == reference.get("AuthorizationScopes", [])
            and actual.get("Target") == reference.get("Target"),
            "Missing or unexpectedly protected production validation route: " + key,
        )


def activation_registration(session, secret_arn, target_id, namespace):
    rows = json.loads(session.client("rds-data").execute_statement(
        resourceArn=f"arn:aws:rds:{REGION}:{ACCOUNT}:cluster:aws-infra-platform-db",
        secretArn=secret_arn, database="navigan", formatRecordsAs="JSON",
        sql="""SELECT r.target_cluster_id, r.adapter, r.revision, r.binding_digest,
                  r.allowed_namespaces::text AS namespaces, r.approved_at <= clock_timestamp()
                  AND r.readiness_expires_at > clock_timestamp()
                  AND r.heartbeat_expires_at > clock_timestamp()
                  AND c.status = 'ACTIVE' AND c.platform = r.adapter
                  AND c.customer_id = r.customer_id AND c.environment_id = r.environment_id
                  AND c.environment_approved_version = r.environment_approved_version
                  AND COALESCE(c.workflow->>'ownershipStatus', '') <> 'ARCHIVED'
                  AND r.worker_login IS NOT NULL
                  AND r.cluster_arn IS NOT NULL AND r.worker_role_arn IS NOT NULL AS ready
               FROM migration_management.target_validator_registrations r
               JOIN cluster_management.clusters c ON c.cluster_id = r.target_cluster_id
               WHERE r.status = 'ENABLED'""",
    )["formattedRecords"])
    require(len(rows) == 1, "Pilot activation requires exactly one enabled registration")
    row = rows[0]
    require(row.get("target_cluster_id") == target_id and row.get("adapter") == "EKS"
            and row.get("namespaces") == "{" + namespace + "}" and row.get("ready") is True
            and re.fullmatch(r"[a-f0-9]{64}", row.get("binding_digest") or ""),
            "The reviewed pilot target, namespace and fresh scoped heartbeat are required")
    return {"targetId": target_id, "namespace": namespace, "revision": row["revision"],
            "bindingDigest": row["binding_digest"]}


def verify_activation_baseline(config, foundation):
    require(foundation.get("format") == 1
            and foundation.get("account") == ACCOUNT and foundation.get("region") == REGION
            and foundation.get("workspaceLayoutVersion") == "2"
            and foundation.get("originalCodeSha256") == SCOPED_VALIDATOR_API_BASELINE
            and "scopedValidatorFoundation" in foundation
            and foundation.get("function") == config.get("FunctionName")
            and foundation.get("newCodeSha256") == config.get("CodeSha256"),
            "Live API package does not match the reviewed scoped foundation release")
    env = config.get("Environment", {}).get("Variables", {})
    require_validator_dispatch_disabled(env)
    require(env.get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2"
            and env.get("MIGRATION_TARGET_PREPARATION_ENABLED") == "true"
            and env.get("DB_NAME") == "navigan", "Production validator foundation configuration differs")
    return env


def staging_collector_baseline(session, function, config):
    repository = PARENT + "-workspace-repositories"
    worker = session.client("lambda").get_function_configuration(FunctionName=repository)
    require(worker.get("LastUpdateStatus") == "Successful", "Repository collector is not stable")
    packages = {function: [config["RevisionId"], config["CodeSha256"]],
                repository: [worker["RevisionId"], worker["CodeSha256"]]}
    verify_layout_ready(session, expected_collector_sha=scoped_validator_collector_sha(),
                        expected_lambda_packages={name: tuple(pin) for name, pin in packages.items()})
    return packages


def staging_database(session, secret_arn):
    foundation = scoped_validator_database(session, secret_arn)
    require(not foundation["pending"] and not foundation["missingGroupRoles"],
            "Existing scoped validator database prerequisite is incomplete")
    row, = json.loads(session.client("rds-data").execute_statement(
        resourceArn=f"arn:aws:rds:{REGION}:{ACCOUNT}:cluster:aws-infra-platform-db",
        secretArn=secret_arn, database="navigan", formatRecordsAs="JSON",
        sql="""SELECT (SELECT json_object_agg(name,checksum) FROM platform.schema_migrations) AS ledger,
            (SELECT json_object_agg(rolname,rolcanlogin) FROM pg_roles WHERE rolname IN
             ('navigan_scoped_staging_preflight','navigan_staging_preflight_operator',
              'navigan_scoped_staging_writer','navigan_staging_writer_operator')) AS roles,
            has_function_privilege(current_user,'migration_management.enqueue_staging_preflight(text,text,text,text)','EXECUTE')
            AND has_function_privilege(current_user,'migration_management.read_staging_preflight(text,text,text)','EXECUTE')
            AND has_function_privilege(current_user,'migration_management.staging_completed_inputs(text,text,text)','EXECUTE')
            AND has_function_privilege(current_user,'migration_management.submit_staging_execution(text,text,text,text,text)','EXECUTE')
            AND has_function_privilege(current_user,'migration_management.change_staging_execution(text,text,bigint,text,text,text)','EXECUTE')
            AND has_function_privilege(current_user,'migration_management.read_staging_execution(text,text)','EXECUTE') AS api_grants"""
    )["formattedRecords"])
    ledger, roles = (json.loads(row[k]) if isinstance(row[k], str) else row[k] or {} for k in ("ledger", "roles"))
    checksums = {name: hashlib.sha256((ROOT / "database/migrations" / name).read_bytes()).hexdigest()
                 for name in STAGING_MIGRATIONS}
    require(all(ledger.get(name) == checksum for name, checksum in checksums.items()),
            "Apply the reviewed staging migrations in order; missing or mismatched checksum")
    require(roles == dict.fromkeys(STAGING_ROLES, False) and row["api_grants"] is True,
            "Staging NOLOGIN groups or API function grants are incomplete")
    return {"migrations": checksums, "groupRoles": roles, "apiGrants": True}


def staging_routes_by_key(routes, reference):
    verify_activation_routes(routes, reference)
    _, variable = validation_routes_by_key(routes)
    expected = {"AuthorizationType": "JWT", "AuthorizerId": reference["AuthorizerId"],
                "AuthorizationScopes": reference.get("AuthorizationScopes", []), "Target": reference["Target"]}
    by_key = {}
    for route in STAGING_ROUTES:
        key = route.replace("{validationPlanId}", variable)
        alias = route.replace("{validationPlanId}", "{planId}" if variable == "{validationPlanId}" else "{validationPlanId}")
        matches = [r for r in routes if r["RouteKey"] in (key, alias)]
        require(len(matches) <= 1 and (not matches or matches[0]["RouteKey"] == key),
                "Ambiguous staging route: " + route)
        if matches:
            require(all(matches[0].get(k, [] if k == "AuthorizationScopes" else None) == v
                        for k, v in expected.items()), "Unexpected staging route protection: " + route)
            by_key[route] = matches[0]
    return by_key, variable, expected


def verify_staging_invoke_permission(session, function, api):
    policy = json.loads(session.client("lambda").get_policy(FunctionName=function)["Policy"])
    expected = f"arn:aws:execute-api:{REGION}:{ACCOUNT}:{api}/v1/*/api/v1/migrations*"
    require(any(statement.get("Effect") == "Allow"
                and statement.get("Principal") == {"Service": "apigateway.amazonaws.com"}
                and statement.get("Action") == "lambda:InvokeFunction"
                and any(condition.get("AWS:SourceArn") == expected
                        for condition in statement.get("Condition", {}).values())
                for statement in policy.get("Statement", [])),
            "Existing MigrationInvokePermission does not cover the five staging routes")


def staging_template(original, config, api, reference, routes, code):
    result = copy.deepcopy(original)
    resources = result["Resources"]
    props = resources["MigrationFunction"]["Properties"]
    live = config["Environment"]["Variables"]
    variables = props["Environment"]["Variables"]
    require(all(variables.get(flag) == live.get(flag) for flag in (*VALIDATOR_FLAGS, *STAGING_FLAGS)),
            "Live validator/staging flags differ from the managed template")
    require(all(live.get(flag) == "true" for flag in VALIDATOR_FLAGS)
            and live.get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2"
            and live.get("DB_NAME") == "navigan"
            and all(live.get(flag) in (None, "false") for flag in STAGING_FLAGS),
            "Staging release requires active scoped admission and initially disabled staging")
    by_key, variable, protection = staging_routes_by_key(routes, reference)
    props["Code"] = code
    variables.update(dict.fromkeys(STAGING_FLAGS, "true"))
    for route, logical in STAGING_ROUTE_IDS.items():
        if route in by_key:
            continue
        require(logical not in resources, "Staging route logical ID collision: " + logical)
        resources[logical] = {"Type": "AWS::ApiGatewayV2::Route", "Properties": {
            "ApiId": api, "RouteKey": route.replace("{validationPlanId}", variable), **protection}}
    return result


def package_staging_api(original, directory, source=ROOT):
    replacements = {PREFIX + module + ".py":
                    (source / "src" / (PREFIX + module + ".py")).read_bytes() for module in STAGING_API_MODULES}
    for name, content in replacements.items():
        ast.parse(content, filename=name)
    target = directory / "MigrationFunction-updated.zip"
    with zipfile.ZipFile(original) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
        names = old.namelist()
        require(len(set(names)) == len(names) and all(PREFIX + module + ".py" in names
                for module in ("handler", "validation_plans", "validation_preparation", "validation_contracts")),
                "Unexpected staging API baseline ZIP")
        for entry in old.infolist():
            if entry.filename.startswith(PREFIX) and entry.filename.endswith(".pyc") and (
                    Path(entry.filename).name.split(".", 1)[0] in STAGING_API_MODULES):
                continue
            new.writestr(entry, replacements.pop(entry.filename) if entry.filename in replacements else old.read(entry))
        for name, content in sorted(replacements.items()):
            new.writestr(name, content)
    with zipfile.ZipFile(target) as package:
        require(sum(entry.file_size for entry in package.infolist()) <= 250 * 1024 * 1024,
                "Lambda uncompressed package limit exceeded")
    return target


def package_scoped_validator(original, directory):
    replacements = {}
    for module in SCOPED_VALIDATOR_MODULES:
        name = PREFIX + module + ".py"
        content = (ROOT / "src" / name).read_bytes()
        ast.parse(content, filename=name)
        replacements[name] = content
    target = directory / "MigrationFunction-updated.zip"
    with zipfile.ZipFile(original) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
        entries = old.namelist()
        require(len(entries) == len(set(entries)), "Original Lambda package contains duplicate members")
        expected = set(replacements) - {PREFIX + "validation_registrations.py"}
        require(expected <= set(entries), "Expected validator modules are missing from the PROD baseline")
        for entry in old.infolist():
            name = entry.filename
            if name.startswith(PREFIX) and name.endswith(".pyc"):
                if Path(name).name.split(".", 1)[0] in SCOPED_VALIDATOR_MODULES:
                    continue
            new.writestr(entry, replacements.pop(name) if name in replacements else old.read(entry))
        for name, content in sorted(replacements.items()):
            new.writestr(name, content)
    with zipfile.ZipFile(target) as package:
        require(sum(entry.file_size for entry in package.infolist()) <= 250 * 1024 * 1024,
                "Lambda uncompressed package limit exceeded")
    return target


def package_api(original, directory, source=ROOT):
    prefix = source / "src" / PREFIX
    replacements = {PREFIX + p.name: p.read_bytes() for p in prefix.glob("*.py")}
    for required in ("handler.py", "service.py", "repository.py", "artifact_workspace.py", "workspace_export.py", "workspace_worker.py", "image_worker.py"):
        require(PREFIX + required in replacements, "Current source module is missing: " + required)
    github = "navigan/modules/cluster_management/github_app.py"
    replacements[github] = (source / "src" / github).read_bytes()
    for name, content in replacements.items():
        ast.parse(content, filename=name)
    wheel_dir = directory / "wheels"
    wheel_dir.mkdir()
    subprocess.check_call([sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:",
        "--platform", "manylinux2014_x86_64", "--python-version", "312", "--implementation", "cp", "--abi", "cp312",
        "--dest", str(wheel_dir), "PyYAML==6.0.2"])
    wheels = list(wheel_dir.glob("PyYAML-*.whl")) + list(wheel_dir.glob("pyyaml-*.whl"))
    require(len(wheels) == 1, "Expected one pinned Lambda-compatible PyYAML wheel")
    with zipfile.ZipFile(wheels[0]) as wheel:
        replacements.update({n: wheel.read(n) for n in wheel.namelist() if n.startswith(("yaml/", "_yaml/")) and not n.endswith("/")})
    target = directory / "MigrationFunction-updated.zip"
    with zipfile.ZipFile(original) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
        names = old.namelist()
        require(len(names) == len(set(names)), "Original Lambda package contains duplicate members")
        require(all(PREFIX + n in names for n in ("handler.py", "service.py", "repository.py")), "Unexpected original Lambda ZIP structure")
        for entry in old.infolist():
            if entry.filename.endswith(".pyc") and ("/migration_management/" in entry.filename or
                    ("/cluster_management/" in entry.filename and Path(entry.filename).name.startswith("github_app."))):
                continue
            content = replacements.pop(entry.filename, None)
            new.writestr(entry, old.read(entry.filename) if content is None else content)
        for name, content in sorted(replacements.items()):
            new.writestr(name, content)
    require(target.stat().st_size <= 250 * 1024 * 1024, "Updated package is unexpectedly large")
    with zipfile.ZipFile(target) as package:
        require(sum(p.file_size for p in package.infolist()) <= 250 * 1024 * 1024, "Lambda uncompressed package limit exceeded")
    return target


def upload(session, workspace, directory, name, content):
    sha = hashlib.sha256(content).hexdigest()
    key = f"deployment-packages/prod-migration-api/{sha}/{name}"
    result = session.client("s3").put_object(Bucket=workspace["WorkspaceBucketName"], Key=key, Body=content,
        ExpectedBucketOwner=ACCOUNT, ServerSideEncryption="aws:kms", SSEKMSKeyId=workspace["WorkspaceKmsKeyArn"])
    version = result.get("VersionId")
    require(version and version != "null", "Immutable versioned deployment upload required")
    code = {"S3Bucket": workspace["WorkspaceBucketName"], "S3Key": key, "S3ObjectVersion": version}
    url = f"https://{workspace['WorkspaceBucketName']}.s3.{REGION}.amazonaws.com/{key}?versionId={quote(version, safe='')}"
    return code, url


def references(value, logical):
    if isinstance(value, dict):
        if value.get("Ref") == logical:
            return True
        attribute = value.get("Fn::GetAtt")
        if (isinstance(attribute, list) and attribute and attribute[0] == logical) or (
                isinstance(attribute, str) and attribute.startswith(logical + ".")):
            return True
        sub = value.get("Fn::Sub")
        text = sub[0] if isinstance(sub, list) and sub else sub
        if isinstance(text, str) and re.search(r"\$\{" + re.escape(logical) + r"(?:\.|\})", text):
            return True
        return any(references(v, logical) for v in value.values())
    return isinstance(value, list) and any(references(v, logical) for v in value)


def unchanged_api_dependency(resource, before, proposed):
    """Permit dependency reevaluation only when the full resource definition is identical.

    CloudFormation can list Ref/GetAtt dependents as Modify even when their
    definitions are unchanged. This exception never covers Lambda/role changes,
    altered integration properties, unprotected routes or a different target.
    """
    logical = resource.get("LogicalResourceId")
    old = before["Resources"].get(logical)
    new = proposed["Resources"].get(logical)
    if not old or old != new or old.get("Type") != resource.get("ResourceType"):
        return False
    if resource.get("Action") != "Modify" or resource.get("Replacement", "False") != "False" or resource.get("ChangeSetId"):
        return False
    kind, props = old["Type"], old.get("Properties", {})
    if kind == "AWS::ApiGatewayV2::Integration":
        return logical == "MigrationIntegration" and props.get("IntegrationType") == "AWS_PROXY"
    if kind == "AWS::ApiGatewayV2::Route":
        return (props.get("AuthorizationType") == "JWT" and bool(props.get("AuthorizerId"))
                and references(props.get("Target"), "MigrationIntegration"))
    if kind == "AWS::Lambda::Permission":
        return (props.get("Action") == "lambda:InvokeFunction" and props.get("Principal") == "apigateway.amazonaws.com"
                and references(props.get("FunctionName"), "MigrationFunction"))
    return False


def inspect_plan(cfn, identifier, *, function_only=False, staging_only=False):
    root = cfn.describe_change_set(ChangeSetName=identifier)
    require(root.get("Status") == "CREATE_COMPLETE" and root.get("ExecutionStatus") == "AVAILABLE", "Change set is not executable")
    require(root.get("StackName") == PARENT, "Unexpected root stack")
    changes = all_items(cfn, "describe_change_set", "Changes", ChangeSetName=identifier)
    require(len(changes) == 1, "Root change set must modify only MigrationManagement")
    change = changes[0].get("ResourceChange", {})
    require(change.get("LogicalResourceId") == "MigrationManagement" and change.get("ResourceType") == "AWS::CloudFormation::Stack"
            and change.get("Action") == "Modify" and change.get("Replacement", "False") == "False", "Unrelated/destructive parent change rejected")
    nested = change.get("ChangeSetId")
    require(bool(nested), "Nested change-set details are required; no execution allowed")
    child = cfn.describe_change_set(ChangeSetName=nested)
    require(child.get("StackId", "").startswith(f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{PARENT}-MigrationManagement-"), "Unexpected nested change-set target")
    child_changes = all_items(cfn, "describe_change_set", "Changes", ChangeSetName=nested)
    require(bool(child_changes), "Nested change set has no inspectable changes")
    if function_only or staging_only:
        require(any(item.get("ResourceChange", {}).get("LogicalResourceId") == "MigrationFunction"
                    for item in child_changes), "Scoped validator plan must update the MigrationFunction")
    templates = None
    for item in child_changes:
        resource = item.get("ResourceChange", {})
        logical = resource.get("LogicalResourceId")
        if staging_only and logical in STAGING_ROUTE_IDS.values():
            require(resource.get("Action") == "Add", "Existing staging route must not be modified")
        if staging_only and logical not in {"MigrationFunction", *STAGING_ROUTE_IDS.values()}:
            require(resource.get("ResourceType") in {
                "AWS::ApiGatewayV2::Integration", "AWS::ApiGatewayV2::Route", "AWS::Lambda::Permission"},
                "Unrelated staging change rejected: " + str(logical))
        if (logical not in ALLOWED_CHILD or (staging_only and logical not in {"MigrationFunction", *STAGING_ROUTE_IDS.values()})) and resource.get("ResourceType") in {
                "AWS::ApiGatewayV2::Integration", "AWS::ApiGatewayV2::Route", "AWS::Lambda::Permission"}:
            if templates is None:
                templates = (
                    body(cfn.get_template(StackName=child["StackId"], TemplateStage="Processed")["TemplateBody"]),
                    body(cfn.get_template(StackName=child["StackId"], ChangeSetName=nested,
                                          TemplateStage="Processed")["TemplateBody"]),
                )
            require(unchanged_api_dependency(resource, *templates),
                    "Existing API dependency definition changed or is outside migration scope: " + str(logical))
            print(f"  Modify {logical} ({resource['ResourceType']}; unchanged dependency verified)")
            continue
        require(not function_only or logical == "MigrationFunction",
                "Scoped validator foundation changes only the MigrationFunction code")
        require(logical in ALLOWED_CHILD and resource.get("ResourceType") == ALLOWED_CHILD[logical], "Unexpected nested resource change: " + str(logical))
        require(resource.get("Action") in {"Add", "Modify"} and resource.get("Replacement", "False") == "False"
                and not resource.get("ChangeSetId"), "Nested deletion/replacement/import rejected")
        require(logical != "MigrationFunction" or resource.get("Action") == "Modify", "Existing MigrationFunction must not be recreated")
        print(f"  {resource['Action']} {logical} ({resource['ResourceType']})")
    return changes, child_changes


def stamp(stack):
    return str(stack.get("LastUpdatedTime") or stack["CreationTime"])


def repository_schedule(session):
    stack = PARENT + "-workspace-repositories"
    detail = session.client("cloudformation").describe_stack_resource(
        StackName=stack, LogicalResourceId="Poll",
    )["StackResourceDetail"]
    state = session.client("events").describe_rule(Name=detail["PhysicalResourceId"])["State"]
    require(state in {"ENABLED", "DISABLED"}, "Unexpected PROD repository collector schedule state")
    return state


def checkout_revision():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def prepare_collector_transition(session, original, package):
    workers = workspace_workers()
    workers.verify_package(package.read_bytes())
    name = PARENT + "-workspace-repositories"
    response = session.client("lambda").get_function(FunctionName=name)
    config = response["Configuration"]
    require(config["FunctionArn"] == f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}"
            and config.get("LastUpdateStatus") == "Successful", "Unexpected or unstable PROD repository collector")
    with urllib.request.urlopen(response["Code"]["Location"], timeout=60) as stream:
        raw = stream.read()
    require(base64.b64encode(hashlib.sha256(raw).digest()).decode() == config["CodeSha256"],
            "Live repository collector package checksum mismatch")
    with zipfile.ZipFile(original) as baseline:
        workers.verify_package(raw, baseline=baseline)
    return {"sourceRevision": checkout_revision(), "imageSourceSha": workers.collector_source_sha(),
            "repositoryRevision": config["RevisionId"], "repositoryCodeSha256": config["CodeSha256"],
            "repositorySchedule": repository_schedule(session)}


def verify_transition_checkout(transition):
    check_checkout()
    require(checkout_revision() == transition["sourceRevision"], "Checkout differs from reviewed transition")
    require(workspace_workers().collector_source_sha() == transition["imageSourceSha"],
            "Collector source differs from reviewed transition")


def verify_collector_transition(session, path):
    plan = json.loads(path.read_text())
    require(plan.get("format") == 1 and plan.get("account") == ACCOUNT and plan.get("region") == REGION
            and plan.get("workspaceLayoutVersion") == "2" and plan.get("collectorTransition"),
            "Expected reviewed PROD layout v2 collector transition plan")
    transition = plan["collectorTransition"]
    verify_transition_checkout(transition)
    verify_layout_ready(session)
    client = session.client("lambda")
    for name in (plan["function"], PARENT + "-workspace-repositories"):
        config = client.get_function_configuration(FunctionName=name)
        require(config["CodeSha256"] == plan["newCodeSha256"] and config.get("LastUpdateStatus") == "Successful",
                "Migration API and repository collector must both run the reviewed package")
        require(config["Environment"]["Variables"].get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2",
                "Migration API and repository collector must both use layout v2")
    require(repository_schedule(session) == transition["repositorySchedule"], "PROD repository schedule differs from review")
    print("PROD collector transition verified. Authenticated workflow smoke tests remain required.")



# Reviewed API-only package pair; existing Layout v2 writers are unchanged.
REVIEWED_LAYOUT2_PACKAGES = {
    ('11rXWDebT24giCxSlqsxf4Hi2697/521247LXPLfJY8=', '8UmIGeO2ybCg45xXZ38rO4e0R9Cj259npFyz8mYQmaU='): '4ec834af9762a5725bdb8cdb73242c3af7d0e5757bb6152134ff3fefac5615fb',
    ('8UmIGeO2ybCg45xXZ38rO4e0R9Cj259npFyz8mYQmaU=', 'eTmci7aF1DX9LtVT4T1O4HIkuOpTTK3fDQEByEeVpBg='): '4ec834af9762a5725bdb8cdb73242c3af7d0e5757bb6152134ff3fefac5615fb',
    # PR #42: the verified ZIP delta is limited to the three preview modules.
    ('74bGv26f+3oJZZW7a34EZShxxUJaiRiU9zWHCjN7has=',
     'Rsmxf/uS9xMSUjCqja3mJQ0pqoOQkslTHj39dzjfpTA='): 'edd57bb518f99a2d61f4758d5ef9c8b5085fef790d9d46d521410a5dc57a0c70',
    # PR #44: the verified ZIP delta is limited to the three storage-review API modules.
    ('Rsmxf/uS9xMSUjCqja3mJQ0pqoOQkslTHj39dzjfpTA=',
     'RKepfChWDv2e7872/lXDswyo6XS+yp+ctKCbH4gKP+I='): 'edd57bb518f99a2d61f4758d5ef9c8b5085fef790d9d46d521410a5dc57a0c70',
    # PR #46: the verified ZIP delta is limited to export and publication validation.
    ('RKepfChWDv2e7872/lXDswyo6XS+yp+ctKCbH4gKP+I=',
     'Mbx1SbLoLkThAxCch06UGPd6BEezPMeNIzEgi+KxnpU='): 'edd57bb518f99a2d61f4758d5ef9c8b5085fef790d9d46d521410a5dc57a0c70',
    # PR #49: the verified ZIP delta is limited to guided assessment API modules.
    ('Mbx1SbLoLkThAxCch06UGPd6BEezPMeNIzEgi+KxnpU=',
     '6w9itsqXg+4YCTfCl2kjwRjjSreOUA1YQtERCeQefP8='): 'edd57bb518f99a2d61f4758d5ef9c8b5085fef790d9d46d521410a5dc57a0c70',
    # PR #51: the verified ZIP delta is limited to the guided choices module.
    ('6w9itsqXg+4YCTfCl2kjwRjjSreOUA1YQtERCeQefP8=',
     'rDcGATW2jbXjI16F9cOugJIU/1e2KQ27WW6DN7aeaoI='): 'edd57bb518f99a2d61f4758d5ef9c8b5085fef790d9d46d521410a5dc57a0c70',
}


def scoped_validator_collector_sha():
    return REVIEWED_LAYOUT2_PACKAGES[(
        "6w9itsqXg+4YCTfCl2kjwRjjSreOUA1YQtERCeQefP8=", SCOPED_VALIDATOR_API_BASELINE,
    )]


def reviewed_collector_sha(plan, current):
    env = current.get("Environment", {}).get("Variables", {})
    if (env.get("MIGRATION_WORKSPACE_LAYOUT_VERSION") != "2"
            or plan.get("workspaceLayoutVersion") != "2"):
        return None
    return REVIEWED_LAYOUT2_PACKAGES.get((
        plan.get("originalCodeSha256"),
        plan.get("newCodeSha256"),
    ))


def verify_reviewed_artifact(session, cfn, plan, root_changes):
    nested = root_changes[0]["ResourceChange"]["ChangeSetId"]
    child = cfn.describe_change_set(ChangeSetName=nested)
    template = body(cfn.get_template(
        StackName=child["StackId"], ChangeSetName=nested,
        TemplateStage="Processed"
    )["TemplateBody"])
    properties = template["Resources"]["MigrationFunction"]["Properties"]
    require(properties["Environment"]["Variables"].get(
        "MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2",
        "Prepared workspace layout must remain v2")
    code = properties["Code"]
    if "scopedStagingRelease" in plan:
        settings = storage.preflight(session)
        require(settings["function"] == plan["function"], "Unexpected staging release function")
        _, config, api, reference, routes, _, _, current_template = runtime(session, settings)
        require(config["RevisionId"] == plan["revision"], "Migration API changed during staging preflight")
        verify_staging_invoke_permission(session, plan["function"], api)
        require(staging_template(current_template, config, api, reference, routes, code) == template,
                "Reviewed staging release changes only five protected routes, two flags and API code")
    if "scopedValidatorActivation" in plan:
        current_template = body(cfn.get_template(
            StackName=child["StackId"], TemplateStage="Processed")["TemplateBody"])
        require(scoped_activation_template(current_template) == template,
                "Prepared activation changes only validator dispatch flags")
    if "scopedValidatorFoundation" in plan:
        current_template = body(cfn.get_template(
            StackName=child["StackId"], TemplateStage="Processed")["TemplateBody"])
        require(scoped_validator_template(current_template, code) == template,
                "Scoped validator foundation changes only the MigrationFunction code")
    require(code.get("S3Bucket") == plan["workspaceBucket"]
            and code.get("S3ObjectVersion") not in (None, "", "null"),
            "Expected immutable reviewed API artifact")
    response = session.client("s3").get_object(
        Bucket=code["S3Bucket"], Key=code["S3Key"],
        VersionId=code["S3ObjectVersion"], ExpectedBucketOwner=ACCOUNT
    )
    digest = hashlib.sha256()
    with response["Body"] as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    require(base64.b64encode(digest.digest()).decode() == plan["newCodeSha256"],
            "Prepared API artifact differs from reviewed package")


def execute(session, path):
    plan = json.loads(path.read_text())
    require(plan.get("format") == 1 and plan.get("account") == ACCOUNT and plan.get("region") == REGION, "Invalid PROD release plan")
    require(str(plan.get("changeSet", "")).startswith(f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:changeSet/"), "Unexpected change-set ARN")
    require(session.client("sts").get_caller_identity()["Account"] == ACCOUNT, "Unexpected AWS account")
    cfn = session.client("cloudformation")
    parent = cfn.describe_stacks(StackName=PARENT)["Stacks"][0]
    require(parent["StackStatus"] in storage.STABLE and stamp(parent) == plan["parentStamp"], "Parent stack changed since preparation")
    current = session.client("lambda").get_function_configuration(FunctionName=plan["function"])
    require(current["FunctionArn"].startswith(f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{PARENT}-"), "Unexpected Lambda target")
    require(current["RevisionId"] == plan["revision"] and current["CodeSha256"] == plan["originalCodeSha256"], "Production API changed since preparation")
    activation = plan.get("scopedValidatorActivation")
    if "scopedStagingRelease" in plan:
        require(not activation and not any(key in plan for key in (
            "scopedValidatorFoundation", "collectorTransition", "admissionTargetId")),
            "Conflicting PROD staging release modes")
    root_changes, _ = (inspect_plan(cfn, plan["changeSet"], function_only=True)
                       if activation or "scopedValidatorFoundation" in plan else inspect_plan(cfn, plan["changeSet"], staging_only=True)
                       if "scopedStagingRelease" in plan else inspect_plan(cfn, plan["changeSet"]))
    transition = plan.get("collectorTransition")
    if activation:
        require(not transition and "scopedValidatorFoundation" not in plan
                and "admissionTargetId" not in plan, "Conflicting validator release modes")
        check_checkout(scoped_validator=True)
        require(activation["sourceRevision"] == checkout_revision()
                and plan["newCodeSha256"] == plan["originalCodeSha256"],
                "Activation checkout or reviewed code differs")
        settings = storage.preflight(session)
        require(settings["function"] == plan["function"], "Unexpected activation function")
        _, config, _, reference, routes, _, _, _ = runtime(session, settings)
        require(config["RevisionId"] == current["RevisionId"], "Production API changed during preflight")
        env = verify_activation_baseline(config, activation["foundation"])
        verify_activation_routes(routes, reference)
        database = scoped_validator_database(session, env["DB_SECRET_ARN"])
        require(database == activation["database"] and not database["pending"]
                and not database["missingGroupRoles"], "Production database changed since activation preparation")
        registration = activation["registration"]
        require(activation_registration(session, env["DB_SECRET_ARN"], registration["targetId"],
                                        registration["namespace"]) == registration,
                "Pilot registration changed since activation preparation")
        verify_reviewed_artifact(session, cfn, plan, root_changes)
        verify_layout_ready(session, expected_collector_sha=scoped_validator_collector_sha())
        expected_activation_env = {**env, **dict.fromkeys(VALIDATOR_FLAGS, "true")}
    elif "scopedValidatorFoundation" in plan:
        check_checkout(scoped_validator=True)
        require(plan["scopedValidatorFoundation"]["sourceRevision"] == checkout_revision(),
                "Scoped validator release checkout changed since preparation")
        env = current.get("Environment", {}).get("Variables", {})
        require_validator_dispatch_disabled(env)
        require(current["CodeSha256"] == SCOPED_VALIDATOR_API_BASELINE
                and env.get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2"
                and plan.get("workspaceLayoutVersion") == "2" and env.get("DB_NAME") == "navigan",
                "Unexpected scoped validator production baseline")
        database = scoped_validator_database(session, env["DB_SECRET_ARN"])
        require(database["migrations"] == plan["scopedValidatorFoundation"]["database"]["migrations"]
                and not database["pending"] and not database["missingGroupRoles"],
                "Apply the separately approved scoped validator database plan before the API update")
        verify_reviewed_artifact(session, cfn, plan, root_changes)
        verify_layout_ready(session, expected_collector_sha=scoped_validator_collector_sha())
    elif "scopedStagingRelease" in plan:
        check_staging_checkout()
        require(not transition and plan["scopedStagingRelease"]["sourceRevision"] == checkout_revision()
                and plan.get("workspaceLayoutVersion") == "2", "Reviewed staging release checkout differs")
        env = current.get("Environment", {}).get("Variables", {})
        require(staging_database(session, env["DB_SECRET_ARN"]) == plan["scopedStagingRelease"]["database"],
                "Staging database changed since preparation")
        verify_reviewed_artifact(session, cfn, plan, root_changes)
        require(staging_collector_baseline(session, plan["function"], current)
                == plan["scopedStagingRelease"]["collectorPackages"],
                "Collector package changed since staging preparation")
        expected_staging_env = {**env, **dict.fromkeys(STAGING_FLAGS, "true")}
    elif transition is not None:
        require(plan.get("workspaceLayoutVersion") == "2" and
                current.get("Environment", {}).get("Variables", {}).get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2",
                "Collector transition requires existing layout v2")
        verify_transition_checkout(transition)
        require(repository_schedule(session) == transition["repositorySchedule"],
                "PROD repository schedule changed since transition preparation")
        verify_reviewed_artifact(session, cfn, plan, root_changes)
        verify_layout_ready(session, expected_collector_sha=transition["imageSourceSha"], expected_lambda_packages={
            plan["function"]: (plan["revision"], plan["originalCodeSha256"]),
            PARENT + "-workspace-repositories": (transition["repositoryRevision"], transition["repositoryCodeSha256"]),
        })
    elif plan.get('workspaceLayoutVersion') == '2':
        reviewed_sha = reviewed_collector_sha(plan, current)
        if reviewed_sha:
            check_checkout()
            verify_reviewed_artifact(session, cfn, plan, root_changes)
            verify_layout_ready(session, expected_collector_sha=reviewed_sha)
        else:
            verify_layout_ready(session)
    cfn.execute_change_set(ChangeSetName=plan["changeSet"])
    print("Waiting for scoped production migration API update", flush=True)
    cfn.get_waiter("stack_update_complete").wait(StackName=PARENT, WaiterConfig={"Delay": 10, "MaxAttempts": 180})
    current = session.client("lambda").get_function_configuration(FunctionName=plan["function"])
    require(current["CodeSha256"] == plan["newCodeSha256"] and current.get("LastUpdateStatus") == "Successful", "Deployed API package does not match release")
    env = current.get("Environment", {}).get("Variables", {})
    require(env.get("DB_NAME") == "navigan" and env.get("MIGRATION_SOURCE_FIRST_ENABLED") == "true"
            and env.get("MIGRATION_WORKSPACE_BUCKET") == plan["workspaceBucket"], "Production API configuration verification failed")
    if plan.get('workspaceLayoutVersion') is not None:
        require(env.get('MIGRATION_WORKSPACE_LAYOUT_VERSION')==plan['workspaceLayoutVersion'],'Deployed workspace layout does not match release plan')
    if "scopedStagingRelease" in plan:
        require(env == expected_staging_env, "Deployed staging environment differs from the plan")
        settings = storage.preflight(session)
        _, _, _, reference, routes, _, _, _ = runtime(session, settings)
        require(set(staging_routes_by_key(routes, reference)[0]) == set(STAGING_ROUTES),
                "Not all five JWT staging routes are live")
    if activation:
        require(env == expected_activation_env, "Deployed registry activation flags do not match the plan")
    if "scopedValidatorFoundation" in plan:
        require_validator_dispatch_disabled(env)
    if plan.get("admissionTargetId"):
        require(env.get("MIGRATION_EKS_ADMISSION_TARGET_ID") == plan["admissionTargetId"]
                and env.get("MIGRATION_EKS_ADMISSION_ENABLED") == "true"
                and env.get("MIGRATION_RUNTIME_VALIDATION_ENABLED") == "true",
                "PROD admission configuration differs from the reviewed release plan")
    print("PROD migration API deployed. Collectors, source agents and frontend have not been updated. Authenticated workflow smoke tests remain required.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="navigan")
    parser.add_argument("--workspace-layout-version",choices=("1","2"),help="Stage code with 1; activate 2 only after both collectors and storage permissions are upgraded")
    parser.add_argument("--admission-target-id", help="Registered CLU ID covered by the reviewed PROD validator release")
    parser.add_argument("--scoped-validator-foundation", action="store_true",
                        help="Review PROD validator prerequisites or prepare an API change set with dispatch disabled")
    parser.add_argument("--scoped-validator-activation", type=Path, metavar="FOUNDATION_PLAN",
                        help="Review or prepare the production registry activation using the deployed foundation plan")
    parser.add_argument("--scoped-staging-release", action="store_true",
                        help="Prepare migration 039/040 API code and five JWT routes after database and worker release gates")
    parser.add_argument("--pilot-target-id", help="Reviewed registered target for activation")
    parser.add_argument("--pilot-namespace", help="Single reviewed workload namespace for activation")
    parser.add_argument("--collector-transition", action="store_true", help="Pin live collector baselines during layout v2 preparation")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--execute", type=Path, metavar="PLAN")
    mode.add_argument("--verify-collector-transition", type=Path, metavar="PLAN")
    args = parser.parse_args()
    if args.admission_target_id and (args.execute or args.verify_collector_transition or not re.fullmatch(r"CLU-[a-f0-9]{32}", args.admission_target_id)):
        parser.error("--admission-target-id requires a registered CLU ID during release preparation")
    if args.collector_transition and (not args.prepare or args.workspace_layout_version is not None or args.admission_target_id):
        parser.error("--collector-transition requires --prepare with the existing layout and admission settings")
    if args.scoped_validator_foundation and any((
            args.execute, args.verify_collector_transition, args.collector_transition,
            args.admission_target_id, args.workspace_layout_version)):
        parser.error("--scoped-validator-foundation requires the existing layout and disabled admission")
    if args.scoped_validator_activation:
        if any((args.execute, args.verify_collector_transition, args.collector_transition,
                args.scoped_validator_foundation, args.admission_target_id, args.workspace_layout_version)):
            parser.error("Scoped activation requires the existing production foundation configuration")
        if (not re.fullmatch(r"CLU-[a-f0-9]{32}", args.pilot_target_id or "")
                or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", args.pilot_namespace or "")
                or args.pilot_namespace.startswith("kube-") or args.pilot_namespace == "default"):
            parser.error("Scoped activation requires a registered pilot target and workload namespace")
    elif args.pilot_target_id or args.pilot_namespace:
        parser.error("Pilot selectors require --scoped-validator-activation")
    if args.scoped_staging_release and any((args.execute, args.verify_collector_transition,
            args.collector_transition, args.scoped_validator_foundation, args.scoped_validator_activation,
            args.admission_target_id, args.workspace_layout_version)):
        parser.error("Scoped staging requires the existing scoped validator, layout and database")
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if args.execute:
        execute(session, args.execute)
        return 0
    if args.verify_collector_transition:
        verify_collector_transition(session, args.verify_collector_transition)
        return 0
    if args.scoped_staging_release:
        check_staging_checkout()
    elif args.scoped_validator_foundation or args.scoped_validator_activation:
        check_checkout(scoped_validator=True)
    else:
        check_checkout()
    settings = storage.preflight(session)
    workspace = storage.verify_storage(session, "artifact-workspace")
    parent, config, api, reference, routes, env, root, child = runtime(session, settings)
    if args.collector_transition:
        require(env.get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2", "Collector transition requires existing layout v2")
    if args.workspace_layout_version is not None:
        if args.workspace_layout_version == "2":
            verify_layout_ready(session)
        env["MIGRATION_WORKSPACE_LAYOUT_VERSION"] = args.workspace_layout_version
    if args.admission_target_id:
        require(env.get("MIGRATION_TARGET_PREPARATION_ENABLED") == "true",
                "Expected the existing PROD target preparation configuration")
        env.update(MIGRATION_RUNTIME_VALIDATION_ENABLED="true", MIGRATION_EKS_ADMISSION_ENABLED="true",
                   MIGRATION_EKS_ADMISSION_TARGET_ID=args.admission_target_id)
    database = None
    if args.scoped_validator_foundation:
        require_validator_dispatch_disabled(env)
        require(config["CodeSha256"] == SCOPED_VALIDATOR_API_BASELINE
                and env.get("MIGRATION_WORKSPACE_LAYOUT_VERSION") == "2",
                "Unexpected scoped validator production baseline")
        database = scoped_validator_database(session, env["DB_SECRET_ARN"])
        verify_layout_ready(session, expected_collector_sha=scoped_validator_collector_sha())
        print("Scoped validator database plan: " + json.dumps(database))
    activation = None
    if args.scoped_validator_activation:
        foundation = json.loads(args.scoped_validator_activation.read_text())
        env = verify_activation_baseline(config, foundation)
        verify_activation_routes(routes, reference)
        database = scoped_validator_database(session, env["DB_SECRET_ARN"])
        require(not database["pending"] and not database["missingGroupRoles"]
                and database["migrations"] == foundation["scopedValidatorFoundation"]["database"]["migrations"],
                "Production database foundation is incomplete or differs from the reviewed release")
        registration = activation_registration(session, env["DB_SECRET_ARN"],
                                               args.pilot_target_id, args.pilot_namespace)
        verify_layout_ready(session, expected_collector_sha=scoped_validator_collector_sha())
        foundation_keys = ("format", "account", "region", "workspaceLayoutVersion", "originalCodeSha256",
                           "newCodeSha256", "function", "scopedValidatorFoundation")
        activation = {"sourceRevision": checkout_revision(), "registration": registration,
                      "database": database, "foundation": {key: foundation[key] for key in foundation_keys}}
        print("Reviewed scoped validator registration: " + json.dumps(registration))
    placeholder = {"S3Bucket": "preflight"}
    staging = None
    if args.scoped_staging_release:
        staging_template(child, config, api, reference, routes, placeholder)
        verify_staging_invoke_permission(session, settings["function"], api)
        staging = {"sourceRevision": checkout_revision(), "database": staging_database(session, env["DB_SECRET_ARN"])}
        staging["collectorPackages"] = staging_collector_baseline(session, settings["function"], config)
        print("Verified staging database and protected route plan: " + json.dumps(staging))
    elif activation:
        scoped_activation_template(child)
    elif args.scoped_validator_foundation:
        scoped_validator_template(child, placeholder)
    else:
        policy = policy_document(session, env)
        # Detect route/policy collisions before any uploads or change-set writes.
        child_template(child, config, api, reference, routes, env, workspace, placeholder, policy)
        if POLICY not in child["Resources"]:
            names = [name for page in session.client("iam").get_paginator("list_role_policies").paginate(RoleName=settings["role"])
                     for name in page["PolicyNames"]]
            require(POLICY_NAME not in names, "An unmanaged policy has the reserved release name; do not overwrite it")
    print("PROD database, storage, API identity and JWT reference verified")
    print("GitHub App configuration: " + ("present" if env.get("GITHUB_APP_ID") and env.get("GITHUB_APP_PRIVATE_KEY_SECRET_ARN") else "missing; configure before repository collection"))
    if not args.prepare:
        print("Read-only readiness check passed. Use --prepare to create a scoped, unexecuted change set.")
        return 0
    directory = Path(tempfile.mkdtemp(prefix="navigan-prod-migration-api-"))
    directory.chmod(0o700)
    print("Private rollback/release record: " + str(directory), flush=True)
    for name, value in (("parent-original-template.json", root), ("migration-original-template.json", child), ("MigrationFunction-original-configuration.json", config)):
        (directory / name).write_text(json.dumps(value, indent=2))
    transition = None
    if activation:
        updated_child = scoped_activation_template(child)
        new_checksum = config["CodeSha256"]
    else:
        deployed = session.client("lambda").get_function(FunctionName=settings["function"])
        require(deployed["Configuration"]["RevisionId"] == config["RevisionId"], "API changed before package download")
        original = directory / "MigrationFunction-original.zip"
        with urllib.request.urlopen(deployed["Code"]["Location"], timeout=60) as response, original.open("wb") as stream:
            shutil.copyfileobj(response, stream)
        require(base64.b64encode(hashlib.sha256(original.read_bytes()).digest()).decode() == config["CodeSha256"], "Downloaded original package checksum mismatch")
        package = (package_scoped_validator(original, directory) if args.scoped_validator_foundation
                   else package_staging_api(original, directory) if staging
                   else package_api(original, directory))
        transition = prepare_collector_transition(session, original, package) if args.collector_transition else None
        code, _ = upload(session, workspace, directory, "migration-api.zip", package.read_bytes())
        updated_child = (scoped_validator_template(child, code) if args.scoped_validator_foundation
                         else staging_template(child, config, api, reference, routes, code) if staging
                         else child_template(child, config, api, reference, routes, env, workspace, code, policy))
        new_checksum = base64.b64encode(hashlib.sha256(package.read_bytes()).digest()).decode()
    _, child_url = upload(session, workspace, directory, "migration-template.json", json.dumps(updated_child).encode())
    updated_root = parent_template(root, child_url)
    _, root_url = upload(session, workspace, directory, "parent-template.json", json.dumps(updated_root).encode())
    for name, value in (("migration-updated-template.json", updated_child), ("parent-updated-template.json", updated_root)):
        (directory / name).write_text(json.dumps(value, indent=2))
    request = dict(StackName=PARENT, ChangeSetName="navigan-prod-migration-api-" + uuid.uuid4().hex[:16], ChangeSetType="UPDATE",
        TemplateURL=root_url, IncludeNestedStacks=True, Capabilities=["CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"],
        Parameters=[{"ParameterKey": p["ParameterKey"], "UsePreviousValue": True} for p in parent.get("Parameters", [])])
    if parent.get("RoleARN"):
        request["RoleARN"] = parent["RoleARN"]
    cfn = session.client("cloudformation")
    identifier = cfn.create_change_set(**request)["Id"]
    print("Prepared change set: " + identifier, flush=True)
    cfn.get_waiter("change_set_create_complete").wait(ChangeSetName=identifier, WaiterConfig={"Delay": 5, "MaxAttempts": 180})
    root_changes, child_changes = (inspect_plan(cfn, identifier, function_only=True)
                                   if activation or args.scoped_validator_foundation else inspect_plan(cfn, identifier, staging_only=True)
                                   if staging else inspect_plan(cfn, identifier))
    plan = {"format": 1, "account": ACCOUNT, "region": REGION, "changeSet": identifier, "parentStamp": stamp(parent),
            "function": settings["function"], "revision": config["RevisionId"], "originalCodeSha256": config["CodeSha256"],
            "newCodeSha256": new_checksum,
            "workspaceBucket": workspace["WorkspaceBucketName"], "rootChanges": root_changes, "migrationChanges": child_changes,
            "workspaceLayoutVersion":env.get('MIGRATION_WORKSPACE_LAYOUT_VERSION')}
    if staging:
        plan["scopedStagingRelease"] = staging
        verify_reviewed_artifact(session, cfn, plan, root_changes)
    if activation:
        plan["scopedValidatorActivation"] = activation
    if args.scoped_validator_foundation:
        plan["scopedValidatorFoundation"] = {"sourceRevision": checkout_revision(), "database": database}
    if args.admission_target_id:
        plan["admissionTargetId"] = args.admission_target_id
    if transition is not None:
        plan["collectorTransition"] = transition
    path = directory / "release-plan.json"
    path.write_text(json.dumps(plan, indent=2))
    print("Scoped API change set validated; not executed. Release plan: " + str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
