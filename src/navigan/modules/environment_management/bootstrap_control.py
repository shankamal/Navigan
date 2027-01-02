"""Authenticated control plane for the dedicated bootstrap executor.

Only the request's established tenant/account can be used. Deployment
configuration, immutable provider evidence and server-created grants, never
browser-provided Terraform plans, determine execution. All intent transitions
are committed before external execution starts.
"""
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import re
import secrets
import uuid

from botocore.config import Config
from botocore.exceptions import ClientError

from .bootstrap_contract import Binding, BootstrapContractError, PlanCertificate, digest, is_sha, require, validate_fresh_scope
from .bootstrap_contract import dedicated_scope
from .bootstrap_spec import spec, resource_facts
from .bootstrap_authorization import plan_authorization_template
from .bootstrap_apply_authorization import apply_template
from .bootstrap_browser import authorization_response, validate_authorization
from .bootstrap_dispatch import Dispatch, start, observe, validate_result
from .bootstrap_ledger import BootstrapLedger, binding_from, certificate_from
from .bootstrap_ownership import ownership_facts, latest_review, submit_review, registered_retirement, approved_retirement

SCHEMA = "environment_management."
PROVIDER_VERSION = "6.66.0"
TERRAFORM_VERSION = "1.16.2"
MAX_RESULT_BYTES = 2 * 1024 * 1024
NOW = lambda: datetime.now(timezone.utc).replace(microsecond=0)
DISPATCH_MARGIN = timedelta(minutes=10)


def planning_window(grant):
    """Expose the existing ledger limits without exposing the grant or starting a new one."""
    expiry = grant["expires_at"].astimezone(timezone.utc)
    return {"startBefore": (expiry - DISPATCH_MARGIN).isoformat(), "expiresAt": expiry.isoformat()}


def check_dedicated_inventory(request, inventory, *, verified=False):
    """Require the exact set of absent dedicated names, never replace an ineligible match."""
    names = dedicated_scope(request)
    regions = inventory["regions"]
    require(inventory["account"]["accountId"] == request["accountId"]
            and inventory["roleArn"] == request["discoveryRoleArn"]
            and len(regions) == 1 and regions[0]["region"] == request["region"], "DISCOVERY_SCOPE_MISMATCH")
    require(not any(c.get("code") == "ACCOUNT_PLAN" and c.get("status") == "BLOCKED"
                    for c in (inventory.get("onboardingReadiness") or {}).get("checks", [])), "ACCOUNT_PLAN_BLOCKED")
    missing = set()
    for kind, name in names.items():
        if kind == "KMS_KEY":
            matches = [k for k in regions[0]["kmsKeys"] if k.get("aliasName") == name]
        else:
            matches = [r for r in inventory["iamRoles"] if r["roleName"].lower() == name.lower()]
            require(all(r["roleName"] == name and r["roleType"] == kind.split("_")[1] for r in matches),
                    "DEDICATED_NAME_CONFLICT")
        if not matches:
            missing.add(kind)
        else:
            require(len(matches) == 1 and matches[0].get("eligibility") == "READY", "DEDICATED_NAME_CONFLICT")
    if verified:
        require(not missing, "BOOTSTRAP_VERIFICATION_INCOMPLETE")
    else:
        require(missing and missing == set(request["missingResources"]), "DEDICATED_INVENTORY_CHANGED")


def governed_run(db, *, request_id=None, account_id=None, customer_id=None):
    """Compatible with an API rollback/migration staging; absence of ledger
    is distinguished from an existing governed account requiring verification."""
    if not db.execute("SELECT to_regclass('environment_management.bootstrap_execution_runs') AS ledger").fetchone()["ledger"]:
        return None
    if request_id:
        return db.execute("SELECT * FROM " + SCHEMA + "bootstrap_execution_runs WHERE request_id=%s",
                          [request_id]).fetchone()
    return db.execute("SELECT g.* FROM " + SCHEMA + "bootstrap_execution_runs g JOIN " + SCHEMA +
                      "bootstrap_remediation_requests r USING(request_id) WHERE g.account_id=%s AND g.customer_id=%s "
                      "AND r.dedicated_environment IS NULL", [account_id, customer_id]).fetchone()


def governed_required(db, *, request_id=None, account_id=None, customer_id=None, discovery=False):
    """Keep a platform-assisted request inside its governed execution path.

    Do not let an approved BRQ without a run (e.g. historical ownership
    conflict) fall through to names-only legacy verification. When the feature
    is disabled, preserve existing manual workflows except persisted runs.
    """
    run = governed_run(db, request_id=request_id, account_id=account_id, customer_id=customer_id)
    if run and run["status"] != "COMPLETED":
        return True
    # Persisted ownership-review intake must also remain fenced after a
    # configuration rollback. The account lock is held by the caller.
    scope, params = ("r.request_id=%s", [request_id]) if request_id else (
        "r.account_id=%s AND r.customer_id=%s", [account_id, customer_id])
    return bool(db.execute(
        "SELECT 1 FROM " + SCHEMA + "bootstrap_remediation_requests r WHERE " + scope
        + " AND (r.dedicated_environment IS NULL OR %s)"
        + " AND r.status IN ('REQUESTED','APPROVED','PLAN_RUNNING','PLAN_READY','APPLY_RUNNING') "
        "AND (r.dedicated_environment IS NOT NULL OR %s OR EXISTS(SELECT 1 FROM " + SCHEMA + "bootstrap_remediation_history h "
        "WHERE h.request_id=r.request_id AND h.status IN ('OWNERSHIP_REVIEW_REQUESTED','OWNERSHIP_REVIEW_RECORDED'))) LIMIT 1",
        [*params, discovery, bool(os.environ.get("NAVIGAN_BOOTSTRAP_RELEASE"))],
    ).fetchone())


def verify_role_inventory(iam, binding, document, evidence):
    """Recheck exact live IDs, trust, tags, boundary and managed attachments
    via existing discovery permissions. Full inline-policy evidence is
    independently checked by the dedicated APPLY worker, not discovery.
    """
    roles = document["resource"].get("aws_iam_role", {})
    require(len(evidence) == len(roles), "CREATED_ROLE_MISMATCH")
    facts = {r["roleArn"]: r for r in evidence}
    require(len(facts) == len(roles), "CREATED_ROLE_MISMATCH")
    for expected in roles.values():
        name = expected["name"]
        arn = f"arn:aws:iam::{binding.account_id}:role/{name}"
        fact = facts.get(arn)
        role = iam.get_role(RoleName=name)["Role"]
        require(fact and role.get("Arn") == arn and role.get("RoleId") == fact["roleId"]
                and re.fullmatch(r"AROA[A-Z0-9]{16,32}", role.get("RoleId", ""))
                and role.get("Path") == "/" and role.get("MaxSessionDuration") == 3600
                and fact["boundaryArn"] == expected["permissions_boundary"]
                and role.get("PermissionsBoundary", {}).get("PermissionsBoundaryArn") == expected["permissions_boundary"]
                and digest(role.get("AssumeRolePolicyDocument")) == digest(json.loads(expected["assume_role_policy"]))
                and {t["Key"]: t["Value"] for t in role.get("Tags", [])} == expected["tags"],
                "CREATED_ROLE_MISMATCH")
        attached = iam.list_attached_role_policies(RoleName=name)
        expected_policies = {p["policy_arn"] for p in document["resource"]["aws_iam_role_policy_attachment"].values()
                             if p["role"] == name}
        require(attached.get("IsTruncated") is False and
                {p["PolicyArn"] for p in attached["AttachedPolicies"]} == expected_policies,
                "CREATED_ROLE_POLICY_SET_MISMATCH")


def run_row(db, request):
    return db.execute("SELECT * FROM " + SCHEMA + "bootstrap_execution_runs WHERE request_id=%s "
                      "AND customer_id=%s AND account_id=%s",
                      [request["requestId"], request["customerId"], request["accountId"]]).fetchone()


