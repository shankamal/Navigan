#!/usr/bin/env python3
"""Prepare an immutable PROD frontend image/task; execute only the saved release plan.

Default: read-only readiness check. --prepare exports committed frontend source,
builds/pushes its image and registers a task revision without changing the service.
Portable releases remain main-only unless --source-branch explicitly names the
published feature/* branch being prepared for pre-merge production validation.
--execute PLAN verifies the task diff and current baseline, then updates only the
Navigan frontend service. Existing API/auth/network/IAM settings are preserved.
"""
from __future__ import annotations

import argparse
import base64
import copy
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import uuid

import boto3

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("frontend_prod_storage", ROOT / "scripts/deploy-migration-storage-prod.py")
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)
ACCOUNT, REGION = storage.ACCOUNT, storage.REGION
CLUSTER = "navigan-frontend-Cluster-bw32Pkwxn8Cs"
SERVICE = "navigan-frontend-Service-vMtHq9h7A9mz"
FAMILY = "navigan-frontend-TaskDefinition-j9W80aX9PBkf"
CONTAINER = "frontend"
REPOSITORY = "navigan/frontend"
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
IMAGE_PREFIX = REGISTRY + "/" + REPOSITORY
APP_URL = "https://navigan.click"
FLAG = "MIGRATION_SOURCE_FIRST_ENABLED"


