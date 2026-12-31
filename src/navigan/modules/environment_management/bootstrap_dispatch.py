"""Dedicated CodeBuild dispatch and provider-evidence contract.

This is deliberately separate from the generic cluster Terraform runner.
The DB transaction must commit an immutable attempt before start(), and must
bind the observed build before accepting any result. No automatic retry or
fallback occurs after an uncertain start. All parameters originate in trusted
release configuration or the committed attempt, not the browser.
"""
from dataclasses import dataclass
from hashlib import sha256
import re

from .bootstrap_contract import Binding, digest, is_sha, require


@dataclass(frozen=True)
class Dispatch:
    binding: Binding
    phase: str
    attempt_id: str
    project_arn: str
    worker_role_arn: str
    image_uri: str
    input_version: str
    input_sha256: str
    buildspec_sha256: str

    def __post_init__(self):
        require(self.phase in {"PLAN", "APPLY"}, "INVALID_BOOTSTRAP_PHASE")
        require(re.fullmatch(r"BBA-[a-f0-9]{32}", self.attempt_id), "INVALID_ATTEMPT_ID")
        project = re.fullmatch(r"arn:aws:codebuild:([a-z0-9-]+):([0-9]{12}):project/([A-Za-z0-9_-]+)",
                               self.project_arn)
        require(project is not None, "INVALID_BOOTSTRAP_PROJECT")
        region, account, name = project.groups()
        require(account != self.binding.account_id and name.endswith("-" + self.phase.lower()),
                "INVALID_BOOTSTRAP_PROJECT_SCOPE")
        require(re.fullmatch(rf"arn:aws:iam::{account}:role/[A-Za-z0-9_+=,.@/-]+", self.worker_role_arn),
                "INVALID_BOOTSTRAP_WORKER_IDENTITY")
        require(re.fullmatch(rf"{account}\.dkr\.ecr\.{region}\.amazonaws\.com/[a-z0-9_./-]+@sha256:{self.binding.image_sha256}",
                             self.image_uri), "BOOTSTRAP_IMAGE_NOT_PINNED")
        require(is_sha(self.input_sha256) and is_sha(self.buildspec_sha256) and isinstance(self.input_version, str)
                and 0 < len(self.input_version) <= 1024 and self.input_version != "null",
                "INVALID_INPUT_ARTIFACT")

    @property
    def project(self):
        return self.project_arn.rsplit("/", 1)[1]

    @property
    def prefix(self):
        return f"bootstrap/artifacts/{self.binding.account_id}/{self.binding.lineage_id}/{self.attempt_id}"

    @property
    def input_key(self):
        return self.prefix + "/input.json"

    @property
    def result_key(self):
        return self.prefix + "/result.json"

    @property
    def overrides(self):
        return [
            {"name": "NAVIGAN_BOOTSTRAP_ATTEMPT", "value": self.attempt_id, "type": "PLAINTEXT"},
            {"name": "NAVIGAN_BOOTSTRAP_INPUT_KEY", "value": self.input_key, "type": "PLAINTEXT"},
            {"name": "NAVIGAN_BOOTSTRAP_INPUT_VERSION", "value": self.input_version, "type": "PLAINTEXT"},
            {"name": "NAVIGAN_BOOTSTRAP_INPUT_SHA256", "value": self.input_sha256, "type": "PLAINTEXT"},
        ]

    @property
    def identity(self):
        return digest({"binding": self.binding.identity, "phase": self.phase, "attemptId": self.attempt_id,
                       "projectArn": self.project_arn, "workerRoleArn": self.worker_role_arn,
                       "imageUri": self.image_uri, "inputVersion": self.input_version,
                       "inputSha256": self.input_sha256, "buildspecSha256": self.buildspec_sha256})

    def validate_build(self, build):
        """Require exact AWS project, ARN, image, role, inputs and isolation."""
        build_arn = build.get("arn", "")
        prefix = self.project_arn.replace(":project/", ":build/") + ":"
        require(isinstance(build_arn, str) and build_arn.startswith(prefix)
                and re.fullmatch(r"[0-9a-f-]{36}", build_arn.removeprefix(prefix))
                and build.get("id") == self.project + ":" + build_arn.removeprefix(prefix)
                and build.get("projectName") == self.project, "BOOTSTRAP_BUILD_ID_MISMATCH")
        require(build.get("serviceRole") == self.worker_role_arn, "BOOTSTRAP_BUILD_ROLE_MISMATCH")
        environment = build.get("environment", {})
        require(environment.get("image") == self.image_uri and environment.get("privilegedMode") is False
                and environment.get("imagePullCredentialsType") == "SERVICE_ROLE"
                and environment.get("type") == "LINUX_CONTAINER", "BOOTSTRAP_BUILD_ENVIRONMENT_MISMATCH")
        actual = environment.get("environmentVariables", [])
        expected = self.overrides + [{"name": "NAVIGAN_BOOTSTRAP_PHASE", "value": self.phase, "type": "PLAINTEXT"}]
        # The fixed project may also include nonsecret deployment settings.
        # Do not accept any undeclared override or buildspec injection.
        require(len(actual) == len(expected) and
                sorted(actual, key=lambda e: e["name"]) == sorted(expected, key=lambda e: e["name"]),
                "BOOTSTRAP_BUILD_INPUT_MISMATCH")
        source = build.get("source", {})
        require(source.get("type") == "NO_SOURCE" and isinstance(source.get("buildspec"), str)
                and sha256(source["buildspec"].encode()).hexdigest() == self.buildspec_sha256
                and not build.get("artifacts", {}).get("location") and not build.get("secondaryArtifacts")
                and not build.get("secondarySources"), "BOOTSTRAP_BUILD_SOURCE_MISMATCH")
        return build_arn