def record(db, table, request_id, **where):
    require(table in {"bootstrap_execution_inputs", "bootstrap_execution_authorizations",
                      "bootstrap_execution_certificates", "bootstrap_execution_approvals",
                      "bootstrap_execution_attempts", "bootstrap_execution_results"},
            "INVALID_BOOTSTRAP_RECORD")
    require(set(where) <= {"phase", "attempt_id"}, "INVALID_BOOTSTRAP_RECORD")
    field, value = ("attempt_id", where["attempt_id"]) if "attempt_id" in where else ("request_id", request_id)
    if table == "bootstrap_execution_results":
        require(field == "attempt_id", "INVALID_BOOTSTRAP_RECORD")
    conditions = [field + "=%s"]
    values = [value]
    if table in {"bootstrap_execution_certificates", "bootstrap_execution_approvals"}:
        conditions.append("approval_cycle=(SELECT approval_cycle FROM " + SCHEMA +
                          "bootstrap_execution_runs WHERE request_id=%s)")
        values.append(request_id)
    if "phase" in where:
        conditions.append("phase=%s")
        values.append(where["phase"])
        require(table in {"bootstrap_execution_attempts", "bootstrap_execution_authorizations"},
                "INVALID_BOOTSTRAP_RECORD")
        conditions.append("plan_generation=(SELECT plan_generation FROM " + SCHEMA +
                          "bootstrap_execution_runs WHERE request_id=%s)")
        values.append(request_id)
    return db.execute("SELECT * FROM " + SCHEMA + table + " WHERE " + " AND ".join(conditions), values).fetchone()


def renewal_review(db, row):
    return db.execute(
        "SELECT history_id,status,details FROM " + SCHEMA + "bootstrap_remediation_history "
        "WHERE request_id=%s AND details->>'runVersion'=%s AND status IN "
        "('FRESH_PLAN_REQUESTED','FRESH_PLAN_DECLINED') ORDER BY history_id DESC LIMIT 1",
        [row["request_id"], str(row["version"])],
    ).fetchone()


def renewable(db, row, cert, now):
    if not (row["status"] == "AWAITING_APPLY_AUTHORIZATION" and cert and cert["expires_at"] <= now
            and cert["resource_count"] == 8):
        return False
    return bool(db.execute(
        "SELECT 1 FROM environment_management.bootstrap_execution_approvals p "
        "JOIN environment_management.bootstrap_execution_grants g USING(request_id,approval_cycle) "
        "JOIN environment_management.bootstrap_execution_authorizations a USING(request_id,phase) "
        "JOIN environment_management.bootstrap_execution_attempts t USING(request_id,phase,plan_generation) "
        "JOIN environment_management.bootstrap_execution_results b USING(attempt_id) "
        "WHERE p.request_id=%s AND p.approval_cycle=%s AND p.certificate_sha256=%s AND g.phase='PLAN' "
        "AND a.plan_generation=%s AND g.expires_at<=%s AND a.expires_at<=%s "
        "AND g.role_arn=%s AND t.initiated_by=%s AND p.approved_by<>t.initiated_by "
        "AND NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_authorizations "
        "WHERE request_id=p.request_id AND phase='APPLY') "
        "AND NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_grants "
        "WHERE request_id=p.request_id AND phase='APPLY') "
        "AND NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_attempts "
        "WHERE request_id=p.request_id AND phase='APPLY')",
        [row["request_id"], row["approval_cycle"], cert["certificate_sha256"], row["plan_generation"],
         now, now, binding_from(row).role_arn("PLAN"), cert["plan_actor"]],
    ).fetchone())


def renewal_binding(binding, previous, current):
    # Only the worker module and image digest may advance. Keep repository,
    # roles, projects, account, bucket, state, KMS, toolchain and spec pinned.
    require(previous.get("moduleSha256") == binding.module_sha256
            and binding.terraform_version == TERRAFORM_VERSION, "BOOTSTRAP_RELEASE_CHANGED")
    candidate = replace(binding, module_sha256=current["moduleSha256"],
                        image_sha256=current["PLAN"]["imageUri"].split("@sha256:")[-1])
    expected = {**previous, "moduleSha256": candidate.module_sha256}
    for phase in ("PLAN", "APPLY"):
        repo, _, old = previous[phase]["imageUri"].partition("@sha256:")
        require(old == binding.image_sha256, "BOOTSTRAP_RELEASE_CHANGED")
        expected[phase] = {**previous[phase], "imageUri": repo + "@sha256:" + candidate.image_sha256}
    require(expected == current, "BOOTSTRAP_RELEASE_CHANGED")
    return candidate


def require_absent_roles(iam, names):
    # Inventory filters out unrelated trust policies. Check exact names too.
    for name in names:
        try:
            iam.get_role(RoleName=name)
        except iam.exceptions.NoSuchEntityException:
            continue
        raise BootstrapContractError("SHARED_INVENTORY_CHANGED")


def frozen_release():
    raw = os.environ.get("NAVIGAN_BOOTSTRAP_RELEASE")
    if not raw:
        return None
    try:
        value = json.loads(raw)
        require(set(value) == {"owner", "bucket", "kms", "moduleSha256", "principals", "PLAN", "APPLY"},
                "BOOTSTRAP_RELEASE_INVALID")
        require(re.fullmatch(r"[0-9]{12}", value["owner"]) and
                value["kms"].split(":")[4] == value["owner"] and is_sha(value["moduleSha256"]),
                "BOOTSTRAP_RELEASE_INVALID")
        require(value["PLAN"]["imageUri"] == value["APPLY"]["imageUri"], "BOOTSTRAP_RELEASE_INVALID")
        for phase in ("PLAN", "APPLY"):
            r = value[phase]
            require(set(r) == {"projectArn", "workerRoleArn", "imageUri"}, "BOOTSTRAP_RELEASE_INVALID")
            buildspec = ("version: 0.2\nphases:\n  build:\n    commands:\n"
                         "      - /opt/venv/bin/python /opt/navigan/runner/main.py "
                         f"--bucket '{value['bucket']}' --kms-key '{value['kms']}' --owner '{value['owner']}'\n")
            r["buildspecSha256"] = sha256(buildspec.encode()).hexdigest()
            require(set(r) == {"projectArn", "workerRoleArn", "imageUri", "buildspecSha256"}
                    and all(r[k].split(":")[4] == value["owner"] for k in ("projectArn", "workerRoleArn"))
                    and is_sha(r["buildspecSha256"]), "BOOTSTRAP_RELEASE_INVALID")
        return value
    except (ValueError, TypeError, KeyError, IndexError) as err:
        raise BootstrapContractError("BOOTSTRAP_RELEASE_INVALID") from None


