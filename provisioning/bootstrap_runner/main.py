"""Fixed entry point for the dedicated governed CodeBuild worker.

Deployment must supply the storage settings in its pinned buildspec. Only the
four attempt/input environment overrides defined by bootstrap_dispatch may be
supplied at dispatch. No browser data, user-provided command, shell script or
Terraform source is accepted by this entry point.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import argparse
import json
import os
import re
import sys

from navigan.modules.environment_management.bootstrap_authorization import plan_authorization_template
from navigan.modules.environment_management.bootstrap_apply_authorization import apply_template
from navigan.modules.environment_management.bootstrap_contract import (
    Binding, BootstrapContractError, PlanCertificate, digest, require, validate_fresh_scope,
)
from navigan.modules.environment_management.bootstrap_dispatch import Dispatch
from navigan.modules.environment_management.bootstrap_spec import spec
from executor import (ImmutableArtifacts, PROVIDER_VERSION, assume_customer, execute_apply,
                      execute_plan, json_object, utcnow)


def source_digest(module_root, runner_root):
    """Release-pinned content of all code used to generate and run the plan."""
    files = [module_root / name for name in ("bootstrap_contract.py", "bootstrap_spec.py",
             "bootstrap_authorization.py", "bootstrap_apply_authorization.py", "bootstrap_dispatch.py")]
    files += [runner_root / name for name in ("executor.py", "main.py", ".terraform.lock.hcl")]
    return digest({path.name: sha256(path.read_bytes()).hexdigest() for path in files})


def read_external_id(secrets, ref, binding, owner, platform_region, purpose):
    expected = (f"arn:aws:secretsmanager:{platform_region}:{owner}:secret:"
                f"navigan/bootstrap/{binding.account_id}/{binding.lineage_id}/{purpose}-")
    arn, version = ref.get("arn"), ref.get("version")
    require(isinstance(arn, str) and re.fullmatch(re.escape(expected) + r"[A-Za-z0-9]{6}", arn)
            and isinstance(version, str) and 32 <= len(version) <= 64, "SECRET_REFERENCE_MISMATCH")
    result = secrets.get_secret_value(SecretId=arn, VersionId=version)
    require(result.get("ARN") == arn and result.get("VersionId") == version, "SECRET_VERSION_MISMATCH")
    value = result.get("SecretString")
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_+=,.@:/-]{32,1224}", value),
            "BOOTSTRAP_SECRET_INVALID")
    return value


def run_job(*, platform, session_factory, bucket, kms, owner, env, executable, lockfile,
            module_root, runner_root, clock=utcnow):
    platform_region = kms.split(":")[3]
    identity = platform.client("sts", region_name=platform_region).get_caller_identity()
    require(identity.get("Account") == owner, "WORKER_PLATFORM_ACCOUNT_MISMATCH")
    artifacts = ImmutableArtifacts(platform.client("s3", region_name=platform_region), bucket, kms, owner)
    input_key = env["NAVIGAN_BOOTSTRAP_INPUT_KEY"]
    attempt_id = env["NAVIGAN_BOOTSTRAP_ATTEMPT"]
    phase = env["NAVIGAN_BOOTSTRAP_PHASE"]
    require(re.fullmatch(r"bootstrap/artifacts/[0-9]{12}/BBL-[a-f0-9]{32}/BBA-[a-f0-9]{32}/input\.json",
                         input_key), "INVALID_INPUT_KEY")
    require(phase in {"PLAN", "APPLY"}, "INVALID_BOOTSTRAP_PHASE")
    raw = artifacts.get(input_key, env["NAVIGAN_BOOTSTRAP_INPUT_VERSION"], env["NAVIGAN_BOOTSTRAP_INPUT_SHA256"])
    payload = json_object(raw)
    require(payload.get("schemaVersion") == 1 and payload.get("phase") == phase
            and payload.get("attemptId") == attempt_id, "INPUT_ATTEMPT_MISMATCH")
    binding = Binding(**payload["binding"])
    release = payload["release"]
    dispatch = Dispatch(binding, phase, attempt_id, release["projectArn"], release["workerRoleArn"],
                        release["imageUri"], env["NAVIGAN_BOOTSTRAP_INPUT_VERSION"],
                        env["NAVIGAN_BOOTSTRAP_INPUT_SHA256"], release["buildspecSha256"])
    require(dispatch.input_key == input_key and binding.module_sha256 == source_digest(module_root, runner_root)
            and env.get("CODEBUILD_BUILD_IMAGE") == dispatch.image_uri, "WORKER_RELEASE_MISMATCH")
    # The actual Build ARN will also be independently checked by the control
    # plane against BatchGetBuilds and the durable attempt binding.
    build_arn = env["CODEBUILD_BUILD_ARN"]
    require(build_arn.startswith(dispatch.project_arn.replace(":project/", ":build/") + ":"),
            "WORKER_BUILD_IDENTITY_MISMATCH")
    worker_name = dispatch.worker_role_arn.rsplit("/", 1)[1]
    require(identity.get("Arn", "").startswith(f"arn:aws:sts::{owner}:assumed-role/{worker_name}/"),
            "WORKER_ROLE_IDENTITY_MISMATCH")
    request, connection = payload["request"], payload["connection"]
    # Only immutable server-owned input may carry independently reviewed retirement proof.
    proof = payload.get("retirementProof")
    require(payload.get("retirementProofSha256") == (digest(proof) if proof else None),
            "OWNERSHIP_RETIREMENT_SCOPE_MISMATCH")
    validate_fresh_scope(request, connection, historical_ownership=payload["historicalOwnership"],
                         approved_lineage_exists=False, mandatory_names_present=False, retirement_proof=proof)
    require((request["requestId"], request["version"], request["customerId"], request["accountId"],
             request["region"], connection["connection_id"]) ==
            (binding.request_id, binding.request_version, binding.customer_id, binding.account_id,
             binding.region, binding.connection_id), "REQUEST_SCOPE_MISMATCH")
    require(payload["historicalOwnership"] is bool(proof), "OWNERSHIP_RECONCILIATION_REQUIRED")
    client = platform.client("secretsmanager", region_name=platform_region)
    if request.get("dedicatedEnvironment"):
        require((phase == "PLAN" or request.get("dedicatedApply") is True) and not payload["provisioningSecret"] and not payload["existingKmsKeyArn"],
                "DEDICATED_PLAN_ONLY")
        external_id = None
    else:
        external_id = read_external_id(client, payload["provisioningSecret"], binding, owner, platform_region,
                                       "provisioning-external-id")
    grant_id = read_external_id(client, payload["grantSecret"], binding, owner, platform_region,
                                phase.lower() + "-authorization")
    require(grant_id != external_id, "GRANT_EXTERNAL_ID_REUSE")
    principals, kms_key = payload["principals"], payload["existingKmsKeyArn"]
    require(not proof or proof["kmsKeyArn"] == kms_key, "KMS_OWNERSHIP_REQUIRED")
    require(all(isinstance(arn, str) and arn.startswith(f"arn:aws:iam::{owner}:role/")
                for arn in principals.values()), "PLATFORM_PRINCIPALS_ACCOUNT_MISMATCH")
    document = spec(request, principals, external_id, kms_key, PROVIDER_VERSION)
    require(digest(document) == binding.expected_spec_sha256, "EXPECTED_SPEC_DIGEST_MISMATCH")
    issued = datetime.fromisoformat(payload["grantIssuedAt"])
    expiry = datetime.fromisoformat(payload["grantExpiresAt"])
    require(issued.tzinfo is not None and expiry.tzinfo is not None
            and issued <= clock() < expiry, "GRANT_WINDOW_INVALID")
    if phase == "PLAN":
        template = plan_authorization_template(
            binding, request, connection, platform_plan_principal=dispatch.worker_role_arn, external_id=grant_id,
            existing_kms_key_arn=kms_key, now=issued, expires_at=expiry, historical_ownership=bool(proof),
            approved_lineage_exists=False, mandatory_names_present=False, retirement_proof=proof)
    else:
        managed = payload["managedPolicyRecords"]
        template = apply_template(binding, document, managed, dispatch.worker_role_arn, grant_id, issued, expiry,
                                  dedicated=request.get("dedicatedApply") is True)
    require(digest(template) == payload["grantTemplateSha256"], "GRANT_TEMPLATE_CHANGED")
    customer = assume_customer(platform.client("sts", region_name=binding.region), binding, phase, grant_id,
                               session_factory=session_factory, expires_at=expiry, now=clock())
    options = dict(principals=principals, external_id=external_id, kms_key_arn=kms_key,
                   platform=platform, customer=customer, artifacts=artifacts,
                   executable=executable, lockfile=lockfile, now=clock)
    if phase == "PLAN":
        cert_expiry = datetime.fromisoformat(payload["certificateExpiresAt"])
        evidence = execute_plan(binding, request, template, attempt_id=attempt_id, expiry=cert_expiry, **options)
        outcome = "PLAN_READY"
    else:
        certificate = PlanCertificate(**payload["certificate"])
        approval = payload["approval"]
        require(approval["certificateSha256"] == certificate.identity
                and approval["requestId"] == binding.request_id, "APPROVAL_BINDING_MISMATCH")
        evidence = execute_apply(binding, request, template, plan_attempt_id=payload["planAttemptId"],
                                 certificate=certificate, approved_by=approval["approvedBy"],
                                 requester=request["requestedBy"], plan_actor=payload["planActor"],
                                 executor=payload["executor"], managed_documents=managed, **options)
        outcome = "VERIFY_REQUIRED"
    result = {"schemaVersion": 1, "attemptId": attempt_id, "bindingSha256": binding.identity,
              "dispatchSha256": dispatch.identity, "buildArn": build_arn, "phase": phase,
              "outcome": outcome, "evidence": evidence}
    version = artifacts.put(dispatch.result_key, json.dumps(result, separators=(",", ":"), sort_keys=True).encode())
    return {"version": version, "outcome": outcome}


def cli():
    # These parameters are fixed in the release-reviewed CodeBuild buildspec,
    # not supplied in the dispatch request.
    parser = argparse.ArgumentParser()
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--kms-key", required=True)
    parser.add_argument("--owner", required=True)
    args = parser.parse_args()
    try:
        import boto3
        import navigan.modules.environment_management.bootstrap_contract as contract
        path = Path(__file__).resolve().parent
        result = run_job(platform=boto3.Session(), session_factory=boto3.Session, bucket=args.bucket,
                         kms=args.kms_key, owner=args.owner, env=os.environ, executable="/usr/local/bin/terraform",
                         lockfile=path / ".terraform.lock.hcl", module_root=Path(contract.__file__).parent,
                         runner_root=path)
    except Exception:
        # No traceback, input payload, plan contents, IAM docs or credentials.
        # Every non-successful APPLY must be reconciled, never automatically retried.
        print("GOVERNED_BOOTSTRAP_WORKER_FAILED", file=sys.stderr)
        return 1
    print("GOVERNED_BOOTSTRAP_WORKER_COMPLETED", result["outcome"])
    return 0


if __name__ == "__main__":
    sys.exit(cli())
