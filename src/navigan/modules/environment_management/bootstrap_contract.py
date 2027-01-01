"""Fail-closed contracts for the dedicated AWS bootstrap executor.

This module performs no I/O and grants no AWS access. Its inputs must come
from the scoped database, immutable release configuration and authenticated
worker evidence, never from a browser's proposed Terraform specification.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
import re
from typing import Mapping


class BootstrapContractError(ValueError):
    """A safe, non-secret error code suitable for an audit event."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise BootstrapContractError(code)


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def is_sha(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def within(now: datetime, expiry: datetime) -> bool:
    return now.tzinfo is not None and expiry.tzinfo is not None and now < expiry


@dataclass(frozen=True)
class Binding:
    request_id: str
    request_version: int
    customer_id: str
    account_id: str
    region: str
    connection_id: str
    lineage_id: str
    module_sha256: str
    image_sha256: str
    expected_spec_sha256: str
    terraform_version: str

    def __post_init__(self) -> None:
        patterns = (
            (self.request_id, r"BRQ-[a-f0-9]{32}"),
            (self.customer_id, r"CUS-[A-Za-z0-9-]{1,46}"),
            (self.account_id, r"[0-9]{12}"),
            (self.region, r"[a-z]{2}-[a-z]+-[1-9][0-9]?"),
            (self.connection_id, r"CAC-[a-f0-9]{32}"),
            (self.lineage_id, r"BBL-[a-f0-9]{32}"),
            (self.terraform_version, r"[0-9]+\.[0-9]+\.[0-9]+"),
        )
        require(all(isinstance(value, str) and re.fullmatch(pattern, value) for value, pattern in patterns),
                "INVALID_BOOTSTRAP_BINDING")
        require(type(self.request_version) is int and self.request_version > 0, "INVALID_REQUEST_VERSION")
        require(all(is_sha(value) for value in (self.module_sha256, self.image_sha256,
                                               self.expected_spec_sha256)), "INVALID_RELEASE_DIGEST")

    @property
    def identity(self) -> str:
        return digest(asdict(self))

    @property
    def state_key(self) -> str:
        # IAM identity is account-global. The same lineage is not recreated
        # for a different region, customer, environment or new BRQ.
        return f"bootstrap/state/{self.account_id}/{self.lineage_id}/terraform.tfstate"

    def role_arn(self, phase: str) -> str:
        require(phase in {"PLAN", "APPLY"}, "INVALID_BOOTSTRAP_PHASE")
        return f"arn:aws:iam::{self.account_id}:role/NaviganBootstrap{phase.title()}-{self.request_id[4:]}"


def validate_retirement_proof(request: Mapping, connection: Mapping, proof: Mapping) -> None:
    """Only a server-owned, independently reviewed authority record is admitted.
    The dispatcher sources this from the administrator-only registry; no caller
    may supply this object. The worker rechecks the entire scope and digest.
    """
    fields = {"requestId", "requestVersion", "accountId", "customerId", "region",
              "connectionId", "previousConnectionId", "receiptSha256", "stateSha256",
              "kmsKeyArn", "custodianActor", "reviewId", "reviewer",
              "reviewRequestedBy", "factsSha256"}
    require(isinstance(proof, Mapping) and set(proof) == fields, "OWNERSHIP_RETIREMENT_EVIDENCE_REQUIRED")
    require(all(proof[k] == request.get(k if k != "requestVersion" else "version")
                for k in ("requestId", "requestVersion", "accountId", "customerId", "region"))
            and proof["connectionId"] == connection.get("connection_id")
            and proof["previousConnectionId"] == connection.get("reconnect_after")
            and bool(re.fullmatch(r"CAC-[a-f0-9]{32}", str(proof["previousConnectionId"])))
            and proof["connectionId"] != proof["previousConnectionId"],
            "OWNERSHIP_RETIREMENT_SCOPE_MISMATCH")
    require(all(is_sha(proof[k]) for k in ("receiptSha256","stateSha256","factsSha256"))
            and bool(re.fullmatch(r"[0-9]+", str(proof["reviewId"])))
            and all(isinstance(proof[k], str) and 0 < len(proof[k]) <= 100
                    for k in ("custodianActor","reviewer","reviewRequestedBy"))
            and proof["reviewer"] not in {proof["custodianActor"], proof["reviewRequestedBy"], request.get("requestedBy")},
            "INDEPENDENT_REVIEW_REQUIRED")
    require(bool(re.fullmatch(r"arn:aws:kms:" + re.escape(request["region"]) + ":" +
                        re.escape(request["accountId"]) + r":key/[a-zA-Z0-9-]+", str(proof["kmsKeyArn"]))),
            "KMS_OWNERSHIP_REQUIRED")


DEDICATED_ACTIONS = {
    "EKS_CLUSTER_ROLE": "CREATE_EKS_CLUSTER_ROLE",
    "EKS_NODE_ROLE": "CREATE_EKS_NODE_ROLE",
    "KMS_KEY": "CREATE_KMS_KEY",
}


def dedicated_names(customer, account, region, environment):
    """Stable for all clusters in one environment. Hash the full, untruncated scope."""
    require(isinstance(environment, str) and 1 <= len(environment) <= 150 and environment.strip() == environment,
            "INVALID_DEDICATED_ENVIRONMENT")
    readable = re.sub("[^a-zA-Z0-9]+", "-", environment).lower().strip("-")[-15:].strip("-") or "env"
    identity = json.dumps([customer, account, region, environment], ensure_ascii=False, separators=(",", ":"))
    suffix = sha256(identity.encode()).hexdigest()[:16]
    owner = customer.removeprefix("CUS-")[:8].lower()
    return {"EKS_CLUSTER_ROLE": f"NaviganEksClusterRole-{owner}-{readable}-{suffix}",
            "EKS_NODE_ROLE": f"NaviganEksNodeRole-{owner}-{readable}-{suffix}",
            "KMS_KEY": f"alias/navigan-{owner}-eks-{readable}-{suffix}"}


def dedicated_scope(request):
    names = dedicated_names(request["customerId"], request["accountId"], request["region"],
                            request["dedicatedEnvironment"])
    missing = request.get("missingResources")
    require(isinstance(missing, list) and 0 < len(missing) == len(set(missing))
            and set(missing) <= set(names)
            and request.get("requestedActions") == [DEDICATED_ACTIONS[k] for k in missing]
            and request.get("desiredResources") == {k: names[k] for k in missing},
            "DEDICATED_PLAN_SCOPE_MISMATCH")
    return names


def validate_fresh_scope(request: Mapping, connection: Mapping, *, historical_ownership: bool,
                         approved_lineage_exists: bool, mandatory_names_present: bool, retirement_proof=None) -> None:
    """Initial create-only scope; no adoption, collision repair or legacy state takeover.

    Historical ownership flags must be derived server-side from the offboarded
    connection and live/account-global lineage records, not a CE checkbox.
    """
    require(request.get("status") == "APPROVED", "PLANNING_APPROVAL_REQUIRED")
    require(request.get("requestedBy") and request.get("decidedBy")
            and request["requestedBy"] != request["decidedBy"], "INDEPENDENT_REVIEW_REQUIRED")
    require(connection.get("status") == "VERIFIED"
            and connection.get("customer_id") == request.get("customerId")
            and connection.get("account_id") == request.get("accountId")
            and connection.get("discovery_role_arn") == request.get("discoveryRoleArn"),
            "VERIFIED_CONNECTION_REQUIRED")
    require(not approved_lineage_exists and not mandatory_names_present, "OWNERSHIP_RECONCILIATION_REQUIRED")
    if request.get("dedicatedEnvironment") is not None:
        require(request.get("dedicatedConnectionId") == connection.get("connection_id")
                and connection.get("connection_id") and not historical_ownership and retirement_proof is None,
                "DEDICATED_CONNECTION_MISMATCH")
        dedicated_scope(request)
        return
    if historical_ownership or connection.get("reconnect_after"):
        require(historical_ownership and retirement_proof is not None, "OWNERSHIP_RECONCILIATION_REQUIRED")
        validate_retirement_proof(request, connection, retirement_proof)
    else:
        require(retirement_proof is None, "OWNERSHIP_RETIREMENT_SCOPE_MISMATCH")
    # Only the initial three-role bootstrap is implemented by this contract.
    # Creating KMS keys or repairing discovery requires their own certified
    # resource specification. Existing KMS is never implicitly adopted here.
    names = request.get("desiredResources") or {}
    required = {"EKS_CLUSTER_ROLE": "CREATE_EKS_CLUSTER_ROLE",
                "EKS_NODE_ROLE": "CREATE_EKS_NODE_ROLE",
                "PROVISIONING_ROLE": "CREATE_PROVISIONING_ROLE",
                "EXTERNAL_ID_SECRET": "REGISTER_EXTERNAL_ID_SECRET"}
    missing, actions = request.get("missingResources"), request.get("requestedActions")
    require(isinstance(missing, list) and isinstance(actions, list)
            and len(missing) == len(actions) == len(required)
            and dict(zip(missing, actions)) == required and set(names) == set(required),
            "UNSUPPORTED_OR_INCOMPLETE_BOOTSTRAP_SCOPE")
    customer, account = request["customerId"], request["accountId"]
    suffix = customer.removeprefix("CUS-")[:24]
    expected = {"EKS_CLUSTER_ROLE": f"NaviganEksClusterRole-{suffix}",
                "EKS_NODE_ROLE": f"NaviganEksNodeRole-{suffix}",
                "PROVISIONING_ROLE": "NaviganProvisioningRole",
                "EXTERNAL_ID_SECRET": f"navigan/provisioning/{customer}/{account}/external-id"}
    require(names == expected, "APPROVED_RESOURCE_NAMES_MISMATCH")


@dataclass(frozen=True)
class PlanCertificate:
    binding_sha256: str
    plan_sha256: str
    plan_json_sha256: str
    artifact_version: str
    resource_count: int
    expires_at: str
    managed_policy_sha256: str = ""

    @property
    def identity(self) -> str:
        return digest(asdict(self))

    def validate(self, binding: Binding, *, now: datetime) -> None:
        require(self.binding_sha256 == binding.identity, "PLAN_BINDING_MISMATCH")
        require(is_sha(self.plan_sha256) and is_sha(self.plan_json_sha256), "INVALID_PLAN_DIGEST")
        require(isinstance(self.artifact_version, str) and bool(self.artifact_version)
                and self.artifact_version != "null" and len(self.artifact_version) <= 1024,
                "IMMUTABLE_ARTIFACT_VERSION_REQUIRED")
        require(type(self.resource_count) is int and self.resource_count > 0, "EMPTY_PLAN")
        require(within(now, datetime.fromisoformat(self.expires_at)), "PLAN_EXPIRED")


def certify_plan(binding: Binding, plan_bytes: bytes, plan: Mapping, expected: Mapping,
                 artifact_version: str, *, now: datetime, expiry: datetime) -> PlanCertificate:
    """Certify an exact create-only saved plan against a separately pinned spec.

    The dedicated worker must obtain JSON from 'terraform show -json' on
    these exact bytes, using the verified image, module and provider lock.
    Expected is an independent complete map of resource address -> resource
    type, exact 'after' object and allowed provider-computed 'after_unknown'
    object. Never derive expected from this plan's contents. Reject data-source
    reads that would be deferred to apply, moves/imports, no-op/updates and
    unknown values not explicitly included in the pinned spec.
    """
    require(digest(expected) == binding.expected_spec_sha256, "EXPECTED_SPEC_DIGEST_MISMATCH")
    require(plan.get("terraform_version") == binding.terraform_version
            and plan.get("format_version") == "1.2", "UNSUPPORTED_TERRAFORM_PLAN_FORMAT")
    require(plan.get("applyable") is True and plan.get("complete") is True and plan.get("errored") is False,
            "PLAN_NOT_COMPLETE")
    require(not plan.get("deferred_changes") and not plan.get("resource_drift")
            and not plan.get("action_invocations"), "DEFERRED_OR_DRIFTED_PLAN")
    require(within(now, expiry) and (expiry - now).total_seconds() <= 3600, "INVALID_PLAN_EXPIRY")
    require(isinstance(plan_bytes, bytes) and len(plan_bytes) > 0, "MISSING_SAVED_PLAN")
    changes = plan.get("resource_changes")
    require(isinstance(changes, list) and len(changes) == len(expected) and len(expected) > 0,
            "RESOURCE_SCOPE_MISMATCH")
    seen = set()
    for resource in changes:
        require(isinstance(resource, dict), "INVALID_RESOURCE_CHANGE")
        address = resource.get("address")
        require(isinstance(address, str) and address in expected and address not in seen,
                "RESOURCE_SCOPE_MISMATCH")
        seen.add(address)
        spec = expected[address]
        require(resource.get("mode") == "managed" and resource.get("type") == spec["type"]
                and spec["type"] in {"aws_iam_role", "aws_iam_role_policy", "aws_iam_role_policy_attachment"}
                and resource.get("provider_name") == "registry.terraform.io/hashicorp/aws"
                and not resource.get("module_address") and not resource.get("previous_address")
                and not resource.get("deposed"), "RESOURCE_IDENTITY_MISMATCH")
        change = resource.get("change") or {}
        require(change.get("actions") == ["create"] and "before" in change and change["before"] is None
                and not change.get("importing") and not change.get("replace_paths"),
                "NON_CREATE_CHANGE")
        require("after" in change and digest(change["after"]) == digest(spec["after"])
                and "after_unknown" in change and digest(change["after_unknown"]) == digest(spec["after_unknown"]),
                "RESOURCE_VALUES_MISMATCH")
    certificate = PlanCertificate(binding.identity, sha256(plan_bytes).hexdigest(), digest(plan),
                                  artifact_version, len(seen), expiry.isoformat())
    certificate.validate(binding, now=now)
    return certificate


@dataclass(frozen=True)
class ExecutionConsent:
    """References independently observed, customer-authorized apply grant."""
    binding_sha256: str
    certificate_sha256: str
    grant_role_arn: str
    grant_role_id: str
    grant_policy_sha256: str
    expires_at: str
    approved_by: str

    def validate(self, binding: Binding, certificate: PlanCertificate, *, requester: str,
                 plan_actor: str, executor: str, now: datetime) -> None:
        certificate.validate(binding, now=now)
        require(self.binding_sha256 == binding.identity
                and self.certificate_sha256 == certificate.identity, "EXECUTION_APPROVAL_STALE")
        require(self.grant_role_arn == binding.role_arn("APPLY")
                and re.fullmatch(r"AROA[A-Z0-9]{16,32}", self.grant_role_id)
                and is_sha(self.grant_policy_sha256), "APPLY_GRANT_BINDING_INVALID")
        require(within(now, datetime.fromisoformat(self.expires_at)), "APPLY_GRANT_EXPIRED")
        require(all(isinstance(actor, str) and actor for actor in
                    (self.approved_by, requester, plan_actor, executor))
                and self.approved_by not in {requester, plan_actor, executor},
                "INDEPENDENT_EXECUTION_APPROVAL_REQUIRED")


def verify_saved_plan(binding: Binding, certificate: PlanCertificate, consent: ExecutionConsent,
                      plan_bytes: bytes, artifact_version: str, *, requester: str, plan_actor: str,
                      executor: str, now: datetime) -> None:
    """Call directly before apply; does not authorize STS or launch a job."""
    consent.validate(binding, certificate, requester=requester, plan_actor=plan_actor,
                     executor=executor, now=now)
    require(artifact_version == certificate.artifact_version
            and sha256(plan_bytes).hexdigest() == certificate.plan_sha256, "SAVED_PLAN_CHANGED")


# Initiation and provider result are distinct durable events. In particular,
# ambiguous start failures may never be retried automatically. Only a verified
# AWS provider build/result can advance a running attempt.
_TRANSITIONS = {
    ("AWAITING_PLAN_AUTHORIZATION", "PLAN_AUTHORIZATION_CONFIRMED"): "READY_TO_PLAN",
    ("READY_TO_PLAN", "PLAN_DISPATCH_INTENT"): "PLAN_STARTING",
    ("PLAN_STARTING", "PLAN_BUILD_BOUND"): "PLAN_RUNNING",
    ("PLAN_RUNNING", "PLAN_CERTIFIED"): "PLAN_READY",
    ("PLAN_RUNNING", "PLAN_FAILED"): "FAILED",
    ("PLAN_READY", "PLAN_REJECTED"): "REJECTED",
    ("PLAN_READY", "EXECUTION_APPROVED"): "AWAITING_APPLY_AUTHORIZATION",
    ("AWAITING_APPLY_AUTHORIZATION", "APPLY_AUTHORIZATION_CONFIRMED"): "READY_TO_APPLY",
    ("READY_TO_APPLY", "APPLY_DISPATCH_INTENT"): "APPLY_STARTING",
    ("APPLY_STARTING", "APPLY_BUILD_BOUND"): "APPLY_RUNNING",
    ("APPLY_RUNNING", "APPLY_SUCCEEDED"): "VERIFY_REQUIRED",
    ("VERIFY_REQUIRED", "VERIFIED"): "COMPLETED",
    ("VERIFY_REQUIRED", "VERIFICATION_FAILED"): "RECONCILIATION_REQUIRED",
    ("PLAN_STARTING", "OUTCOME_UNKNOWN"): "RECONCILIATION_REQUIRED",
    ("APPLY_STARTING", "OUTCOME_UNKNOWN"): "RECONCILIATION_REQUIRED",
    ("APPLY_RUNNING", "APPLY_FAILED"): "RECONCILIATION_REQUIRED",
    ("APPLY_RUNNING", "OUTCOME_UNKNOWN"): "RECONCILIATION_REQUIRED",
}


def transition(state: str, event: str, *, version: int, expected_version: int) -> tuple[str, int]:
    """Pure transition check; database caller must perform CAS under account lock."""
    require(type(version) is int and version > 0 and version == expected_version, "CONCURRENT_UPDATE")
    target = _TRANSITIONS.get((state, event))
    require(target is not None, "INVALID_BOOTSTRAP_TRANSITION")
    return target, version + 1
