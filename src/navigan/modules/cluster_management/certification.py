"""Verify plan evidence at completion and recheck its binding before apply."""

import hashlib
import os
import re

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from . import plan_policy


def approved_image():
    image = os.environ.get("TERRAFORM_RUNNER_IMAGE", "")
    if re.fullmatch(
        r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com(?:\.cn)?/[a-z0-9._/-]+@sha256:[a-f0-9]{64}", image
    ):
        return image
    return None


def _binding(row, storage):
    kind, name = plan_policy.scope(row["configuration"], storage)
    prefix = row["execution_artifact_prefix"]
    base = f"executions/{row['customer_id']}/{row['cluster_id']}/"
    execution = prefix.removeprefix(base)
    build_id = row["provider_execution_id"]
    project = os.environ.get("TERRAFORM_CODEBUILD_PROJECT")
    if (
        not project
        or not build_id.startswith(project + ":")
        or not prefix.startswith(base)
        or not execution
        or "/" in execution
        or row["plan_artifact_key"] != prefix + "/terraform.tfplan"
        or not re.fullmatch("[a-f0-9]{64}", row["plan_sha256"])
    ):
        raise ValueError("Invalid plan binding")
    module = plan_policy.PROTECTED_MODULE if storage else row["terraform_module_version"]
    if module not in ("1.0.0", plan_policy.PROTECTED_MODULE):
        raise ValueError("Unknown Terraform module")
    return {
        "terraformModuleVersion": module,
        "policyVersion": plan_policy.VERSION,
        "clusterId": row["cluster_id"],
        "buildId": build_id,
        "executionId": execution,
        "planSha256": row["plan_sha256"],
        "scope": kind,
        "systemGroup": name,
        "applicationGroup": row.get("application_group"),
        **({"recoveryType": row["workflow"]["nodeGroupRecovery"]["toType"],
            "failedType": row["workflow"]["nodeGroupRecovery"]["fromType"]}
           if (row.get("workflow") or {}).get("nodeGroupRecovery") else {}),
    }


def _matches(cert, binding):
    return (("recoveryType" in cert) == ("recoveryType" in binding)
            and all(key in cert and cert[key] == value for key, value in binding.items()))


def _checks(binding, facts, passed, recovery=None):
    return plan_policy.evaluate(
        binding["scope"], binding["systemGroup"], facts, passed, binding["applicationGroup"], recovery
    )


def _passed(cert, checks):
    return (
        cert.get("status") == "PASSED"
        and cert.get("terraformValidated") is True
        and cert.get("securityChecksPassed") is True
        and all(checks.values())
        and set(cert["checks"]) == set(checks)
        and all(value is True for value in cert["checks"].values())
    )


def visible_proof(proof):
    """Hide obsolete approval on read while preserving the audit record."""
    if isinstance(proof, dict) and proof.get("status") == "PASSED":
        image = approved_image()
        if (
            not image
            or proof.get("runnerDigest") != image.split("@")[1]
            or proof.get("policyVersion") != plan_policy.VERSION
        ):
            return {"status": "FAILED", "reason": "STALE_PLAN"}
    return proof


def certified(row, storage=False):
    """An old PASSED flag or a different build, policy, pool or artifact cannot authorize apply."""
    try:
        cert = row["workflow"]["certification"]
        binding = _binding(row, storage)
        image = approved_image()
        return bool(
            image
            and _matches(cert, binding)
            and cert.get("runnerDigest") == image.split("@")[1]
            and cert.get("artifactVerified") is True
            and _passed(cert, _checks(binding, cert["facts"], True, (row.get("workflow") or {}).get("nodeGroupRecovery")))
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def verify_result(row, result, s3, *, storage=False, build=None):
    """Construct a fresh verifier result. Discard runner-supplied trust flags."""
    failed = {"status": "FAILED", "reason": "INCOMPLETE_EVIDENCE"}
    try:
        binding = _binding({**row, "plan_sha256": result["planSha256"]}, storage)
        cert = result["certification"]
        scan = result["securityScan"]
        validation = result["validation"]
        if (
            result.get("success") is not True
            or result.get("mode") != ("storage-plan" if storage else "plan")
            or not _matches(cert, binding)
            or validation["valid"] is not True
            or type(validation["errorCount"]) is not int
            or validation["errorCount"] != 0
        ):
            return failed
        scan_ok = (
            scan["status"] == "PASSED"
            and type(scan["blockingFindings"]) is int
            and scan["blockingFindings"] == 0
            and scan["findings"] == []
        )
        facts = cert["facts"]
        keys = {"complete"}
        if binding["scope"] == "managed":
            keys.update(
                ("group", "platformServices", "systemPurpose", "systemOnly", "onDemand", "minimum", "desired")
            )
        elif binding["scope"] == "adopted":
            keys.add("existingOnly")
        if binding["applicationGroup"]:
            keys.add("applicationOnly")
        recovery = (row.get("workflow") or {}).get("nodeGroupRecovery")
        if recovery:
            keys.update(("recoveryEvidence", "recoveryIntent"))
        if not isinstance(facts, dict) or not set(facts).issubset(keys):
            return failed
        checks = _checks(binding, facts, scan_ok, recovery)
        if not _passed(cert, checks):
            return {"status": "FAILED", "reason": "POLICY_FAILED", "checks": checks}
        image = approved_image()
        if not image:
            return {"status": "FAILED", "reason": "RUNNER_UNVERIFIED"}
        if build is None:
            builds = boto3.client("codebuild").batch_get_builds(ids=[binding["buildId"]])["builds"]
            build = builds[0] if len(builds) == 1 else {}
        if (
            build.get("id") != binding["buildId"]
            or build.get("buildStatus") != "SUCCEEDED"
            or build.get("projectName") != os.environ["TERRAFORM_CODEBUILD_PROJECT"]
            or (build.get("environment") or {}).get("image") != image
        ):
            return {"status": "FAILED", "reason": "RUNNER_UNVERIFIED"}
        stream = s3.get_object(Bucket=os.environ["TERRAFORM_ARTIFACT_BUCKET"], Key=row["plan_artifact_key"])[
            "Body"
        ]
        digest = hashlib.sha256()
        try:
            for chunk in stream.iter_chunks(chunk_size=1024 * 1024):
                digest.update(chunk)
        finally:
            stream.close()
        if digest.hexdigest() != binding["planSha256"] or digest.digest() == hashlib.sha256().digest():
            return {"status": "FAILED", "reason": "ARTIFACT_MISMATCH"}
        return {
            **binding,
            "status": "PASSED",
            "runnerDigest": image.split("@")[1],
            "artifactVerified": True,
            "terraformValidated": True,
            "securityChecksPassed": True,
            "checks": checks,
            "facts": facts,
        }
    except (BotoCoreError, ClientError, OSError):
        return {"status": "FAILED", "reason": "VERIFICATION_UNAVAILABLE"}
    except (KeyError, ValueError, TypeError, AttributeError):
        return failed