class PlatformArtifacts:
    """Versioned input/results only; never expose a saved plan to the browser."""
    def __init__(self, aws, cfg):
        self.bucket, self.kms, self.owner = cfg["bucket"], cfg["kms"], cfg["owner"]
        region = self.kms.split(":")[3]
        # Quick Create needs a regional S3 address. Bind the host before signing.
        self.s3 = aws.client("s3", region_name=region, config=Config(
            signature_version="s3v4", s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"}))
        self.secrets = aws.client("secretsmanager", region_name=region)
        self.build = aws.client("codebuild", region_name=region)

    def new_secret(self, account, lineage, purpose, *, token=None):
        if token is None:
            token = secrets.token_hex(32)
        name = f"navigan/bootstrap/{account}/{lineage}/{purpose}"
        obj = self.secrets.create_secret(Name=name, SecretString=token,
                                         Tags=[{"Key": "ManagedBy", "Value": "Navigan"}])
        ref = {"arn": obj["ARN"], "version": obj["VersionId"]}
        return ref, token

    def renew_plan_secret(self, binding, previous, generation):
        """New immutable secret version, same exact ARN accepted by the pinned worker.

        No prior version or grant expiry is altered. A failed transaction may
        leave an unused version; never select AWSCURRENT when dispatching.
        """
        arn = previous["arn"]
        expected = (f"arn:aws:secretsmanager:{self.kms.split(':')[3]}:{self.owner}:secret:"
                    f"navigan/bootstrap/{binding.account_id}/{binding.lineage_id}/plan-authorization-")
        require(generation > 1 and re.fullmatch(re.escape(expected) + r"[A-Za-z0-9]{6}", arn),
                "BOOTSTRAP_SECRET_MISMATCH")
        version = uuid.uuid4().hex
        value = secrets.token_hex(32)
        result = self.secrets.put_secret_value(SecretId=arn, ClientRequestToken=version,
            SecretString=value, VersionStages=[f"navigan-plan-generation-{generation}"])
        require(result.get("ARN") == arn and result.get("VersionId") == version
                and version != previous["version"], "BOOTSTRAP_SECRET_MISMATCH")
        return {"arn": arn, "version": version}

    def verify_empty_state_for_recovery(self, binding):
        """Enumerate all state versions; only historical lock versions are allowed."""
        key = binding.state_key
        entries = []
        last_page = None
        for page in self.s3.get_paginator("list_object_versions").paginate(
                Bucket=self.bucket, Prefix=key, ExpectedBucketOwner=self.owner):
            require(isinstance(page, dict) and type(page.get("IsTruncated")) is bool
                    and (last_page is None or last_page["IsTruncated"]),
                    "BOOTSTRAP_STATE_EVIDENCE_INVALID")
            last_page = page
            for kind in ("Versions", "DeleteMarkers"):
                items = page.get(kind, [])
                require(isinstance(items, list), "BOOTSTRAP_STATE_EVIDENCE_INVALID")
                for item in items:
                    require(isinstance(item, dict) and isinstance(item.get("Key"), str),
                            "BOOTSTRAP_STATE_EVIDENCE_INVALID")
                    if item.get("Key") not in {key, key + ".tflock"}:
                        continue
                    require(type(item.get("IsLatest")) is bool and
                            isinstance(item.get("VersionId"), str) and item["VersionId"] not in {"", "null"},
                            "BOOTSTRAP_STATE_EVIDENCE_INVALID")
                    require(item["Key"] != key, "BOOTSTRAP_STATE_ALREADY_EXISTS")
                    require(kind != "Versions" or not item["IsLatest"], "BOOTSTRAP_STATE_LOCKED")
                    entries.append((kind, item["VersionId"], item["IsLatest"]))
        require(last_page is not None and not last_page["IsTruncated"], "BOOTSTRAP_STATE_EVIDENCE_INVALID")
        return digest({"stateKey": key, "stateHistory": [], "lockHistory": sorted(entries)})

    def read_secret(self, ref):
        obj = self.secrets.get_secret_value(SecretId=ref["arn"], VersionId=ref["version"])
        require(obj["ARN"] == ref["arn"] and obj["VersionId"] == ref["version"]
                and re.fullmatch(r"[a-f0-9]{64}", obj["SecretString"]), "BOOTSTRAP_SECRET_MISMATCH")
        return obj["SecretString"]

    def version(self, obj):
        version = obj.get("VersionId")
        require(isinstance(version, str) and version not in ("", "null")
                and obj.get("ServerSideEncryption") == "aws:kms"
                and obj.get("SSEKMSKeyId") == self.kms, "BOOTSTRAP_ARTIFACT_ENCRYPTION")
        return version

    def write(self, key, value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        require(0 < len(raw) <= MAX_RESULT_BYTES, "BOOTSTRAP_ARTIFACT_SIZE")
        checksum = sha256(raw).hexdigest()
        obj = self.s3.put_object(Bucket=self.bucket, Key=key, Body=raw, ExpectedBucketOwner=self.owner,
                                 IfNoneMatch="*", ServerSideEncryption="aws:kms", SSEKMSKeyId=self.kms,
                                 Metadata={"sha256": checksum})
        return self.version(obj), checksum

    def read(self, key, version=None, checksum=None):
        if version is None:
            metadata = self.s3.head_object(Bucket=self.bucket, Key=key, ExpectedBucketOwner=self.owner)
            version = self.version(metadata)
            checksum = metadata.get("Metadata", {}).get("sha256")
        require(is_sha(checksum), "BOOTSTRAP_ARTIFACT_DIGEST")
        result = self.s3.get_object(Bucket=self.bucket, Key=key, VersionId=version,
                                    ExpectedBucketOwner=self.owner)
        body = result["Body"]
        try:
            require(self.version(result) == version and 0 < result["ContentLength"] <= MAX_RESULT_BYTES,
                    "BOOTSTRAP_ARTIFACT_SIZE")
            raw = body.read(MAX_RESULT_BYTES + 1)
        finally:
            body.close()
        require(len(raw) == result["ContentLength"] and sha256(raw).hexdigest() == checksum
                and result["Metadata"].get("sha256") == checksum, "BOOTSTRAP_ARTIFACT_DIGEST")
        return json.loads(raw), version, checksum


def dispatch_from(binding, row):
    d = Dispatch(binding, row["phase"], row["attempt_id"], row["project_arn"],
                 row["worker_role_arn"], row["image_uri"], row["input_version"], row["input_sha256"],
                 row["buildspec_sha256"])
    require(d.identity == row["dispatch_sha256"], "BOOTSTRAP_DISPATCH_CHANGED")
    return d


class GovernedBootstrap:
    def __init__(self, tx, principal, correlation, *, aws=None, release=None, clock=NOW):
        self.tx, self.principal, self.correlation, self.clock = tx, principal, correlation, clock
        self.release = frozen_release() if release is None else release
        if aws is None:
            import boto3
            aws = boto3
        self.aws = aws
        self.artifacts = PlatformArtifacts(aws, self.release) if self.release else None

    def scope(self, db, request_id, *, write):
        from .repository import Repository
        from .remediation import BootstrapRemediationService
        from .cloud_offboarding import assert_account_available
        repo = Repository(db, self.principal)
        service = BootstrapRemediationService(repo, self.correlation)
        request = service.get(request_id)
        require(self.principal.roles.intersection({"CLOUD_ENGINEER", "PLATFORM_ARCHITECT"}),
                "BOOTSTRAP_ROLE_REQUIRED")
        if write:
            repo.validate_parent(request["customerId"], "AWS", active=True)
            assert_account_available(db, request["accountId"], request["customerId"])
            request = service.get(request_id, lock=True)
        connection = db.execute("SELECT * FROM " + SCHEMA + "cloud_connections WHERE "
                                "customer_id=%s AND account_id=%s AND status='VERIFIED'",
                                [request["customerId"], request["accountId"]]).fetchone()
        if write:
            require(connection is not None and connection["discovery_role_arn"] == request["discoveryRoleArn"],
                    "VERIFIED_CONNECTION_REQUIRED")
        return repo, service, request, connection

    def view(self, db, request, connection):
        row = run_row(db, request)
        if not row:
            if request.get("dedicatedEnvironment"):
                return {"enabled": True, "status": "NOT_STARTED", "requestVersion": request["version"],
                        "dedicatedEnvironment": request["dedicatedEnvironment"],
                        "dedicatedApply": bool(request.get("dedicatedApply")),
                        "blocker": None if connection and connection["connection_id"] == request["dedicatedConnectionId"]
                        else "VERIFIED_CONNECTION_REQUIRED"}
            facts = ownership_facts(db, request, connection) if connection else None
            historical = facts and facts["previousOwnership"]
            result = {"enabled": True, "status": "NOT_STARTED", "requestVersion": request["version"],
                      "blocker": "OWNERSHIP_RECONCILIATION_REQUIRED" if historical else
                      "VERIFIED_CONNECTION_REQUIRED" if not connection else None}
            if historical:
                review = latest_review(db, request, connection)
                registry = registered_retirement(db, request, connection, facts)
                proof = approved_retirement(request, connection, facts, registry, review)
                result["ownership"] = {**facts, **review, "stateRetirementVerified": bool(proof)}
                if registry:
                    result["ownership"].update({"registeredEvidenceSha256": digest(registry),
                        "receiptSha256": registry["receiptSha256"], "kmsKeyArn": registry["kmsKeyArn"],
                        "custodianActor": registry["custodianActor"]})
                if proof:
                    result["blocker"] = None
            return result
        binding = binding_from(row)
        result = {"enabled": True, "status": row["status"], "version": row["version"],
                  "requestVersion": request["version"], "planGeneration": row["plan_generation"]}
        if request.get("dedicatedEnvironment"):
            result["dedicatedEnvironment"] = request["dedicatedEnvironment"]
            result["dedicatedApply"] = bool(request.get("dedicatedApply"))
            if row["status"] in {"AWAITING_PLAN_AUTHORIZATION", "READY_TO_PLAN"}:
                grant = record(db, "bootstrap_execution_authorizations", binding.request_id, phase="PLAN")
                if grant:
                    result["planningWindow"] = planning_window(grant)
        cert = record(db, "bootstrap_execution_certificates", binding.request_id)
        if cert:
            result["certificate"] = {"sha256": cert["certificate_sha256"], "planSha256": cert["plan_sha256"],
                                     "resourceCount": cert["resource_count"], "expiresAt": cert["expires_at"],
                                     "planActor": cert["plan_actor"]}
            if not request.get("dedicatedEnvironment") and renewable(db, row, cert, self.clock()):
                review = renewal_review(db, row)
                result["freshPlanReview"] = {
                    "status": review["status"] if review else "AVAILABLE",
                    "reviewId": str(review["history_id"]) if review else "0",
                    "canRequest": self.principal.user_id == request["requestedBy"],
                }
            if (row["status"] == "PLAN_READY" or (request.get("dedicatedApply") and row["status"] in {
                "AWAITING_APPLY_AUTHORIZATION", "READY_TO_APPLY"
            })) and cert["expires_at"] > self.clock():
                _, certificate, _, evidence = self.certified(db, binding)
                facts = evidence["resources"]
                require(isinstance(facts, list) and len(facts) == certificate.resource_count,
                        "BOOTSTRAP_CERTIFICATE_CHANGED")
                if request.get("dedicatedEnvironment"):
                    document = spec(request, {}, None, None, PROVIDER_VERSION)
                    require(digest(document) == binding.expected_spec_sha256 and facts == resource_facts(document),
                            "BOOTSTRAP_CERTIFICATE_CHANGED")
                    result["certificate"]["resources"] = facts
                    return result
                allowed_names = set(request["desiredResources"].values()) | {"NaviganEksProvisioning"}
                require(all(set(f) == {"address", "resourceType", "name", "action"}
                            and f["name"] in allowed_names and f["action"] == "create"
                            and re.fullmatch(r"aws_iam_role(?:_policy(?:_attachment)?)?\.[a-z0-9_]+", f["address"])
                            for f in facts), "BOOTSTRAP_CERTIFICATE_CHANGED")
                result["certificate"]["resources"] = facts
        return result

    def get(self, request_id):
        with self.tx() as db:
            _, _, req, conn = self.scope(db, request_id, write=False)
            if not self.release:
                return {"enabled": False, "status": "UNAVAILABLE"}
            return self.view(db, req, conn)

    def inventory(self, repo, connection, request, role_verifier=None):
        from .cloud_connections import CloudConnections
        from .discovery import discover_aws
        external = CloudConnections(repo, aws=self.aws)._external_id(connection)
        return discover_aws({"customerId": request["customerId"], "accountId": request["accountId"],
                             "roleArn": request["discoveryRoleArn"], "externalId": external,
                             "regions": [request["region"]]}, self.aws, register_external_id=False, role_verifier=role_verifier)

    def dedicated_document(self, db, request, conn):
        # Read-only, isolated state. Never adopt a prior setup, grant, role, key or plan.
        require(not db.execute("SELECT 1 FROM " + SCHEMA + "bootstrap_execution_lineages WHERE account_id=%s "
                               "AND (connection_id<>%s OR customer_id<>%s) LIMIT 1",
                               [request["accountId"], conn["connection_id"], request["customerId"]]).fetchone(),
                "OWNERSHIP_RECONCILIATION_REQUIRED")
        # Reconnected accounts must already have a reviewed retirement record
        # on the current connection. A plan never substitutes for that review.
        if conn.get("reconnect_after") or db.execute(
            "SELECT 1 FROM " + SCHEMA + "cloud_connections WHERE account_id=%s AND status='OFFBOARDED' LIMIT 1",
            [request["accountId"]],
        ).fetchone():
            require(db.execute(
                "SELECT 1 FROM " + SCHEMA + "bootstrap_execution_runs g JOIN " + SCHEMA +
                "bootstrap_execution_inputs i USING(request_id) WHERE g.connection_id=%s AND g.customer_id=%s "
                "AND g.account_id=%s AND i.ownership_proof IS NOT NULL LIMIT 1",
                [conn["connection_id"], request["customerId"], request["accountId"]],
            ).fetchone(), "OWNERSHIP_RECONCILIATION_REQUIRED")
        validate_fresh_scope(request, conn, historical_ownership=False, approved_lineage_exists=False,
                             mandatory_names_present=False)
        return spec(request, {}, None, None, PROVIDER_VERSION)

    def initialize(self, db, repo, request, conn, body):
        require(body["version"] == request["version"], "CONCURRENT_UPDATE")
        require(run_row(db, request) is None, "BOOTSTRAP_ALREADY_STARTED")
        dedicated = bool(request.get("dedicatedEnvironment"))
        require(dedicated == (body.get("action") == "initializeDedicated"), "PLAN_MODE_MISMATCH")
        if dedicated:
            document = self.dedicated_document(db, request, conn)
            inv = self.inventory(repo, conn, request)
            check_dedicated_inventory(request, inv)
            self.reserve(db, request, conn, inv, "BBL-" + uuid.uuid4().hex, document, "", {}, None)
            return
        facts = ownership_facts(db, request, conn)
        proof = None
        if facts["previousOwnership"]:
            registry = registered_retirement(db, request, conn, facts)
            if registry:
                proof = approved_retirement(request, conn, facts, registry, latest_review(db, request, conn))
        validate_fresh_scope(request, conn, historical_ownership=facts["previousOwnership"],
                             approved_lineage_exists=facts["priorGovernedLineage"], mandatory_names_present=False,
                             retirement_proof=proof)
        require(not proof or body["kmsKeyArn"] == proof["kmsKeyArn"], "KMS_OWNERSHIP_REQUIRED")
        inv = self.inventory(repo, conn, request)
        require(inv["account"]["accountId"] == request["accountId"], "AWS_ACCOUNT_MISMATCH")
        kms = body["kmsKeyArn"]
        require(any(k.get("keyArn") == kms and k.get("eligibility") == "READY"
                    for region in inv["regions"] for k in region["kmsKeys"]), "KMS_OWNERSHIP_REQUIRED")
        names = request["desiredResources"]
        existing = {r.get("roleName") for r in inv["iamRoles"] + inv["provisioningRoles"]}
        existing |= {r.get("name") for r in inv["provisioningSecrets"]}
        require(not existing.intersection(names.values()), "OWNERSHIP_RECONCILIATION_REQUIRED")
        lineage = "BBL-" + uuid.uuid4().hex
        ref, external = self.artifacts.new_secret(request["accountId"], lineage, "provisioning-external-id")
        document = spec(request, self.release["principals"], external, kms, PROVIDER_VERSION)
        self.reserve(db, request, conn, inv, lineage, document, kms, ref, proof)

    def reserve(self, db, request, conn, inv, lineage, document, kms, ref, proof):
        binding = Binding(request["requestId"], request["version"], request["customerId"], request["accountId"],
                          request["region"], conn["connection_id"], lineage, self.release["moduleSha256"],
                          self.release["PLAN"]["imageUri"].split("@sha256:")[-1], digest(document), TERRAFORM_VERSION)
        BootstrapLedger(db, binding, self.principal.user_id).create(
            dedicated=bool(request.get("dedicatedEnvironment")),
            ownership_evidence_sha256=digest({"connection": binding.connection_id,
                                             "inventoryAt": inv["fetchedAt"], "account": binding.account_id,
                                             "history": bool(proof), "retirementProof": proof, "kms": kms}))
        db.execute("INSERT INTO " + SCHEMA + "bootstrap_execution_inputs "
                   "(request_id,kms_key_arn,provisioning_secret,release,ownership_proof) VALUES (%s,%s,%s::jsonb,%s::jsonb,%s::jsonb)",
                   [binding.request_id, kms, json.dumps(ref), json.dumps(self.release), json.dumps(proof) if proof else None])

    def context(self, db, request, conn, row, *, renewing=False):
        b = binding_from(row)
        require(b.request_version == request["version"] and b.connection_id == conn["connection_id"]
                and request["status"] == "APPROVED", "BOOTSTRAP_CONTEXT_CHANGED")
        inputs = record(db, "bootstrap_execution_inputs", b.request_id)
        require(inputs is not None, "BOOTSTRAP_RELEASE_CHANGED")
        if row.get("approval_cycle"):
            cycle = db.execute("SELECT release FROM " + SCHEMA + "bootstrap_plan_renewals "
                               "WHERE request_id=%s AND plan_generation=%s AND binding_sha256=%s",
                               [b.request_id, row["approval_cycle"] - 1, b.identity]).fetchone()
            require(cycle, "BOOTSTRAP_RELEASE_CHANGED")
            inputs = {**inputs, "release": cycle["release"]}
        if renewing:
            b = renewal_binding(b, inputs["release"], self.release)
        else:
            require(inputs["release"] == self.release, "BOOTSTRAP_RELEASE_CHANGED")
        if request.get("dedicatedEnvironment"):
            document = self.dedicated_document(db, request, conn)
            require(digest(document) == b.expected_spec_sha256 and not inputs["kms_key_arn"]
                    and not inputs["provisioning_secret"] and not inputs["ownership_proof"], "BOOTSTRAP_SPEC_CHANGED")
            return b, inputs, document
        facts = ownership_facts(db, request, conn, lineage_id=b.lineage_id)
        proof = None
        if facts["previousOwnership"]:
            registry = registered_retirement(db, request, conn, facts)
            if registry:
                proof = approved_retirement(request, conn, facts, registry, latest_review(db, request, conn))
        validate_fresh_scope(request, conn, historical_ownership=facts["previousOwnership"],
                             approved_lineage_exists=facts["priorGovernedLineage"], mandatory_names_present=False,
                             retirement_proof=proof)
        require(inputs.get("ownership_proof") == proof and
                (not proof or inputs["kms_key_arn"] == proof["kmsKeyArn"]), "OWNERSHIP_RETIREMENT_SCOPE_MISMATCH")
        external = self.artifacts.read_secret(inputs["provisioning_secret"])
        document = spec(request, self.release["principals"], external, inputs["kms_key_arn"], PROVIDER_VERSION)
        require(digest(document) == b.expected_spec_sha256, "BOOTSTRAP_SPEC_CHANGED")
        return b, inputs, document

    def renewal_checks(self, repo, request, conn, binding, inputs):
        names = request["desiredResources"]
        roles = [names[k] for k in ("EKS_CLUSTER_ROLE", "EKS_NODE_ROLE", "PROVISIONING_ROLE")]
        roles.append(binding.role_arn("APPLY").split("/")[-1])
        inv = self.inventory(repo, conn, request, role_verifier=lambda iam: require_absent_roles(iam, roles))
        regions = inv["regions"]
        require(inv["account"]["accountId"] == binding.account_id and inv["roleArn"] == request["discoveryRoleArn"]
                and len(regions) == 1 and regions[0]["region"] == binding.region, "DISCOVERY_SCOPE_MISMATCH")
        require(not any(c.get("code") == "ACCOUNT_PLAN" and c.get("status") == "BLOCKED"
                        for c in inv["onboardingReadiness"]["checks"]), "ACCOUNT_PLAN_BLOCKED")
        keys = [k for k in regions[0]["kmsKeys"] if k["keyArn"] == inputs["kms_key_arn"]]
        require(keys and all(k["eligibility"] == "READY" for k in keys), "KMS_OWNERSHIP_REQUIRED")
        existing = {r["roleName"].lower() for r in inv["iamRoles"] + inv["provisioningRoles"]}
        require(not existing.intersection(name.lower() for name in roles)
                and len(inv["provisioningSecrets"]) < 100
                and all(s["name"] != names["EXTERNAL_ID_SECRET"] for s in inv["provisioningSecrets"]),
                "SHARED_INVENTORY_CHANGED")
        return {"bindingSha256": binding.identity, "stateSha256": self.artifacts.verify_empty_state_for_recovery(binding),
                "inventorySha256": digest({"binding": binding.identity, "checked": inv["fetchedAt"],
                                           "absent": names, "kms": inputs["kms_key_arn"]})}

    def renew(self, db, repo, service, request, conn, row, body):
        actor = self.principal.user_id
        old = binding_from(row)
        cert = record(db, "bootstrap_execution_certificates", old.request_id)
        require(not request.get("dedicatedEnvironment") and row["binding_sha256"] == old.identity
                and renewable(db, row, cert, self.clock())
                and certificate_from(cert, old).identity == cert["certificate_sha256"] == body["certificateSha256"],
                "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED")
        review = renewal_review(db, row)
        pending = review and review["status"] == "FRESH_PLAN_REQUESTED"
        require(body["reviewId"] == (str(review["history_id"]) if review else "0"), "CONCURRENT_UPDATE")
        details = {"runVersion": row["version"], "certificateSha256": cert["certificate_sha256"]}
        if body["action"] == "requestFreshPlan":
            require(actor == request["requestedBy"] and not pending, "BOOTSTRAP_REQUESTER_REQUIRED")
        else:
            require(pending and actor not in {request["requestedBy"], row["initiated_by"], cert["plan_actor"]},
                    "INDEPENDENT_REVIEW_REQUIRED")
            reason = body["reason"]
            require(type(body["approved"]) is bool and isinstance(reason, str) and 0 < len(reason.strip()) <= 2000,
                    "DECISION_REASON_REQUIRED")
            if not body["approved"]:
                service._history(old.request_id, "FRESH_PLAN_DECLINED",
                                 {**details, "reviewId": body["reviewId"], "reason": reason})
                return
        candidate, inputs, _ = self.context(db, request, conn, row, renewing=True)
        attempt = record(db, "bootstrap_execution_attempts", old.request_id, phase="PLAN")
        prior = dispatch_from(old, attempt)
        require(inputs["release"]["PLAN"] == {
            "projectArn": prior.project_arn, "workerRoleArn": prior.worker_role_arn,
            "imageUri": prior.image_uri, "buildspecSha256": prior.buildspec_sha256,
        }, "BOOTSTRAP_DISPATCH_CHANGED")
        details.update(self.renewal_checks(repo, request, conn, candidate, inputs))
        if body["action"] == "requestFreshPlan":
            service._history(old.request_id, "FRESH_PLAN_REQUESTED", details)
            return
        # The second discovery has a new timestamp. Both must independently
        # match the full original scope and the identical empty state proof.
        require(all(details[key] == review["details"][key] for key in details if key != "inventorySha256"),
                "BOOTSTRAP_CONTEXT_CHANGED")
        BootstrapLedger(db, old, actor).renew_shared_plan(row["version"], review["history_id"], details,
                                                        self.release, reason)
        service._history(old.request_id, "FRESH_PLAN_APPROVED", {**details, "reviewId": body["reviewId"]})

    def certified(self, db, binding):
        cert = record(db, "bootstrap_execution_certificates", binding.request_id)
        attempt = record(db, "bootstrap_execution_attempts", binding.request_id, phase="PLAN")
        require(cert is not None and attempt is not None, "BOOTSTRAP_CERTIFICATE_MISSING")
        certificate = certificate_from(cert, binding)
        certificate.validate(binding, now=self.clock())
        require(certificate.identity == cert["certificate_sha256"], "BOOTSTRAP_CERTIFICATE_CHANGED")
        d = dispatch_from(binding, attempt)
        r = record(db, "bootstrap_execution_results", binding.request_id, attempt_id=d.attempt_id)
        require(r is not None, "BOOTSTRAP_RESULT_MISSING")
        result, _, _ = self.artifacts.read(d.result_key, r["artifact_version"], r["result_sha256"])
        evidence = result["evidence"]
        require(evidence["certificateSha256"] == certificate.identity and
                digest(evidence["managedPolicyRecords"]) == certificate.managed_policy_sha256,
                "BOOTSTRAP_CERTIFICATE_CHANGED")
        return cert, certificate, attempt, evidence

    def template(self, request, conn, b, inputs, document, phase, grant, managed=None, *, value=None):
        if value is None:
            value = self.artifacts.read_secret(grant["grant_secret"])
        issued, expiry = grant["issued_at"], grant["expires_at"]
        require(self.clock() < expiry, "BOOTSTRAP_GRANT_EXPIRED")
        if phase == "PLAN":
            return plan_authorization_template(b, request, conn, platform_plan_principal=self.release[phase]["workerRoleArn"],
                external_id=value, existing_kms_key_arn=inputs["kms_key_arn"], now=issued, expires_at=expiry,
                historical_ownership=bool(inputs.get("ownership_proof")), approved_lineage_exists=False,
                mandatory_names_present=False, retirement_proof=inputs.get("ownership_proof"))
        return apply_template(b, document, managed, self.release[phase]["workerRoleArn"], value, issued, expiry,
                              dedicated=request.get("dedicatedApply") is True)

    def authorize(self, db, request, conn, row, b, inputs, document):
        phase = {"AWAITING_PLAN_AUTHORIZATION": "PLAN", "AWAITING_APPLY_AUTHORIZATION": "APPLY"}.get(row["status"])
        require(phase is not None, "INVALID_BOOTSTRAP_TRANSITION")
        grant = record(db, "bootstrap_execution_authorizations", b.request_id, phase=phase)
        scope = dict(binding=b, phase=phase, bucket_owner=self.release["owner"], kms_key_arn=self.release["kms"],
                     dedicated_resources=request["missingResources"] if request.get("dedicatedApply") else None)
        renewing = phase == "PLAN" and row["plan_generation"] > 1
        managed = None
        expires = self.clock() + timedelta(minutes=55)
        if phase == "APPLY":
            _, cert, _, evidence = self.certified(db, b)
            expires = min(expires, datetime.fromisoformat(cert.expires_at))
            managed = evidence["managedPolicyRecords"]
        if grant is None:
            require(expires > self.clock() + DISPATCH_MARGIN, "BOOTSTRAP_CERTIFICATE_EXPIRED")
            if renewing:
                previous = db.execute("SELECT a.* FROM " + SCHEMA + "bootstrap_execution_authorizations a "
                    "JOIN (SELECT request_id,plan_generation FROM " + SCHEMA + "bootstrap_expired_plan_recoveries "
                    "UNION ALL SELECT request_id,plan_generation FROM " + SCHEMA + "bootstrap_plan_renewals) r "
                    "ON r.request_id=a.request_id AND r.plan_generation=a.plan_generation "
                    "WHERE a.request_id=%s AND a.phase='PLAN' AND a.plan_generation=%s",
                    [b.request_id, row["plan_generation"] - 1]).fetchone()
                require(previous and previous["expires_at"] <= self.clock(), "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED")
                ref = self.artifacts.renew_plan_secret(b, previous["grant_secret"], row["plan_generation"])
                grant = {"grant_secret": ref, "issued_at": self.clock(), "expires_at": expires}
                token = None
            else:
                # Secrets Manager is outside this transaction. Validate the exact
                # template in memory before creating a new authorization secret.
                token = secrets.token_hex(32)
                grant = {"issued_at": self.clock(), "expires_at": expires}
            template = self.template(request, conn, b, inputs, document, phase, grant, managed, value=token)
            grant["template_sha256"] = validate_authorization(template=template, **scope)
            if not renewing:
                try:
                    ref, _ = self.artifacts.new_secret(b.account_id, b.lineage_id, phase.lower() + "-authorization",
                                                       token=token)
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") == "ResourceExistsException":
                        raise BootstrapContractError("BOOTSTRAP_AUTHORIZATION_CONFLICT") from None
                    raise
                require(secrets.compare_digest(self.artifacts.read_secret(ref), token), "BOOTSTRAP_SECRET_MISMATCH")
            db.execute("INSERT INTO " + SCHEMA + "bootstrap_execution_authorizations "
                       "(request_id,phase,plan_generation,grant_secret,issued_at,expires_at,template_sha256) "
                       "VALUES (%s,%s,%s,%s::jsonb,%s,%s,%s)",
                       [b.request_id, phase, row["plan_generation"], json.dumps(ref), grant["issued_at"], expires,
                        grant["template_sha256"]])
        else:
            if request.get("dedicatedEnvironment"):
                require(grant["expires_at"] > self.clock() + DISPATCH_MARGIN, "BOOTSTRAP_GRANT_EXPIRED")
            template = self.template(request, conn, b, inputs, document, phase, grant, managed)
        response = authorization_response(None if renewing else self.artifacts.s3, template=template,
                expected_digest=grant["template_sha256"], bucket=self.release["bucket"],
                dedicated_plan=phase == "PLAN" and bool(request.get("dedicatedEnvironment")), **scope)
        if renewing:
            response["stackUpdateRequired"] = True
        if phase == "PLAN" and request.get("dedicatedEnvironment"):
            response["planningWindow"] = planning_window(grant)
        return response

    def stage(self, db, request, conn, row, b, inputs, ledger):
        phase = {"READY_TO_PLAN": "PLAN", "READY_TO_APPLY": "APPLY"}.get(row["status"])
        require(phase is not None, "INVALID_BOOTSTRAP_TRANSITION")
        grant = record(db, "bootstrap_execution_authorizations", b.request_id, phase=phase)
        require(grant and grant["expires_at"] > self.clock() + DISPATCH_MARGIN, "BOOTSTRAP_GRANT_EXPIRED")
        attempt_id = "BBA-" + uuid.uuid4().hex
        # Only fields consumed by the worker; never pass the discovery External ID.
        connection = {k: conn.get(k) for k in ("connection_id", "status", "customer_id", "account_id",
                                               "discovery_role_arn", "reconnect_after")}
        payload = {"schemaVersion": 1, "phase": phase, "attemptId": attempt_id, "binding": asdict(b),
                   "request": {k: request[k] for k in ("requestId", "version", "customerId", "accountId", "region",
                          "status", "requestedBy", "decidedBy", "discoveryRoleArn", "missingResources",
                          "requestedActions", "desiredResources")}, "connection": connection,
                   "historicalOwnership": bool(inputs.get("ownership_proof")), "retirementProof": inputs.get("ownership_proof"),
                   "retirementProofSha256": digest(inputs["ownership_proof"]) if inputs.get("ownership_proof") else None,
                   "release": self.release[phase], "principals": self.release["principals"],
                   "existingKmsKeyArn": inputs["kms_key_arn"], "provisioningSecret": inputs["provisioning_secret"],
                   "grantSecret": grant["grant_secret"], "grantIssuedAt": grant["issued_at"].isoformat(),
                   "grantExpiresAt": grant["expires_at"].isoformat(), "grantTemplateSha256": grant["template_sha256"]}
        if request.get("dedicatedEnvironment"):
            require(phase == "PLAN" or request.get("dedicatedApply") is True, "DEDICATED_PLAN_ONLY")
            if request.get("dedicatedApply"):
                payload["request"]["dedicatedApply"] = True
            payload["request"].update(dedicatedEnvironment=request["dedicatedEnvironment"],
                                      dedicatedConnectionId=request["dedicatedConnectionId"])
        if phase == "PLAN":
            expiry = self.clock() + timedelta(minutes=50)
            if request.get("dedicatedEnvironment"):
                expiry = min(expiry, grant["expires_at"])
            payload["certificateExpiresAt"] = expiry.isoformat()
        else:
            cert, certificate, plan, evidence = self.certified(db, b)
            approval = record(db, "bootstrap_execution_approvals", b.request_id)
            require(approval and approval["certificate_sha256"] == certificate.identity and
                    approval["approved_by"] != self.principal.user_id, "INDEPENDENT_EXECUTION_APPROVAL_REQUIRED")
            payload.update(certificate=asdict(certificate), planAttemptId=plan["attempt_id"],
                           managedPolicyRecords=evidence["managedPolicyRecords"], planActor=cert["plan_actor"],
                           executor=self.principal.user_id,
                           approval={"certificateSha256": certificate.identity, "requestId": b.request_id,
                                     "approvedBy": approval["approved_by"]})
        key = f"bootstrap/artifacts/{b.account_id}/{b.lineage_id}/{attempt_id}/input.json"
        version, checksum = self.artifacts.write(key, payload)
        release = self.release[phase]
        dispatch = Dispatch(b, phase, attempt_id, release["projectArn"], release["workerRoleArn"],
                            release["imageUri"], version, checksum, release["buildspecSha256"])
        state = ledger.dispatch_intent(dispatch, row["version"])
        return dispatch, state["version"]

    def refresh(self, db, row, ledger, b, dedicated_document=None):
        phase = {"PLAN_RUNNING": "PLAN", "APPLY_RUNNING": "APPLY"}.get(row["status"])
        require(phase is not None, "INVALID_BOOTSTRAP_TRANSITION")
        attempt = record(db, "bootstrap_execution_attempts", b.request_id, phase=phase)
        d = dispatch_from(b, attempt)
        build = db.execute("SELECT build_arn FROM " + SCHEMA + "bootstrap_execution_builds WHERE attempt_id=%s",
                           [d.attempt_id]).fetchone()
        require(build is not None, "BUILD_BINDING_MISSING")
        proof = observe(self.artifacts.build, d, build["build_arn"])
        if not proof["complete"]:
            return
        if proof["status"] != "SUCCEEDED":
            ledger.failed(d, proof, row["version"])
            return
        result, version, checksum = self.artifacts.read(d.result_key)
        evidence = validate_result(d, proof, result)
        now = self.clock()
        if phase == "PLAN":
            certificate = PlanCertificate(**evidence["certificate"])
            expires = datetime.fromisoformat(certificate.expires_at)
            grant = record(db, "bootstrap_execution_authorizations", b.request_id, phase="PLAN")
            require(grant is not None, "BOOTSTRAP_GRANT_MISSING")
            if dedicated_document is not None:
                require(digest(dedicated_document) == b.expected_spec_sha256
                        and evidence["resources"] == resource_facts(dedicated_document)
                        and certificate.resource_count == len(evidence["resources"]), "DEDICATED_PLAN_SCOPE_MISMATCH")
                if expires <= now:
                    ledger.expired_preview(d, proof, version, checksum, row["version"])
                    return
            if expires <= now and grant["expires_at"] <= now:
                # A historical validation point verifies the original certificate
                # structure ONLY; the certificate is never accepted or renewed.
                require(grant["issued_at"] <= attempt["intent_at"] < grant["expires_at"] and
                        attempt["intent_at"] < expires <= attempt["intent_at"] + timedelta(hours=1),
                        "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED")
                certificate.validate(b, now=attempt["intent_at"])
                verified = evidence["grant"]
                require(certificate.identity == evidence["certificateSha256"]
                        and certificate.managed_policy_sha256 == digest(evidence["managedPolicyRecords"])
                        and isinstance(evidence["resources"], list)
                        and len(evidence["resources"]) == certificate.resource_count == 8
                        and all(r.get("action") == "create" for r in evidence["resources"])
                        and verified["bindingSha256"] == b.identity and verified["roleArn"] == b.role_arn("PLAN")
                        and re.fullmatch(r"AROA[A-Z0-9]{16,32}", verified["roleId"])
                        and is_sha(verified["policySha256"])
                        and datetime.fromisoformat(verified["expiresAt"].replace("Z", "+00:00")) == grant["expires_at"],
                        "EXPIRED_PLAN_RECOVERY_EVIDENCE_MISMATCH")
                require(not db.execute("SELECT 1 FROM " + SCHEMA +
                    "bootstrap_execution_attempts WHERE request_id=%s AND phase='APPLY'", [b.request_id]).fetchone()
                    and not record(db, "bootstrap_execution_certificates", b.request_id)
                    and not record(db, "bootstrap_execution_approvals", b.request_id)
                    and not db.execute("SELECT 1 FROM " + SCHEMA +
                    "bootstrap_execution_grants WHERE request_id=%s AND approval_cycle=%s",
                    [b.request_id, row.get("approval_cycle", 0)]).fetchone()
                    and not record(db, "bootstrap_execution_authorizations", b.request_id, phase="APPLY")
                    and not record(db, "bootstrap_execution_results", b.request_id, attempt_id=d.attempt_id),
                    "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED")
                state_proof = self.artifacts.verify_empty_state_for_recovery(b)
                ledger.recover_expired_plan(d, proof, certificate, version, checksum, row["version"],
                                            grant["expires_at"], state_proof, now=now)
                return
        fn = ledger.accept_plan if phase == "PLAN" else ledger.accept_apply
        fn(d, proof, evidence, version, checksum, row["version"], now=now)

    def verify(self, db, repo, service, request, conn, row, b, inputs, document, ledger):
        from .provisioning_options import register_provisioning_external_id
        require(row["status"] == "VERIFY_REQUIRED", "INVALID_BOOTSTRAP_TRANSITION")
        approved_apply = record(db, "bootstrap_execution_attempts", b.request_id, phase="APPLY")
        require(approved_apply is not None, "BOOTSTRAP_APPLY_RESULT_MISSING")
        dispatch = dispatch_from(b, approved_apply)
        applied = record(db, "bootstrap_execution_results", b.request_id, attempt_id=dispatch.attempt_id)
        require(applied is not None, "BOOTSTRAP_APPLY_RESULT_MISSING")
        evidence, _, _ = self.artifacts.read(dispatch.result_key, applied["artifact_version"], applied["result_sha256"])
        if request.get("dedicatedApply"):
            inv = self.inventory(repo, conn, request, role_verifier=lambda iam:
                                 verify_role_inventory(iam, b, document, evidence["evidence"]["roles"]))
            check_dedicated_inventory(request, inv, verified=True)
            alias = request["desiredResources"].get("KMS_KEY")
            if alias:
                key = evidence["evidence"]["stateEvidence"].get("keyArn")
                require(key and any(k.get("aliasName") == alias and k.get("keyArn") == key
                                    for k in inv["regions"][0]["kmsKeys"]), "CREATED_KEY_MISMATCH")
            self.complete(db, service, request, inv, b, row, ledger)
            return
        external = self.artifacts.read_secret(inputs["provisioning_secret"])
        # Prove current actual role trust before registering the provisioner's
        # external ID. Do not create or overwrite a secret on a failed probe.
        assumed = self.aws.client("sts").assume_role(
            RoleArn=f"arn:aws:iam::{b.account_id}:role/NaviganProvisioningRole",
            RoleSessionName="NaviganStatus-bootstrap-verification", ExternalId=external, DurationSeconds=900)
        creds = assumed["Credentials"]
        session = self.aws.Session(aws_access_key_id=creds["AccessKeyId"],
                                  aws_secret_access_key=creds["SecretAccessKey"], aws_session_token=creds["SessionToken"])
        live = session.client("sts").get_caller_identity()
        require(live["Account"] == b.account_id and live["Arn"].startswith(
            f"arn:aws:sts::{b.account_id}:assumed-role/NaviganProvisioningRole/"), "PROVISIONING_ROLE_MISMATCH")
        role_arn = f"arn:aws:iam::{b.account_id}:role/NaviganProvisioningRole"
        role_ids = [r["roleId"] for r in evidence["evidence"]["roles"] if r["roleArn"] == role_arn]
        require(len(role_ids) == 1 and live["UserId"].split(":")[0] == role_ids[0],
                "PROVISIONING_ROLE_CHANGED")
        inv = self.inventory(repo, conn, request,
                             role_verifier=lambda iam: verify_role_inventory(iam, b, document, evidence["evidence"]["roles"]))
        require(inv["account"]["accountId"] == b.account_id and any(
            k.get("keyArn") == inputs["kms_key_arn"] and k.get("eligibility") == "READY"
            for region in inv["regions"] for k in region["kmsKeys"]), "BOOTSTRAP_VERIFICATION_INCOMPLETE")
        _, missing = service._verification_result(request, inv)
        require(set(missing) <= {"EXTERNAL_ID_SECRET"}, "BOOTSTRAP_VERIFICATION_INCOMPLETE")
        registered = register_provisioning_external_id(b.customer_id, b.account_id, external, self.aws)
        inv["provisioningSecrets"] = [r for r in inv["provisioningSecrets"] if r["name"] != registered["name"]] + [registered]
        self.complete(db, service, request, inv, b, row, ledger)

    def complete(self, db, service, request, inv, b, row, ledger):
        found, missing = service._verification_result(request, inv)
        require(not missing, "BOOTSTRAP_VERIFICATION_INCOMPLETE")
        ledger.verify(True, digest(found), row["version"])
        details = {"found": found, "missing": [], "governedBindingSha256": b.identity}
        db.execute("UPDATE " + SCHEMA + "bootstrap_remediation_requests SET status='COMPLETED',"
                   "verification_details=%s::jsonb,verified_by=%s,verified_at=now(),version=version+1 "
                   "WHERE request_id=%s AND version=%s", [json.dumps(details), self.principal.user_id,
                                                           b.request_id, b.request_version])
        service._history(b.request_id, "COMPLETED", details)

    def post(self, request_id, body):
        action = body.get("action")
        fields = {"initialize": {"version", "kmsKeyArn"}, "initializeDedicated": {"version"}, "authorization": {"version"},
                  "confirm": {"version", "templateSha256", "confirmed"}, "start": {"version"},
                  "refresh": {"version"}, "decide": {"version", "approved", "certificateSha256", "reason"},
                  "verify": {"version"},
                  "requestFreshPlan": {"version", "certificateSha256", "reviewId"},
                  "reviewFreshPlan": {"version", "certificateSha256", "reviewId", "approved", "reason"},
                  "requestOwnershipReview": {"version", "evidenceReference"},
                  "recordOwnershipReview": {"version", "reviewId", "outcome"},
                  "confirmOwnershipRetirement": {"version", "reviewId", "evidenceSha256"}}
        require(isinstance(action, str) and action in fields and set(body) == fields[action] | {"action"}
                and type(body["version"]) is int and body["version"] > 0, "INVALID_BOOTSTRAP_ACTION")
        architect = action in {"decide", "recordOwnershipReview", "confirmOwnershipRetirement", "reviewFreshPlan"}
        self.principal.require("PLATFORM_ARCHITECT" if architect else "CLOUD_ENGINEER")
        require(self.release is not None, "BOOTSTRAP_EXECUTOR_UNAVAILABLE")
        pending = None
        with self.tx() as db:
            repo, service, request, conn = self.scope(db, request_id, write=True)
            dedicated = bool(request.get("dedicatedEnvironment"))
            executable = dedicated and request.get("dedicatedApply") is True
            if dedicated:
                require(action in {"initializeDedicated", "authorization", "confirm", "start", "refresh"}
                        or (executable and action in {"decide", "verify"}),
                        "DEDICATED_PLAN_ONLY")
            if not architect:
                require(request["requestedBy"] == self.principal.user_id or self.principal.platform_scope,
                        "BOOTSTRAP_REQUESTER_REQUIRED")
            if action in {"requestOwnershipReview", "recordOwnershipReview", "confirmOwnershipRetirement"}:
                require(run_row(db, request) is None, "BOOTSTRAP_ALREADY_STARTED")
                submit_review(db, service, request, conn, body, self.principal.user_id)
            elif action in {"initialize", "initializeDedicated"}:
                self.initialize(db, repo, request, conn, body)
            else:
                row = run_row(db, request)
                require(row and row["version"] == body["version"], "CONCURRENT_UPDATE")
                if action in {"requestFreshPlan", "reviewFreshPlan"}:
                    self.renew(db, repo, service, request, conn, row, body)
                    return self.view(db, request, conn)
                b, inputs, document = self.context(db, request, conn, row)
                if row.get("approval_cycle") and action in {"authorization", "start"} and row["status"] in {
                    "AWAITING_PLAN_AUTHORIZATION", "READY_TO_PLAN"
                }:
                    self.renewal_checks(repo, request, conn, b, inputs)
                ledger = BootstrapLedger(db, b, self.principal.user_id)
                if executable and row["status"] in {"AWAITING_APPLY_AUTHORIZATION", "READY_TO_APPLY"} and action in {
                    "authorization", "confirm", "start"
                }:
                    approval = record(db, "bootstrap_execution_approvals", request_id)
                    require(approval and approval["approved_by"] != self.principal.user_id,
                            "INDEPENDENT_EXECUTION_APPROVAL_REQUIRED")
                    self.certified(db, b)
                    if action == "authorization":
                        check_dedicated_inventory(request, self.inventory(repo, conn, request))
                if action == "authorization":
                    return self.authorize(db, request, conn, row, b, inputs, document)
                if action == "confirm":
                    phase = {"AWAITING_PLAN_AUTHORIZATION": "PLAN", "AWAITING_APPLY_AUTHORIZATION": "APPLY"}.get(row["status"])
                    grant = record(db, "bootstrap_execution_authorizations", b.request_id, phase=phase)
                    require(phase and grant and body["confirmed"] is True and grant["expires_at"] > self.clock()
                            and body["templateSha256"] == grant["template_sha256"], "BOOTSTRAP_GRANT_NOT_CONFIRMED")
                    if dedicated:
                        require(grant["expires_at"] > self.clock() + DISPATCH_MARGIN, "BOOTSTRAP_GRANT_EXPIRED")
                    ledger.confirm_authorization(phase, row["version"], grant["template_sha256"])
                if action == "start":
                    if dedicated:
                        require(row["status"] == "READY_TO_PLAN" or (executable and row["status"] == "READY_TO_APPLY"),
                                "DEDICATED_PLAN_ONLY")
                        check_dedicated_inventory(request, self.inventory(repo, conn, request))
                    pending = self.stage(db, request, conn, row, b, inputs, ledger)
                if action == "refresh":
                    if dedicated:
                        require(row["status"] == "PLAN_RUNNING" or (executable and row["status"] == "APPLY_RUNNING"),
                                "DEDICATED_PLAN_ONLY")
                        self.refresh(db, row, ledger, b, dedicated_document=document)
                        state = run_row(db, request)["status"]
                        if state == "FAILED" or (state == "PLAN_READY" and not executable):
                            # Close only the planning request. This is never verification of AWS changes.
                            db.execute("UPDATE " + SCHEMA + "bootstrap_remediation_requests "
                                       "SET status=%s, version=version+1 WHERE request_id=%s AND status='APPROVED'",
                                       ["COMPLETED" if state == "PLAN_READY" else "FAILED", request_id])
                            service._history(request_id, "DEDICATED_" + state, {"planOnly": not executable})
                    else:
                        self.refresh(db, row, ledger, b)
                if action == "decide":
                    self.certified(db, b)
                    if executable and body["approved"] is True:
                        check_dedicated_inventory(request, self.inventory(repo, conn, request))
                    ledger.decide_plan(approved=body["approved"], certificate_sha256=body["certificateSha256"],
                        expected_version=row["version"], reason=body["reason"], requester=request["requestedBy"], now=self.clock())
                    if executable and body["approved"] is False:
                        db.execute("UPDATE " + SCHEMA + "bootstrap_remediation_requests "
                                   "SET status='REJECTED', version=version+1 WHERE request_id=%s AND status='APPROVED'",
                                   [request_id])
                        service._history(request_id, "DEDICATED_APPLY_REJECTED", {"reason": body["reason"]})
                if action == "verify":
                    self.verify(db, repo, service, request, conn, row, b, inputs, document, ledger)
        if pending:
            dispatch, version = pending
            # The intent transaction has committed. A timeout or crash is not
            # permission to retry. Persist uncertainty under the same scope.
            try:
                proof = start(self.artifacts.build, dispatch)
            except Exception:
                proof = None
            with self.tx() as db:
                _, _, request, conn = self.scope(db, request_id, write=True)
                require(request["version"] == dispatch.binding.request_version and
                        conn["connection_id"] == dispatch.binding.connection_id, "BOOTSTRAP_CONTEXT_CHANGED")
                ledger = BootstrapLedger(db, dispatch.binding, self.principal.user_id)
                if proof:
                    ledger.bind_provider(dispatch, proof, version)
                else:
                    ledger.uncertain(dispatch, version)
        return self.get(request_id)