def require(condition, message):
    storage.require(condition, message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def aws_record_default(value):
    """Preserve AWS response timestamps in archival records only."""
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def read_service(ecs):
    result = ecs.describe_services(cluster=CLUSTER, services=[SERVICE])
    require(not result.get("failures") and len(result.get("services", [])) == 1, "Navigan frontend service was not found")
    service = result["services"][0]
    require(service.get("serviceName") == SERVICE and service.get("status") == "ACTIVE", "Unexpected/inactive frontend service")
    require(service.get("clusterArn", "").startswith(f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/{CLUSTER}"), "Unexpected frontend cluster account/region")
    require(service.get("deploymentController", {}).get("type", "ECS") == "ECS", "Expected the existing rolling ECS deployment controller")
    return service


def stable(service):
    deployments = service.get("deployments", [])
    return (service.get("desiredCount", 0) > 0 and service.get("runningCount") == service["desiredCount"]
            and service.get("pendingCount", 0) == 0 and len(deployments) == 1
            and deployments[0].get("status") == "PRIMARY" and deployments[0].get("rolloutState") == "COMPLETED")


def wait_for_retained_service(ecs, expected_task, *, attempts=24, delay=5):
    """Wait through ECS event propagation until one completed expected deployment remains."""
    current = None
    for attempt in range(attempts):
        current = read_service(ecs)
        if stable(current):
            require(current["taskDefinition"] == expected_task,
                    "Service did not retain the requested revision; inspect rollout/rollback events")
            return current
        expected = next((item for item in current.get("deployments", [])
                         if item.get("taskDefinition") == expected_task), None)
        if expected and expected.get("rolloutState") == "FAILED":
            reason = expected.get("rolloutStateReason") or "ECS reported a failed deployment"
            raise RuntimeError("Service did not retain the requested revision: " + reason)
        if attempt + 1 < attempts:
            time.sleep(delay)
    raise RuntimeError("Service did not reach one completed requested revision; inspect rollout events")


def environment(container):
    values = container.get("environment", [])
    result = {p["name"]: p["value"] for p in values}
    require(len(result) == len(values), "Duplicate frontend environment names require review")
    return result


def container(task):
    matches = [c for c in task.get("containerDefinitions", []) if c.get("name") == CONTAINER]
    require(len(matches) == 1, "Expected exactly one frontend container")
    return matches[0]


def normalize(request):
    result = copy.deepcopy(request)
    frontend = container(result)
    environment(frontend)  # Duplicate names have order-dependent behavior; reject them.
    if "environment" in frontend:
        frontend["environment"].sort(key=lambda item: item["name"])
    if "tags" in result:
        result["tags"].sort(key=lambda item: item["key"])
    return result


def task_request(task, tags, accepted):
    require(task.get("family") == FAMILY, "Unexpected frontend task family")
    request = {k: copy.deepcopy(v) for k, v in task.items() if k in accepted and k != "tags"}
    user_tags = [copy.deepcopy(t) for t in tags if not t["key"].startswith("aws:")]
    if user_tags:
        request["tags"] = user_tags
    return normalize(request)


def candidate_request(original, image, public=None):
    require(bool(re.fullmatch(re.escape(IMAGE_PREFIX) + r"@sha256:[a-f0-9]{64}", image)), "Use an immutable image from the PROD frontend repository")
    result = copy.deepcopy(original)
    frontend = container(result)
    current = environment(frontend)
    require(current.get("NODE_ENV", "production") == "production", "Do not run a development server in production")
    frontend["image"] = image
    values = frontend.setdefault("environment", [])
    if public is not None:
        desired = runtime_public_config(public)
        aliases = set(desired) | {key.replace("NAVIGAN_PUBLIC_", "NEXT_PUBLIC_", 1) for key in desired}
        require(not any(item.get("name") in aliases for item in frontend.get("secrets", [])),
                "Public login/app settings are supplied as ECS secrets; inspect before changing their binding")
        for key, value in desired.items():
            aliases = (key, key.replace("NAVIGAN_PUBLIC_", "NEXT_PUBLIC_", 1))
            require(all(current.get(alias, value) == value for alias in aliases),
                    "Existing frontend public identity/app setting conflicts with verified PROD configuration")
            existing = next((item for item in values if item["name"] == key), None)
            if existing:
                existing["value"] = value
            else:
                values.append({"name": key, "value": value})
        return result
    existing = next((p for p in values if p["name"] == FLAG), None)
    if existing:
        existing["value"] = "true"
    else:
        values.append({"name": FLAG, "value": "true"})
    return result


def public_config(parameters, hostname):
    require(hostname == "navigan.click", "Unexpected production frontend hostname")
    issuer, client = parameters.get("JwtIssuer", ""), parameters.get("JwtAudience", "")
    require(bool(re.fullmatch(r"https://cognito-idp\.ap-south-1\.amazonaws\.com/(ap-south-1_[A-Za-z0-9]+)", issuer)), "Invalid production Cognito issuer")
    require(bool(re.fullmatch(r"[A-Za-z0-9]{10,128}", client)), "Expected one exact public Cognito client ID without whitespace")
    pool = issuer.rsplit("/", 1)[-1]
    require(parameters.get("IdentityUserPoolId", pool) == pool, "Cognito pool references disagree")
    return {"NEXT_PUBLIC_OIDC_AUTHORITY": issuer, "NEXT_PUBLIC_OIDC_CLIENT_ID": client, "NEXT_PUBLIC_APP_URL": APP_URL}


def runtime_public_config(public):
    require(set(public) == {"NEXT_PUBLIC_OIDC_AUTHORITY", "NEXT_PUBLIC_OIDC_CLIENT_ID", "NEXT_PUBLIC_APP_URL"},
            "Unexpected public runtime configuration keys")
    require(public["NEXT_PUBLIC_APP_URL"] == APP_URL, "Unexpected production application URL")
    expected = public_config({"JwtIssuer": public["NEXT_PUBLIC_OIDC_AUTHORITY"],
                              "JwtAudience": public["NEXT_PUBLIC_OIDC_CLIENT_ID"]}, "navigan.click")
    return {key.replace("NEXT_PUBLIC_", "NAVIGAN_PUBLIC_", 1): value for key, value in expected.items()}


def portable_source():
    return (ROOT / "frontend/src/shared/config/public-config.ts").exists()


def check_checkout(source_branch=None):
    branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True).strip()
    portable = portable_source()
    expected_branch = "main" if portable else storage.BRANCH
    if source_branch is not None:
        require(portable, "Feature-branch frontend releases require the portable frontend source")
        require(bool(re.fullmatch(r"feature/[A-Za-z0-9][A-Za-z0-9._/-]*", source_branch))
                and ".." not in source_branch and "//" not in source_branch,
                "Source branch must be an explicit feature/* branch")
        expected_branch = source_branch
    require(branch == expected_branch,
            f"Check out the exact release source branch {expected_branch}")
    if portable:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        remote_ref = f"refs/remotes/origin/{expected_branch}"
        try:
            remote = subprocess.check_output(["git", "rev-parse", remote_ref], cwd=ROOT, text=True).strip()
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"Fetch the exact remote release branch origin/{expected_branch}") from exc
        require(head == remote,
                f"Fetch/push {expected_branch} first; local branch must match origin/{expected_branch}")
    # Build git archive, never the working tree: preserve generated next-env.d.ts and local files.
    paths = ["frontend/src", "frontend/public", "frontend/package.json", "frontend/package-lock.json", "frontend/Dockerfile",
             "frontend/.dockerignore", "frontend/next.config.ts", "frontend/tsconfig.json", "scripts/deploy-frontend-prod.py",
             "scripts/verify-frontend-artifact.py", "scripts/build-release.py", "scripts/release_common.py",
             "scripts/release_database.py", "scripts/plan-release.py", "scripts/deploy-migration-storage-prod.py"]
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--", *paths], cwd=ROOT, text=True)
    require(not dirty.strip(), "Review/commit local frontend release-source edits first; no files were discarded")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def verify_api_target(session, current, expected):
    """Accept the retained PROD endpoint or its verified custom-domain mapping."""
    if current == expected:
        return
    require(current == "https://api.navigan.click/api/v1", "Frontend API target is not an approved PROD URL")
    match = re.fullmatch(r"https://([a-z0-9]+)\.execute-api\.ap-south-1\.amazonaws\.com/v1/api/v1", expected)
    require(match is not None, "Expected PROD API identity is invalid")
    gateway = session.client("apigatewayv2")
    domain = gateway.get_domain_name(DomainName="api.navigan.click")
    configs = domain.get("DomainNameConfigurations", [])
    require(len(configs) == 1 and all(configs[0].get(k) == v for k, v in (
        ("EndpointType", "REGIONAL"), ("SecurityPolicy", "TLS_1_2"), ("DomainNameStatus", "AVAILABLE"))), "PROD API domain is not available with regional TLS")
    mappings, token = [], None
    while True:
        page = gateway.get_api_mappings(DomainName="api.navigan.click", **({"NextToken": token} if token else {}))
        mappings.extend(page.get("Items", []))
        token = page.get("NextToken")
        if not token:
            break
    require(len(mappings) == 1 and mappings[0].get("ApiId") == match[1] and mappings[0].get("Stage") == "v1"
            and not mappings[0].get("ApiMappingKey"), "Custom domain must map only to the same existing PROD API/v1 stage")


def backend_readiness(session):
    settings = storage.preflight(session)
    workspace = storage.verify_storage(session, "artifact-workspace")
    env = session.client("lambda").get_function_configuration(FunctionName=settings["function"]).get("Environment", {}).get("Variables", {})
    require(env.get("MIGRATION_SOURCE_FIRST_ENABLED") == "true" and env.get("MIGRATION_WORKSPACE_BUCKET") == workspace["WorkspaceBucketName"],
            "Production migration API is not ready for the new UI")
    cfn = session.client("cloudformation")
    repo = cfn.describe_stacks(StackName=storage.PARENT + "-workspace-repositories")["Stacks"][0]
    outputs = {p["OutputKey"]: p["OutputValue"] for p in repo.get("Outputs", [])}
    require(session.client("events").describe_rule(Name=outputs["ScheduleName"])["State"] == "ENABLED", "Repository collector schedule must be enabled")
    image = cfn.describe_stacks(StackName=storage.PARENT + "-workspace-images")["Stacks"][0]
    params = {p["ParameterKey"]: p["ParameterValue"] for p in image.get("Parameters", [])}
    outputs = {p["OutputKey"]: p["OutputValue"] for p in image.get("Outputs", [])}
    cluster = params["ClusterArn"]
    require(cluster.startswith(f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/{storage.PARENT}-workspace-image-runtime-"), "Unexpected collector cluster")
    service = session.client("ecs").describe_services(cluster=cluster, services=[outputs["WorkerServiceName"]])
    require(not service.get("failures") and len(service.get("services", [])) == 1, "Image worker service is missing")
    require(stable(service["services"][0]), "Image collector must be running/stable before frontend promotion")


def readiness(session, *, check_dependencies=True):
    require(session.client("sts").get_caller_identity()["Account"] == ACCOUNT, "Unexpected AWS account")
    if check_dependencies:
        backend_readiness(session)
    cfn, ecs = session.client("cloudformation"), session.client("ecs")
    service = read_service(ecs)
    require(stable(service), "Current frontend must be stable before release preparation")
    described = ecs.describe_task_definition(taskDefinition=service["taskDefinition"], include=["TAGS"])
    task = described["taskDefinition"]
    require(task.get("runtimePlatform", {}).get("cpuArchitecture", "X86_64") == "X86_64", "Expected existing x86_64 frontend")
    accepted = ecs.meta.service_model.operation_model("RegisterTaskDefinition").input_shape.members
    original = task_request(task, described.get("tags", []), accepted)
    env = environment(container(original))
    parent = cfn.describe_stacks(StackName=storage.PARENT)["Stacks"][0]
    params = {p["ParameterKey"]: p["ParameterValue"] for p in parent.get("Parameters", [])}
    frontend = cfn.describe_stacks(StackName="navigan-frontend")["Stacks"][0]
    front_params = {p["ParameterKey"]: p["ParameterValue"] for p in frontend.get("Parameters", [])}
    public = public_config(params, front_params.get("FrontendHostname", ""))
    client = session.client("cognito-idp").describe_user_pool_client(UserPoolId=params["JwtIssuer"].rsplit("/", 1)[-1],
        ClientId=public["NEXT_PUBLIC_OIDC_CLIENT_ID"])["UserPoolClient"]
    require(client.get("ClientId") == public["NEXT_PUBLIC_OIDC_CLIENT_ID"] and not client.get("ClientSecret"), "Expected an existing public production Cognito client")
    nested = cfn.describe_stack_resource(StackName=storage.PARENT, LogicalResourceId="MigrationManagement")["StackResourceDetail"]["PhysicalResourceId"]
    nested_params = {p["ParameterKey"]: p["ParameterValue"] for p in cfn.describe_stacks(StackName=nested)["Stacks"][0].get("Parameters", [])}
    expected = f"https://{nested_params['ApiId']}.execute-api.{REGION}.amazonaws.com/v1/api/v1"
    current = env.get("NAVIGAN_API_ORIGIN", "").rstrip("/") + "/" + env.get("NAVIGAN_API_BASE_PATH", "").strip("/")
    verify_api_target(session, current, expected)
    ecr = session.client("ecr").describe_repositories(repositoryNames=[REPOSITORY])["repositories"][0]
    require(ecr.get("repositoryUri") == IMAGE_PREFIX, "Unexpected frontend image repository")
    return service, described, original, public


def runtime_digests(ecr, digest):
    response = ecr.batch_get_image(repositoryName=REPOSITORY, imageIds=[{"imageDigest": digest}])
    images = response.get("images", [])
    require(not response.get("failures") and bool(images), "Published frontend manifest cannot be verified")
    # ECR can return duplicate rows for one digest. Only identical content and
    # media type may collapse; conflicting or unexpected digests still stop.
    first = images[0]
    require(all(image.get("imageId", {}).get("imageDigest", digest) == digest for image in images),
        "Published frontend manifest returned an unexpected digest")
    require(all(image.get("imageManifest") == first.get("imageManifest")
        and image.get("imageManifestMediaType") == first.get("imageManifestMediaType") for image in images),
        "Published frontend manifest returned conflicting duplicate entries")
    require(isinstance(first.get("imageManifest"), str) and bool(first["imageManifest"]),
        "Published frontend manifest cannot be verified")
    manifest = json.loads(first["imageManifest"])
    accepted = [digest]
    if "manifests" in manifest:
        platform = [m for m in manifest["manifests"] if m.get("platform", {}).get("os") == "linux" and m.get("platform", {}).get("architecture") == "amd64"]
        require(len(platform) == 1 and re.fullmatch(r"sha256:[a-f0-9]{64}", platform[0].get("digest", "")), "Expected one linux/amd64 frontend manifest")
        accepted.append(platform[0]["digest"])
    return accepted


def build_image(session, directory, revision, public, runtime_user=None):
    subprocess.check_call(["docker", "info"], stdout=subprocess.DEVNULL)
    subprocess.check_call(["docker", "buildx", "version"], stdout=subprocess.DEVNULL)
    archive = directory / "committed-frontend.tar"
    subprocess.check_call(["git", "archive", "--format=tar", "--output", str(archive), revision, "frontend"], cwd=ROOT)
    context = directory / "source"
    context.mkdir()
    with tarfile.open(archive) as stream:
        stream.extractall(context, filter="data")
    image = IMAGE_PREFIX + ":release-" + revision[:12] + "-" + uuid.uuid4().hex[:12]
    # Private Docker configuration; no user Docker config or environment files are sourced.
    docker_env = {**os.environ, "DOCKER_CONFIG": str(directory / "docker-auth")}
    auth = session.client("ecr").get_authorization_token(registryIds=[ACCOUNT])["authorizationData"][0]
    require(auth["proxyEndpoint"] == "https://" + REGISTRY, "Unexpected ECR login registry")
    username, password = base64.b64decode(auth["authorizationToken"]).decode().split(":", 1)
    require(username == "AWS", "Unexpected ECR username")
    subprocess.run(["docker", "login", "--username", "AWS", "--password-stdin", REGISTRY], input=password,
        text=True, check=True, env=docker_env, timeout=60)
    del auth, password
    try:
        command = ["docker", "buildx", "build", "--platform", "linux/amd64", "--provenance=false", "--sbom=false", "--load", "--pull",
            "--label", "org.opencontainers.image.revision=" + revision, "--tag", image, "--file", str(context / "frontend/Dockerfile")]
        portable = (context / "frontend/src/shared/config/public-config.ts").exists()
        if not portable:
            for key, value in public.items():
                command.extend(["--build-arg", key + "=" + value])
        command.append(str(context / "frontend"))
        print("Building committed frontend image (Docker progress follows)...", flush=True)
        subprocess.check_call(command, env=docker_env)
        if portable:
            print("Checking the same image with DEV and PROD fixture settings...", flush=True)
            verify = [sys.executable, str(ROOT / "scripts/verify-frontend-artifact.py"), "--image", image]
            if runtime_user:
                verify.append("--user=" + runtime_user)
            subprocess.check_call(verify, cwd=ROOT, env=docker_env)
        (directory / "built-image.json").write_text(json.dumps({"imageTag": image, "revision": revision, "publicConfig": public}, indent=2))
        print("Built image: " + image, flush=True)
        try:
            subprocess.check_call(["docker", "push", image], env=docker_env, timeout=600)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Push exceeded ten minutes; image retained locally: " + image + ". Service is unchanged.") from None
    finally:
        subprocess.run(["docker", "logout", REGISTRY], env=docker_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    ecr = session.client("ecr")
    tag = image.rsplit(":", 1)[-1]
    digest = ecr.describe_images(repositoryName=REPOSITORY, imageIds=[{"imageTag": tag}])["imageDetails"][0]["imageDigest"]
    require(bool(re.fullmatch(r"sha256:[a-f0-9]{64}", digest)), "Published image digest is invalid")
    return IMAGE_PREFIX + "@" + digest, runtime_digests(ecr, digest)


def validate_candidate(original, candidate, image, public=None):
    expected = candidate_request(original, image, public)
    require(normalize(candidate) == normalize(expected), "Candidate task changes more than frontend image/migration flag; stopped")


def execute(session, path):
    plan = json.loads(path.read_text())
    require(plan.get("format") in {1, 2} and plan.get("account") == ACCOUNT and plan.get("region") == REGION, "Invalid PROD frontend plan")
    require(session.client("sts").get_caller_identity()["Account"] == ACCOUNT, "Unexpected AWS account")
    public = None
    if plan["format"] == 2:
        _, _, _, public = readiness(session, check_dependencies=False)
        require(plan.get("runtimePublicConfig") == runtime_public_config(public), "Verified PROD public settings changed after preparation")
    else:
        backend_readiness(session)
    ecs = session.client("ecs")
    service = read_service(ecs)
    require(stable(service) and service["taskDefinition"] == plan["previousTask"] and service["desiredCount"] == plan["desiredCount"],
            "Frontend baseline changed after preparation; no service update performed")
    require(plan["nextTask"].startswith(f"arn:aws:ecs:{REGION}:{ACCOUNT}:task-definition/{FAMILY}:"), "Unexpected candidate task family/account")
    accepted = ecs.meta.service_model.operation_model("RegisterTaskDefinition").input_shape.members
    original = ecs.describe_task_definition(taskDefinition=plan["previousTask"], include=["TAGS"])
    candidate = ecs.describe_task_definition(taskDefinition=plan["nextTask"], include=["TAGS"])
    before = task_request(original["taskDefinition"], original.get("tags", []), accepted)
    after = task_request(candidate["taskDefinition"], candidate.get("tags", []), accepted)
    require(hashlib.sha256(canonical(before)).hexdigest() == plan["baselineSha256"], "Original task configuration does not match the release record")
    validate_candidate(before, after, plan["image"], public)
    digests = runtime_digests(session.client("ecr"), plan["image"].split("@", 1)[1])
    require(digests == plan["runtimeDigests"], "Published frontend manifest changed")
    ecs.update_service(cluster=CLUSTER, service=SERVICE, taskDefinition=plan["nextTask"])
    print("Updating only Navigan frontend service; rollback task: " + plan["previousTask"], flush=True)
    ecs.get_waiter("services_stable").wait(cluster=CLUSTER, services=[SERVICE], WaiterConfig={"Delay": 15, "MaxAttempts": 80})
    current = wait_for_retained_service(ecs, plan["nextTask"])
    arns = ecs.list_tasks(cluster=CLUSTER, serviceName=SERVICE, desiredStatus="RUNNING")["taskArns"]
    require(bool(arns), "Frontend has no running tasks")
    tasks = ecs.describe_tasks(cluster=CLUSTER, tasks=arns)
    require(not tasks.get("failures") and len(tasks.get("tasks", [])) == current["desiredCount"], "Running task verification failed")
    for task in tasks["tasks"]:
        require(task["taskDefinitionArn"] == plan["nextTask"], "An old frontend task is still running")
        actual = next((c for c in task["containers"] if c["name"] == CONTAINER), {})
        require(actual.get("imageDigest") in digests, "Running frontend image digest does not match the release")
    for endpoint in ("/healthz", "/login"):
        with urllib.request.urlopen(APP_URL + endpoint, timeout=30) as response:
            require(response.status == 200, "Frontend public smoke check failed: " + endpoint)
    if public is not None:
        with urllib.request.urlopen(APP_URL + "/api/runtime-config", timeout=30) as response:
            config = json.load(response)
        expected = runtime_public_config(public)
        require(config.get("oidcAuthority") == expected["NAVIGAN_PUBLIC_OIDC_AUTHORITY"]
                and config.get("oidcClientId") == expected["NAVIGAN_PUBLIC_OIDC_CLIENT_ID"]
                and config.get("appUrl") == APP_URL and config.get("migrationUiPreview") is False,
                "Deployed frontend public runtime settings differ; inspect the saved rollback task")
    print("PROD frontend deployed: " + plan["nextTask"])
    print("Running image verified: " + plan["image"])
    print("Health/login HTTP checks passed. Fresh authenticated UI/workflow checks are still required.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="navigan")
    parser.add_argument(
        "--source-branch",
        help="Explicit published feature/* branch to prepare without changing the default main-only release rule",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--execute", type=Path, metavar="PLAN")
    args = parser.parse_args()
    if args.execute and args.source_branch:
        parser.error("--source-branch is valid only while checking or preparing a candidate")
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if args.execute:
        execute(session, args.execute)
        return 0
    revision = check_checkout(args.source_branch) if args.source_branch else check_checkout()
    portable = portable_source()
    service, described, original, public = readiness(session, check_dependencies=False) if portable else readiness(session)
    print("PROD frontend, API target and public Cognito configuration verified")
    print("Current frontend / rollback task: " + service["taskDefinition"])
    if not args.prepare:
        print("Read-only check passed. Use --prepare to build/push and register a candidate; the service will remain unchanged.")
        return 0
    if portable:
        # Validate before Docker/ECR or task-registration writes.
        candidate_request(original, IMAGE_PREFIX + "@sha256:" + "0" * 64, public)
    directory = Path(tempfile.mkdtemp(prefix="navigan-prod-frontend-"))
    directory.chmod(0o700)
    print("Private frontend release record: " + str(directory), flush=True)
    (directory / "original-task.json").write_text(json.dumps(described, indent=2, default=aws_record_default))
    (directory / "public-build-config.json").write_text(json.dumps(public, indent=2))
    image, digests = build_image(session, directory, revision, public, container(original).get("user"))
    candidate = candidate_request(original, image, public if portable else None)
    (directory / "candidate-task-request.json").write_text(json.dumps(candidate, indent=2))
    ecs = session.client("ecs")
    now = read_service(ecs)
    require(stable(now) and now["taskDefinition"] == service["taskDefinition"] and now["desiredCount"] == service["desiredCount"], "Frontend changed while the image was building")
    registered = ecs.register_task_definition(**candidate)["taskDefinition"]["taskDefinitionArn"]
    plan = {"format": 2 if portable else 1, "account": ACCOUNT, "region": REGION, "revision": revision,
        "previousTask": service["taskDefinition"], "nextTask": registered, "desiredCount": service["desiredCount"],
        "baselineSha256": hashlib.sha256(canonical(original)).hexdigest(), "image": image, "runtimeDigests": digests}
    if portable:
        plan["runtimePublicConfig"] = runtime_public_config(public)
    if args.source_branch:
        plan["sourceBranch"] = args.source_branch
    path = directory / "release-plan.json"
    path.write_text(json.dumps(plan, indent=2))
    print("Candidate registered: " + registered)
    print("Immutable image: " + image)
    print("Frontend service unchanged. Release plan: " + str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