def start(codebuild, dispatch: Dispatch):
    """Only call after durable intent commit, never retry on ambiguous result."""
    # Verify project artifact configuration (BuildArtifacts does not expose
    # the project artifact type) and explicitly forbid automatic retries.
    projects = codebuild.batch_get_projects(names=[dispatch.project]).get("projects", [])
    require(len(projects) == 1 and projects[0].get("arn") == dispatch.project_arn,
            "BOOTSTRAP_PROJECT_UNVERIFIED")
    project = projects[0]
    source, environment = project.get("source", {}), project.get("environment", {})
    require(project.get("artifacts", {}).get("type") == "NO_ARTIFACTS"
            and project.get("autoRetryLimit", 0) == 0
            and not project.get("secondaryArtifacts") and not project.get("secondarySources")
            and project.get("serviceRole") == dispatch.worker_role_arn
            and environment.get("image") == dispatch.image_uri
            and environment.get("privilegedMode") is False
            and environment.get("imagePullCredentialsType") == "SERVICE_ROLE"
            and environment.get("type") == "LINUX_CONTAINER"
            and environment.get("environmentVariables") ==
                [{"name": "NAVIGAN_BOOTSTRAP_PHASE", "value": dispatch.phase, "type": "PLAINTEXT"}]
            and source.get("type") == "NO_SOURCE" and isinstance(source.get("buildspec"), str)
            and sha256(source["buildspec"].encode()).hexdigest() == dispatch.buildspec_sha256
            and project.get("cache", {}).get("type", "NO_CACHE") == "NO_CACHE",
            "BOOTSTRAP_PROJECT_CONFIGURATION_MISMATCH")
    result = codebuild.start_build(projectName=dispatch.project,
                                   idempotencyToken=dispatch.attempt_id,
                                   environmentVariablesOverride=dispatch.overrides)
    build = result.get("build", {})
    arn = dispatch.validate_build(build)
    return {"buildArn": arn, "dispatchSha256": dispatch.identity}


def observe(codebuild, dispatch: Dispatch, bound_build_arn: str):
    prefix = dispatch.project_arn.replace(":project/", ":build/") + ":"
    require(bound_build_arn.startswith(prefix), "BOOTSTRAP_BUILD_ID_MISMATCH")
    result = codebuild.batch_get_builds(ids=[dispatch.project + ":" + bound_build_arn.removeprefix(prefix)])
    builds = result.get("builds", [])
    require(len(builds) == 1 and result.get("buildsNotFound", []) == [], "BOOTSTRAP_BUILD_UNVERIFIED")
    build = builds[0]
    require(dispatch.validate_build(build) == bound_build_arn, "BOOTSTRAP_BUILD_ID_MISMATCH")
    status = build.get("buildStatus")
    require(status in {"IN_PROGRESS", "SUCCEEDED", "FAILED", "FAULT", "STOPPED", "TIMED_OUT"},
            "INVALID_BOOTSTRAP_BUILD_STATUS")
    require(type(build.get("buildComplete")) is bool, "BOOTSTRAP_BUILD_COMPLETION_UNVERIFIED")
    require(build["buildComplete"] == (status != "IN_PROGRESS"), "BOOTSTRAP_BUILD_STATUS_MISMATCH")
    return {"buildArn": bound_build_arn, "status": status, "complete": build["buildComplete"],
            "dispatchSha256": dispatch.identity}


def validate_result(dispatch: Dispatch, provider, result):
    """Validate private, versioned result after an observed successful build.

    The caller verifies the S3 result's encryption, version, digest and exact
    key before decoding. Never invoke this function on browser-provided JSON.
    """
    require(provider.get("status") == "SUCCEEDED" and provider.get("complete") is True
            and provider.get("dispatchSha256") == dispatch.identity, "BOOTSTRAP_BUILD_NOT_SUCCEEDED")
    require(result.get("schemaVersion") == 1 and result.get("attemptId") == dispatch.attempt_id
            and result.get("bindingSha256") == dispatch.binding.identity
            and result.get("dispatchSha256") == dispatch.identity
            and result.get("buildArn") == provider.get("buildArn")
            and result.get("phase") == dispatch.phase,
            "BOOTSTRAP_RESULT_SCOPE_MISMATCH")
    require(result.get("outcome") == ("PLAN_READY" if dispatch.phase == "PLAN" else "VERIFY_REQUIRED"),
            "BOOTSTRAP_RESULT_OUTCOME_MISMATCH")
    evidence = result.get("evidence")
    require(isinstance(evidence, dict), "BOOTSTRAP_RESULT_EVIDENCE_MISSING")
    return evidence
