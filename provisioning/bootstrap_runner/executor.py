"""Dedicated governed bootstrap execution core.

The orchestration layer must bind an attempt to a fixed worker image, immutable
input version, authorized role, a versioned private bucket and account-global
lineage. This core accepts only that server-owned input, never a caller command
or a caller-supplied plan document. No API gateway or cluster runner invokes it.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile

from navigan.modules.environment_management.bootstrap_contract import (
    Binding, BootstrapContractError, ExecutionConsent, PlanCertificate, digest,
    require, verify_saved_plan, within,
)
from navigan.modules.environment_management.bootstrap_spec import (
    CLUSTER_POLICY, NODE_POLICIES, certify_resource_projection, spec,
)
from navigan.modules.environment_management.bootstrap_authorization import verify_plan_grant
from navigan.modules.environment_management.bootstrap_apply_authorization import (
    get_policy_record, verify_apply_grant,
)

MAX_PLAN = 16 * 1024 * 1024
MAX_JSON = 32 * 1024 * 1024
PROVIDER_VERSION = "6.66.0"
PROVIDER_LOCK_SHA256 = "b5f06554316213e0f7e26b83f2d04ee4bb6083e59f7d67edcfde656b09153de7"


def utcnow():
    return datetime.now(timezone.utc)


def sha(value):
    return sha256(value).hexdigest()


def error_code(exc):
    # Never read or emit the exception message, which can include secrets.
    response = getattr(exc, "response", {})
    return response.get("Error", {}).get("Code")


def json_object(raw):
    def pairs(items):
        obj = {}
        for key, value in items:
            require(key not in obj, "DUPLICATE_JSON_KEY")
            obj[key] = value
        return obj
    def constant(_):
        raise BootstrapContractError("INVALID_JSON_CONSTANT")
    try:
        obj = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, BootstrapContractError):
            raise
        raise BootstrapContractError("INVALID_JSON") from None
    require(isinstance(obj, dict), "INVALID_JSON_OBJECT")
    return obj


class ImmutableArtifacts:
    """One write per exact key, versioned SSE-KMS; no unversioned reads."""
    def __init__(self, s3, bucket, key_arn, owner_account):
        require(re.fullmatch(r"[0-9]{12}", owner_account) is not None, "INVALID_ARTIFACT_OWNER")
        require(key_arn.startswith(f"arn:aws:kms:") and key_arn.split(":")[4] == owner_account,
                "INVALID_ARTIFACT_KEY")
        self.s3, self.bucket, self.key, self.owner = s3, bucket, key_arn, owner_account

    def _verified_version(self, result):
        version = result.get("VersionId")
        require(isinstance(version, str) and 0 < len(version) <= 1024 and version != "null",
                "IMMUTABLE_ARTIFACT_VERSION_REQUIRED")
        require(result.get("ServerSideEncryption") == "aws:kms" and result.get("SSEKMSKeyId") == self.key,
                "ARTIFACT_ENCRYPTION_MISMATCH")
        return version

    def put(self, key, raw):
        require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_JSON, "INVALID_ARTIFACT_SIZE")
        result = self.s3.put_object(Bucket=self.bucket, Key=key, Body=raw,
                                    ExpectedBucketOwner=self.owner, IfNoneMatch="*",
                                    ServerSideEncryption="aws:kms", SSEKMSKeyId=self.key,
                                    Metadata={"sha256": sha(raw)})
        return self._verified_version(result)

    def get(self, key, version, expected_sha):
        require(isinstance(version, str) and version not in {"", "null"}, "IMMUTABLE_ARTIFACT_VERSION_REQUIRED")
        result = self.s3.get_object(Bucket=self.bucket, Key=key, VersionId=version,
                                    ExpectedBucketOwner=self.owner)
        body = result["Body"]
        try:
            require(self._verified_version(result) == version, "ARTIFACT_VERSION_MISMATCH")
            require(0 < result.get("ContentLength", 0) <= MAX_JSON, "INVALID_ARTIFACT_SIZE")
            data = body.read(MAX_JSON + 1)
        finally:
            body.close()
        require(len(data) == result["ContentLength"] and sha(data) == expected_sha
                and result.get("Metadata", {}).get("sha256") == expected_sha, "ARTIFACT_DIGEST_MISMATCH")
        return data

    def verify_state(self, binding, document):
        result = self.s3.get_object(Bucket=self.bucket, Key=binding.state_key,
                                    ExpectedBucketOwner=self.owner)
        body = result["Body"]
        try:
            version = self._verified_version(result)
            require(0 < result.get("ContentLength", 0) <= MAX_JSON, "INVALID_STATE_SIZE")
            raw = body.read(MAX_JSON + 1)
        finally:
            body.close()
        require(len(raw) == result["ContentLength"], "INVALID_STATE_SIZE")
        state = json_object(raw)
        require(state.get("version") == 4 and state.get("lineage") and state.get("serial", 0) > 0,
                "INVALID_REMOTE_STATE")
        expected = {f"{kind}.{label}" for kind, roles in document["resource"].items() for label in roles}
        addresses = set()
        key_state = {}
        for resource in state.get("resources", []):
            address = resource["type"] + "." + resource["name"]
            require(address in expected and address not in addresses and resource.get("mode") == "managed"
                    and not resource.get("module") and len(resource.get("instances", [])) == 1,
                    "REMOTE_STATE_SCOPE_MISMATCH")
            addresses.add(address)
            if resource["type"] in {"aws_kms_key", "aws_kms_alias"}:
                key_state[resource["type"]] = resource["instances"][0]["attributes"]
        require(addresses == expected, "REMOTE_STATE_SCOPE_MISMATCH")
        evidence = {"version": version, "sha256": sha(raw), "resourceCount": len(addresses)}
        if key_state:
            key, alias = key_state["aws_kms_key"], key_state["aws_kms_alias"]
            require(key["arn"] == alias["target_key_arn"] and key["key_id"] == alias["target_key_id"]
                    and alias["name"] == document["resource"]["aws_kms_alias"]["environment"]["name"],
                    "REMOTE_STATE_SCOPE_MISMATCH")
            evidence["keyArn"] = key["arn"]
        return evidence

    def require_fresh_state(self, binding):
        # An absent current version with historical versions is NOT fresh.
        # The worker role must have scoped ListBucketVersions and no DeleteObject.
        for key in (binding.state_key, binding.state_key + ".tflock"):
            pages = self.s3.get_paginator("list_object_versions").paginate(
                Bucket=self.bucket, Prefix=key, ExpectedBucketOwner=self.owner)
            for page in pages:
                entries = page.get("Versions", []) + page.get("DeleteMarkers", [])
                # Lock objects can have historical versions from the approved
                # planning attempt. Any active lock remains a hard stop.
                if key.endswith(".tflock"):
                    require(not any(x.get("Key") == key and x.get("IsLatest") and
                                    "Size" in x for x in entries), "BOOTSTRAP_STATE_LOCKED")
                else:
                    require(not any(x.get("Key") == key for x in entries),
                            "BOOTSTRAP_STATE_ALREADY_EXISTS")


def assume_customer(sts, binding, phase, external_id, *, session_factory, expires_at, now):
    require(within(now, expires_at), "GRANT_EXPIRED")
    name = "NaviganBootstrap" + phase.title() + "-" + binding.request_id[4:]
    params = {"RoleArn": binding.role_arn(phase), "RoleSessionName": name,
              "ExternalId": external_id, "DurationSeconds": 900}
    # Exact negative probes: any response other than AccessDenied fails
    # closed. A successful negative session is never used.
    for difference in ({"ExternalId": sha(os.urandom(32))}, {"RoleSessionName": "NaviganInvalidBootstrapSession"}):
        try:
            sts.assume_role(**(params | difference))
        except Exception as exc:
            require(error_code(exc) == "AccessDenied", "GRANT_NEGATIVE_PROBE_UNVERIFIED")
        else:
            raise BootstrapContractError("GRANT_NEGATIVE_PROBE_ALLOWED")
    credentials = sts.assume_role(**params)["Credentials"]
    require(within(now, credentials["Expiration"]), "ASSUMED_CREDENTIALS_EXPIRED")
    return session_factory(aws_access_key_id=credentials["AccessKeyId"],
                           aws_secret_access_key=credentials["SecretAccessKey"],
                           aws_session_token=credentials["SessionToken"], region_name=binding.region)


def require_absent_roles(iam, document):
    for role in document["resource"].get("aws_iam_role", {}).values():
        try:
            iam.get_role(RoleName=role["name"])
        except Exception as exc:
            require(error_code(exc) == "NoSuchEntity", "ROLE_ABSENCE_UNVERIFIED")
        else:
            raise BootstrapContractError("BOOTSTRAP_ROLE_ALREADY_EXISTS")


def verify_key(kms, key_arn):
    metadata = kms.describe_key(KeyId=key_arn)["KeyMetadata"]
    require(metadata.get("Arn") == key_arn and metadata.get("KeyManager") == "CUSTOMER"
            and metadata.get("Enabled") is True and metadata.get("KeyState") == "Enabled"
            and metadata.get("KeyUsage") == "ENCRYPT_DECRYPT"
            and metadata.get("KeySpec") == "SYMMETRIC_DEFAULT", "ENCRYPTION_KEY_NOT_READY")
    return {"keyArn": key_arn, "ownership": "EXTERNAL_REFERENCE_ONLY"}


def check_absent_alias(customer, binding, request):
    alias = request["desiredResources"].get("KMS_KEY")
    if alias:
        pages = customer.client("kms", region_name=binding.region).get_paginator("list_aliases").paginate()
        for page in pages:
            require(all(entry["AliasName"] != alias for entry in page["Aliases"]), "DEDICATED_ALIAS_ALREADY_EXISTS")


def verify_created_key(kms, binding, document, key_arn):
    require(key_arn.startswith(f"arn:aws:kms:{binding.region}:{binding.account_id}:key/"), "CREATED_KEY_MISMATCH")
    verify_key(kms, key_arn)
    alias = document["resource"]["aws_kms_alias"]["environment"]["name"]
    expected = document["resource"]["aws_kms_key"]["environment"]
    metadata = kms.describe_key(KeyId=alias)["KeyMetadata"]
    tags = kms.list_resource_tags(KeyId=key_arn)
    rotation = kms.get_key_rotation_status(KeyId=key_arn)
    policy = json.loads(kms.get_key_policy(KeyId=key_arn, PolicyName="default")["Policy"])
    require(metadata.get("Arn") == key_arn and metadata.get("MultiRegion") is False
            and rotation.get("KeyRotationEnabled") is True and rotation.get("RotationPeriodInDays") == 365
            and not tags.get("Truncated") and {t["TagKey"]: t["TagValue"] for t in tags["Tags"]} == expected["tags"]
            and len(policy["Statement"]) == 1 and
            {k: v for k, v in policy["Statement"][0].items() if k != "Sid"} == {
                "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{binding.account_id}:root"},
                "Action": "kms:*", "Resource": "*"}, "CREATED_KEY_MISMATCH")


def verify_roles(iam, binding, document):
    facts = []
    for label, expected in document["resource"].get("aws_iam_role", {}).items():
        name = expected["name"]
        role = iam.get_role(RoleName=name)["Role"]
        require(role.get("Arn") == f"arn:aws:iam::{binding.account_id}:role/{name}"
                and role.get("Path") == "/" and role.get("MaxSessionDuration") == 3600
                and role.get("PermissionsBoundary", {}).get("PermissionsBoundaryArn") == expected["permissions_boundary"]
                and digest(role.get("AssumeRolePolicyDocument")) == digest(json.loads(expected["assume_role_policy"]))
                and {t["Key"]: t["Value"] for t in role.get("Tags", [])} == expected["tags"],
                "CREATED_ROLE_MISMATCH")
        attached = iam.list_attached_role_policies(RoleName=name)
        inline = iam.list_role_policies(RoleName=name)
        expected_policies = {p["policy_arn"] for p in document["resource"]["aws_iam_role_policy_attachment"].values()
                             if p["role"] == name}
        require(attached.get("IsTruncated") is False and inline.get("IsTruncated") is False
                and {p["PolicyArn"] for p in attached["AttachedPolicies"]} == expected_policies,
                "CREATED_ROLE_POLICY_SET_MISMATCH")
        if label == "provisioning":
            expected_policy = document["resource"]["aws_iam_role_policy"]["provisioning"]
            require(inline["PolicyNames"] == [expected_policy["name"]], "CREATED_INLINE_POLICY_SET_MISMATCH")
            actual = iam.get_role_policy(RoleName=name, PolicyName=expected_policy["name"])["PolicyDocument"]
            require(digest(actual) == digest(json.loads(expected_policy["policy"])), "CREATED_INLINE_POLICY_MISMATCH")
        else:
            require(inline["PolicyNames"] == [], "CREATED_INLINE_POLICY_SET_MISMATCH")
        require(re.fullmatch(r"AROA[A-Z0-9]{16,32}", role.get("RoleId", "")), "CREATED_ROLE_ID_INVALID")
        facts.append({"roleArn": role["Arn"], "roleId": role["RoleId"], "boundaryArn": expected["permissions_boundary"]})
    return facts


class TerraformModule:
    """Private Terraform working directory; one saved plan only."""
    def __init__(self, directory, executable, lockfile, binding, document, artifacts,
                 platform_credentials, customer_credentials):
        self.path = Path(directory)
        self.exe = Path(executable)
        self.plan = self.path / "saved.tfplan"
        self.binding = binding
        require(self.exe.is_absolute() and self.exe.is_file(), "PINNED_TERRAFORM_UNAVAILABLE")
        lock = Path(lockfile).read_bytes()
        require(sha(lock) == PROVIDER_LOCK_SHA256, "PROVIDER_LOCK_MISMATCH")
        (self.path / ".terraform.lock.hcl").write_bytes(lock)
        (self.path / "main.tf.json").write_text(json.dumps(document, sort_keys=True))
        creds = self.path / "credentials"
        lines = []
        for name, c in (("platform", platform_credentials), ("customer", customer_credentials)):
            lines += [f"[{name}]"]
            for field in ("access_key", "secret_key", "token"):
                value = getattr(c, field)
                require(isinstance(value, str) and value and "\n" not in value and "\r" not in value,
                        "INVALID_WORKER_CREDENTIAL")
                lines += [f"aws_{'session_token' if field == 'token' else 'access_key_id' if field == 'access_key' else 'secret_access_key'}={value}"]
        creds.write_text("\n".join(lines) + "\n")
        creds.chmod(0o600)
        self.env = {"PATH": str(self.exe.parent) + ":/usr/bin:/bin", "HOME": str(self.path),
                    "AWS_SHARED_CREDENTIALS_FILE": str(creds),
                    "AWS_CONFIG_FILE": str(self.path / "aws-config"),
                    "AWS_EC2_METADATA_DISABLED": "true", "TF_IN_AUTOMATION": "1",
                    "TF_INPUT": "0", "LANG": "C.UTF-8"}
        backend = self.path / "bootstrap.tfbackend"
        backend.write_text("\n".join(f"{k} = {json.dumps(v)}" for k, v in {
            "bucket": artifacts.bucket, "key": binding.state_key,
            "region": artifacts.key.split(":")[3], "profile": "platform",
            "encrypt": True, "kms_key_id": artifacts.key, "use_lockfile": True,
            "allowed_account_ids": [artifacts.owner],
        }.items()) + "\n")
        backend.chmod(0o600)
        self.backend = ["-backend-config=" + str(backend)]
        version = json_object(self.run(["version", "-json"]))
        require(version.get("terraform_version") == binding.terraform_version, "TERRAFORM_VERSION_MISMATCH")

    def run(self, args, timeout=180):
        try:
            result = subprocess.run([str(self.exe), *args], cwd=self.path, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            raise BootstrapContractError("TERRAFORM_PROCESS_FAILED") from None
        require(result.returncode == 0 and len(result.stdout) <= MAX_JSON, "TERRAFORM_PROCESS_FAILED")
        return result.stdout

    def init(self):
        self.run(["init", "-input=false", "-lockfile=readonly", *self.backend])

    def create_plan(self):
        require(not self.plan.exists(), "UNEXPECTED_LOCAL_PLAN")
        self.run(["plan", "-input=false", "-lock-timeout=15s", "-out=" + str(self.plan)], timeout=240)
        raw = self.plan.read_bytes()
        self.plan.chmod(0o600)
        require(0 < len(raw) <= MAX_PLAN, "INVALID_PLAN_SIZE")
        return raw

    def decode(self, raw):
        require(0 < len(raw) <= MAX_PLAN, "INVALID_PLAN_SIZE")
        self.plan.write_bytes(raw)
        self.plan.chmod(0o600)
        plan = json_object(self.run(["show", "-json", str(self.plan)]))
        require(self.plan.read_bytes() == raw, "SAVED_PLAN_CHANGED_DURING_DECODE")
        return plan

    def execute(self, raw):
        require(self.plan.read_bytes() == raw, "SAVED_PLAN_CHANGED_BEFORE_APPLY")
        self.run(["apply", "-input=false", "-lock-timeout=15s", str(self.plan)], timeout=240)


def plan_artifact_key(binding, attempt_id):
    require(re.fullmatch(r"BBA-[a-f0-9]{32}", attempt_id) is not None, "INVALID_ATTEMPT_ID")
    return f"bootstrap/artifacts/{binding.account_id}/{binding.lineage_id}/{attempt_id}/saved.tfplan"


def frozen(session):
    credentials = session.get_credentials()
    require(credentials is not None, "WORKER_CREDENTIALS_UNAVAILABLE")
    return credentials.get_frozen_credentials()


def execute_plan(binding, request, template, *, principals, external_id, kms_key_arn,
                 platform, customer, artifacts, attempt_id, expiry, executable,
                 lockfile, now=utcnow, module_class=TerraformModule):
    """Run only PLAN. Server must supply exact read-only customer grant session."""
    document = spec(request, principals, external_id, kms_key_arn, PROVIDER_VERSION)
    require(digest(document) == binding.expected_spec_sha256, "EXPECTED_SPEC_DIGEST_MISMATCH")
    require(within(now(), expiry) and (expiry - now()).total_seconds() <= 3600, "INVALID_PLAN_EXPIRY")
    grant = verify_plan_grant(binding, template, customer, now=now())
    iam = customer.client("iam")
    require_absent_roles(iam, document)
    if request.get("dedicatedEnvironment"):
        key = None
        check_absent_alias(customer, binding, request)
        policies = {x["policy_arn"] for x in
                    document["resource"].get("aws_iam_role_policy_attachment", {}).values()}
        managed = {arn: get_policy_record(iam, arn) for arn in sorted(policies)}
    else:
        key = verify_key(customer.client("kms"), kms_key_arn)
        managed = {arn: get_policy_record(iam, arn) for arn in (CLUSTER_POLICY, *NODE_POLICIES)}
    artifacts.require_fresh_state(binding)
    with tempfile.TemporaryDirectory(prefix="navigan-bootstrap-plan-") as tmp:
        module = module_class(tmp, executable, lockfile, binding, document, artifacts,
                              frozen(platform), frozen(customer))
        module.init()
        raw = module.create_plan()
        plan = module.decode(raw)
        facts = certify_resource_projection(plan, document, binding.terraform_version)
        if request.get("dedicatedEnvironment"):
            require_absent_roles(iam, document)
            check_absent_alias(customer, binding, request)
        require(within(now(), expiry), "PLAN_EXPIRED")
        version = artifacts.put(plan_artifact_key(binding, attempt_id), raw)
        cert = PlanCertificate(binding.identity, sha(raw), digest(plan), version, len(facts), expiry.isoformat(), digest(managed))
        cert.validate(binding, now=now())
    return {"certificate": asdict(cert), "certificateSha256": cert.identity, "grant": grant,
            "resources": facts, "kms": key, "managedPolicyRecords": managed}


def execute_apply(binding, request, template, *, principals, external_id, kms_key_arn,
                  platform, customer, artifacts, plan_attempt_id, certificate, approved_by,
                  requester, plan_actor, executor, managed_documents, executable, lockfile,
                  now=utcnow, module_class=TerraformModule):
    """Run only the certified binary, never a replacement plan or implicit retry."""
    dedicated = bool(request.get("dedicatedEnvironment"))
    require(not dedicated or request.get("dedicatedApply") is True, "DEDICATED_PLAN_ONLY")
    document = spec(request, principals, external_id, kms_key_arn, PROVIDER_VERSION)
    require(digest(document) == binding.expected_spec_sha256, "EXPECTED_SPEC_DIGEST_MISMATCH")
    certificate.validate(binding, now=now())
    policies = {p["policy_arn"] for p in document["resource"].get("aws_iam_role_policy_attachment", {}).values()}
    require(certificate.managed_policy_sha256 == digest(managed_documents)
            and set(managed_documents) == policies, "MANAGED_POLICY_BINDING_MISMATCH")
    require(approved_by not in {requester, plan_actor, executor} and approved_by,
            "INDEPENDENT_EXECUTION_APPROVAL_REQUIRED")
    grant = verify_apply_grant(binding, template, customer, managed_documents, now=now())
    consent = ExecutionConsent(binding.identity, certificate.identity, grant["roleArn"],
                               grant["roleId"], grant["policySha256"], grant["expiresAt"], approved_by)
    raw = artifacts.get(plan_artifact_key(binding, plan_attempt_id), certificate.artifact_version,
                        certificate.plan_sha256)
    def check():
        verify_saved_plan(binding, certificate, consent, raw, certificate.artifact_version,
                          requester=requester, plan_actor=plan_actor, executor=executor, now=now())
    check()
    # No legacy or previously managed state. IAM role names must still be absent.
    iam = customer.client("iam")
    require_absent_roles(iam, document)
    if dedicated:
        check_absent_alias(customer, binding, request)
    else:
        verify_key(customer.client("kms"), kms_key_arn)
    artifacts.require_fresh_state(binding)
    with tempfile.TemporaryDirectory(prefix="navigan-bootstrap-apply-") as tmp:
        module = module_class(tmp, executable, lockfile, binding, document, artifacts,
                              frozen(platform), frozen(customer))
        module.init()
        decoded = module.decode(raw)
        require(digest(decoded) == certificate.plan_json_sha256, "PLAN_JSON_DIGEST_MISMATCH")
        facts = certify_resource_projection(decoded, document, binding.terraform_version)
        require(len(facts) == certificate.resource_count, "PLAN_RESOURCE_COUNT_MISMATCH")
        check()
        deadline = min(datetime.fromisoformat(certificate.expires_at),
                       datetime.fromisoformat(consent.expires_at.replace("Z", "+00:00")))
        require((deadline - now()).total_seconds() > 300, "INSUFFICIENT_EXECUTION_WINDOW")
        # Worker timeout, STS failure or Terraform partial failure must be
        # classified by the orchestrator as RECONCILIATION_REQUIRED, never retry.
        if dedicated:
            require_absent_roles(iam, document)
            check_absent_alias(customer, binding, request)
            artifacts.require_fresh_state(binding)
            check()
        module.execute(raw)
        roles = verify_roles(iam, binding, document)
        state_evidence = artifacts.verify_state(binding, document)
        if dedicated and "aws_kms_key" in document["resource"]:
            verify_created_key(customer.client("kms", region_name=binding.region), binding, document, state_evidence["keyArn"])
    return {"certificateSha256": certificate.identity, "grant": grant, "roles": roles,
            "stateKey": binding.state_key, "stateEvidence": state_evidence, "outcome": "VERIFY_REQUIRED"}
