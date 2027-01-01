"""Persistence for the opt-in governed bootstrap execution ledger.

Caller must authenticate the principal, validate the scoped customer, and
acquire the existing physical-account advisory lock before opening this
repository. One DB transaction per method. Commit dispatch intent before
calling CodeBuild; never combine start_build with an uncommitted transaction.
This module does not grant API access to the new tables.
"""
from datetime import datetime, timezone
import json

from .bootstrap_contract import (
    Binding, PlanCertificate, digest, is_sha, require, transition,
)
from .bootstrap_dispatch import Dispatch

SCHEMA = "environment_management."


def _insert(db, table, values):
    # Table names and keys are internal constants only, never caller input.
    db.execute(f"INSERT INTO {SCHEMA + table} ({','.join(values)}) VALUES "
               f"({','.join(['%s'] * len(values))})", list(values.values()))


def binding_from(row):
    return Binding(row["request_id"], row["request_version"], row["customer_id"], row["account_id"],
                   row["region"], row["connection_id"], row["lineage_id"], row["module_sha256"],
                   row["image_sha256"], row["expected_spec_sha256"], row["terraform_version"])


def certificate_from(row, binding):
    return PlanCertificate(binding.identity, row["plan_sha256"], row["plan_json_sha256"],
                           row["artifact_version"], row["resource_count"],
                           row["expires_at"].astimezone(timezone.utc).isoformat(), row["managed_policy_sha256"])


class BootstrapLedger:
    def __init__(self, db, binding: Binding, actor: str):
        require(isinstance(actor, str) and 0 < len(actor) <= 100, "INVALID_ACTOR")
        self.db, self.binding, self.actor = db, binding, actor

    def _run(self):
        b = self.binding
        row = self.db.execute(
            "SELECT * FROM environment_management.bootstrap_execution_runs WHERE request_id=%s "
            "AND customer_id=%s AND account_id=%s AND connection_id=%s FOR UPDATE",
            [b.request_id, b.customer_id, b.account_id, b.connection_id],
        ).fetchone()
        require(row is not None and binding_from(row) == b and row["binding_sha256"] == b.identity,
                "BOOTSTRAP_RUN_SCOPE_MISMATCH")
        return row

    def create(self, *, ownership_evidence_sha256, dedicated=False):
        """Only after current authoritative ownership/scope checks. Unique
        account reservation is a second defense; never release it on failure."""
        b = self.binding
        require(is_sha(ownership_evidence_sha256), "OWNERSHIP_EVIDENCE_REQUIRED")
        _insert(self.db, "bootstrap_execution_lineages", {
            "lineage_id": b.lineage_id, "account_id": b.account_id, "customer_id": b.customer_id,
            "connection_id": b.connection_id, "created_by": self.actor,
            "ownership_evidence_sha256": ownership_evidence_sha256,
            **({"plan_request_id": b.request_id} if dedicated else {}),
        })
        _insert(self.db, "bootstrap_execution_runs", {
            "request_id": b.request_id, "customer_id": b.customer_id, "account_id": b.account_id,
            "region": b.region, "connection_id": b.connection_id, "lineage_id": b.lineage_id,
            "request_version": b.request_version, "binding_sha256": b.identity,
            "module_sha256": b.module_sha256, "image_sha256": b.image_sha256,
            "expected_spec_sha256": b.expected_spec_sha256, "terraform_version": b.terraform_version,
            "initiated_by": self.actor,
        })
        self._event("RUN_RESERVED", 1, {"ownershipEvidenceSha256": ownership_evidence_sha256})

    def _event(self, event, version, evidence):
        _insert(self.db, "bootstrap_execution_events", {
            "request_id": self.binding.request_id, "version": version, "event": event,
            "actor": self.actor, "evidence_sha256": digest(evidence),
        })

    def _advance(self, row, event, expected_version, evidence):
        target, version = transition(row["status"], event, version=row["version"],
                                     expected_version=expected_version)
        updated = self.db.execute(
            "UPDATE environment_management.bootstrap_execution_runs "
            "SET status=%s,version=%s,updated_at=now() WHERE request_id=%s AND version=%s AND status=%s "
            "AND binding_sha256=%s RETURNING version",
            [target, version, self.binding.request_id, row["version"], row["status"], self.binding.identity],
        ).fetchone()
        require(updated is not None and updated["version"] == version, "CONCURRENT_UPDATE")
        self._event(event, version, evidence)
        return {"status": target, "version": version}

    def confirm_authorization(self, phase, expected_version, template_sha256):
        """CE confirms customer admin installed consent template. Not proof
        of a working role. The dedicated worker independently verifies it."""
        require(phase in {"PLAN", "APPLY"} and is_sha(template_sha256), "INVALID_AUTHORIZATION_REFERENCE")
        row = self._run()
        return self._advance(row, phase + "_AUTHORIZATION_CONFIRMED", expected_version,
                             {"templateSha256": template_sha256})

    def dispatch_intent(self, dispatch: Dispatch, expected_version):
        require(dispatch.binding == self.binding, "DISPATCH_BINDING_MISMATCH")
        row = self._run()
        # Validate before inserting the unique attempt. Caller must commit
        # the attempt and transition before calling the provider.
        transition(row["status"], dispatch.phase + "_DISPATCH_INTENT", version=row["version"],
                   expected_version=expected_version)
        _insert(self.db, "bootstrap_execution_attempts", {
            "request_id": self.binding.request_id, "phase": dispatch.phase, "attempt_id": dispatch.attempt_id,
            "initiated_by": self.actor, "plan_generation": row["plan_generation"], "dispatch_sha256": dispatch.identity,
            "input_sha256": dispatch.input_sha256, "input_version": dispatch.input_version,
            "project_arn": dispatch.project_arn, "worker_role_arn": dispatch.worker_role_arn,
            "image_uri": dispatch.image_uri, "buildspec_sha256": dispatch.buildspec_sha256,
        })
        return self._advance(row, dispatch.phase + "_DISPATCH_INTENT", expected_version,
                             {"dispatchSha256": dispatch.identity, "attemptId": dispatch.attempt_id})

    def _attempt(self, dispatch):
        require(dispatch.binding == self.binding, "DISPATCH_BINDING_MISMATCH")
        attempt = self.db.execute(
            "SELECT a.*,b.build_arn FROM environment_management.bootstrap_execution_attempts a "
            "LEFT JOIN environment_management.bootstrap_execution_builds b USING(attempt_id) "
            "WHERE a.request_id=%s AND a.phase=%s AND a.attempt_id=%s "
            "AND a.plan_generation=(SELECT plan_generation FROM environment_management.bootstrap_execution_runs "
            "WHERE request_id=a.request_id)",
            [self.binding.request_id, dispatch.phase, dispatch.attempt_id],
        ).fetchone()
        require(attempt is not None and attempt["dispatch_sha256"] == dispatch.identity,
                "DISPATCH_ATTEMPT_MISMATCH")
        return attempt

    def bind_provider(self, dispatch, proof, expected_version):
        row = self._run()
        attempt = self._attempt(dispatch)
        require(attempt.get("build_arn") is None and proof.get("dispatchSha256") == dispatch.identity
                and proof.get("buildArn", "").startswith(dispatch.project_arn.replace(":project/", ":build/") + ":"),
                "BUILD_BINDING_MISMATCH")
        _insert(self.db, "bootstrap_execution_builds", {"attempt_id": dispatch.attempt_id,
                                                       "build_arn": proof["buildArn"]})
        return self._advance(row, dispatch.phase + "_BUILD_BOUND", expected_version, proof)

    def uncertain(self, dispatch, expected_version):
        row = self._run()
        self._attempt(dispatch)
        return self._advance(row, "OUTCOME_UNKNOWN", expected_version, {"attemptId": dispatch.attempt_id})

    def _proof(self, dispatch, provider, artifact_version, result_sha256):
        attempt = self._attempt(dispatch)
        require(attempt.get("build_arn") and provider.get("buildArn") == attempt["build_arn"]
                and provider.get("dispatchSha256") == dispatch.identity and provider.get("complete") is True
                and provider.get("status") == "SUCCEEDED" and is_sha(result_sha256)
                and isinstance(artifact_version, str) and 0 < len(artifact_version) <= 1024
                and artifact_version != "null", "PROVIDER_RESULT_UNVERIFIED")
        _insert(self.db, "bootstrap_execution_results", {"attempt_id": dispatch.attempt_id,
                                                         "result_sha256": result_sha256,
                                                         "artifact_version": artifact_version})
        return attempt

    def _grant(self, phase, evidence, now, cycle):
        import re
        require(evidence.get("bindingSha256") == self.binding.identity
                and evidence.get("roleArn") == self.binding.role_arn(phase)
                and re.fullmatch(r"AROA[A-Z0-9]{16,32}", evidence.get("roleId", ""))
                and is_sha(evidence.get("policySha256")), "GRANT_EVIDENCE_MISMATCH")
        expires = datetime.fromisoformat(evidence["expiresAt"].replace("Z", "+00:00"))
        # A successful worker may finish near expiration. The DB only records
        # a currently valid grant; expired results require reconciliation.
        require(expires > now and (expires - now).total_seconds() <= 3600, "GRANT_EXPIRED")
        _insert(self.db, "bootstrap_execution_grants", {
            "request_id": self.binding.request_id, "phase": phase, "role_arn": evidence["roleArn"],
            "role_id": evidence["roleId"], "policy_sha256": evidence["policySha256"],
            "approval_cycle": cycle, "verified_at": now, "expires_at": expires,
        })

    def accept_plan(self, dispatch, provider, evidence, artifact_version, result_sha256, expected_version, *, now):
        require(dispatch.phase == "PLAN", "INVALID_BOOTSTRAP_PHASE")
        row = self._run()
        transition(row["status"], "PLAN_CERTIFIED", version=row["version"], expected_version=expected_version)
        cert = PlanCertificate(**evidence["certificate"])
        cert.validate(self.binding, now=now)
        require(cert.identity == evidence["certificateSha256"] and
                cert.managed_policy_sha256 == digest(evidence["managedPolicyRecords"]),
                "PLAN_CERTIFICATE_MISMATCH")
        actor = self._proof(dispatch, provider, artifact_version, result_sha256)["initiated_by"]
        self._grant("PLAN", evidence["grant"], now, row.get("approval_cycle", 0))
        _insert(self.db, "bootstrap_execution_certificates", {
            "request_id": self.binding.request_id, "certificate_sha256": cert.identity,
            "approval_cycle": row.get("approval_cycle", 0),
            "plan_sha256": cert.plan_sha256, "plan_json_sha256": cert.plan_json_sha256,
            "managed_policy_sha256": cert.managed_policy_sha256, "artifact_version": cert.artifact_version,
            "resource_count": cert.resource_count, "plan_actor": actor, "certified_at": now,
            "expires_at": datetime.fromisoformat(cert.expires_at),
        })
        return self._advance(row, "PLAN_CERTIFIED", expected_version,
                             {"certificateSha256": cert.identity, "resultSha256": result_sha256})

    def recover_expired_plan(self, dispatch, provider, certificate, artifact_version, result_sha256,
                             expected_version, authorization_expiry, state_evidence_sha256, *, now):
        """Record a completed expired result without certifying it or granting apply.

        The caller verifies the private result, expired grant, remote state and
        exact build under the account lock. SQL independently fences all
        ledger-side prerequisites. Prior attempts and authorizations stay immutable.
        """
        row = self._run()
        require(dispatch.phase == "PLAN" and row["status"] == "PLAN_RUNNING"
                and row["version"] == expected_version and is_sha(state_evidence_sha256),
                "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED")
        expires = datetime.fromisoformat(certificate.expires_at)
        require(certificate.binding_sha256 == self.binding.identity
                and expires <= now and authorization_expiry <= now,
                "EXPIRED_PLAN_RECOVERY_NOT_ALLOWED")
        # Retain the original immutable result, never a live certificate.
        self._proof(dispatch, provider, artifact_version, result_sha256)
        generation = row["plan_generation"]
        _insert(self.db, "bootstrap_expired_plan_recoveries", {
            "request_id": self.binding.request_id, "plan_generation": generation,
            "run_version": expected_version, "attempt_id": dispatch.attempt_id,
            "certificate_sha256": certificate.identity, "result_sha256": result_sha256,
            "certificate_expires_at": expires, "authorization_expires_at": authorization_expiry,
            "state_evidence_sha256": state_evidence_sha256, "actor": self.actor,
        })
        version = expected_version + 1
        updated = self.db.execute(
            "UPDATE environment_management.bootstrap_execution_runs "
            "SET status='AWAITING_PLAN_AUTHORIZATION',version=%s,updated_at=now(),plan_generation=%s "
            "WHERE request_id=%s AND version=%s AND status='PLAN_RUNNING' AND plan_generation=%s "
            "AND binding_sha256=%s RETURNING version",
            [version, generation + 1, self.binding.request_id, expected_version, generation, self.binding.identity],
        ).fetchone()
        require(updated is not None and updated["version"] == version, "CONCURRENT_UPDATE")
        self._event("EXPIRED_PLAN_RECOVERED", version, {"attemptId": dispatch.attempt_id,
            "certificateSha256": certificate.identity, "resultSha256": result_sha256,
            "stateEvidenceSha256": state_evidence_sha256, "retiredGeneration": generation})
        return {"status": "AWAITING_PLAN_AUTHORIZATION", "version": version}

    def renew_shared_plan(self, expected_version, review_id, evidence, release, reason):
        """Open planning only. The trigger independently checks the expired cycle."""
        row = self._run()
        require(row["status"] == "AWAITING_APPLY_AUTHORIZATION" and row["version"] == expected_version,
                "CONCURRENT_UPDATE")
        _insert(self.db, "bootstrap_plan_renewals", {
            "request_id": self.binding.request_id, "plan_generation": row["plan_generation"],
            "run_version": expected_version, "review_id": review_id, "approved_by": self.actor,
            "decision_reason": reason, "certificate_sha256": evidence["certificateSha256"],
            "previous_binding_sha256": self.binding.identity, "binding_sha256": evidence["bindingSha256"],
            "inventory_sha256": evidence["inventorySha256"], "state_sha256": evidence["stateSha256"],
            "release": json.dumps(release),
        })
        updated = self.db.execute(
            "UPDATE environment_management.bootstrap_execution_runs "
            "SET status='AWAITING_PLAN_AUTHORIZATION',version=version+1,updated_at=now(),plan_generation=plan_generation+1 "
            "WHERE request_id=%s AND version=%s AND binding_sha256=%s RETURNING *",
            [self.binding.request_id, expected_version, self.binding.identity],
        ).fetchone()
        require(updated and updated["binding_sha256"] == binding_from(updated).identity == evidence["bindingSha256"]
                and updated["approval_cycle"] == updated["plan_generation"], "BOOTSTRAP_CONTEXT_CHANGED")
        self._event("SHARED_PLAN_RENEWAL_APPROVED", updated["version"], {**evidence, "reviewId": review_id})

    def decide_plan(self, *, approved, certificate_sha256, expected_version, reason, requester, now):
        row = self._run()
        record = self.db.execute("SELECT * FROM environment_management.bootstrap_execution_certificates "
                                 "WHERE request_id=%s AND approval_cycle=%s",
                                 [self.binding.request_id, row.get("approval_cycle", 0)]).fetchone()
        require(record is not None and record["certificate_sha256"] == certificate_sha256
                and certificate_from(record, self.binding).identity == certificate_sha256,
                "CERTIFICATE_DECISION_STALE")
        certificate_from(record, self.binding).validate(self.binding, now=now)
        require(self.actor not in {requester, record["plan_actor"], row["initiated_by"]},
                "INDEPENDENT_EXECUTION_APPROVAL_REQUIRED")
        require(type(approved) is bool and isinstance(reason, str) and 0 < len(reason.strip()) <= 2000,
                "DECISION_REASON_REQUIRED")
        if approved:
            _insert(self.db, "bootstrap_execution_approvals", {
                "request_id": self.binding.request_id, "certificate_sha256": certificate_sha256,
                "approval_cycle": row.get("approval_cycle", 0), "approved_by": self.actor, "decision_reason": reason,
            })
        return self._advance(row, "EXECUTION_APPROVED" if approved else "PLAN_REJECTED", expected_version,
                             {"certificateSha256": certificate_sha256, "reason": reason})

    def accept_apply(self, dispatch, provider, evidence, artifact_version, result_sha256, expected_version, *, now):
        require(dispatch.phase == "APPLY", "INVALID_BOOTSTRAP_PHASE")
        row = self._run()
        transition(row["status"], "APPLY_SUCCEEDED", version=row["version"], expected_version=expected_version)
        approval = self.db.execute("SELECT * FROM environment_management.bootstrap_execution_approvals "
                                   "WHERE request_id=%s AND approval_cycle=%s",
                                   [self.binding.request_id, row.get("approval_cycle", 0)]).fetchone()
        require(approval is not None and approval["certificate_sha256"] == evidence["certificateSha256"]
                and evidence.get("stateKey") == self.binding.state_key
                and evidence.get("outcome") == "VERIFY_REQUIRED"
                and is_sha(evidence.get("stateEvidence", {}).get("sha256")), "APPLY_RESULT_MISMATCH")
        attempt = self._proof(dispatch, provider, artifact_version, result_sha256)
        require(approval["approved_by"] != attempt["initiated_by"], "INDEPENDENT_EXECUTION_APPROVAL_REQUIRED")
        self._grant("APPLY", evidence["grant"], now, row.get("approval_cycle", 0))
        return self._advance(row, "APPLY_SUCCEEDED", expected_version,
                             {"certificateSha256": approval["certificate_sha256"], "resultSha256": result_sha256})

    def expired_preview(self, dispatch, provider, version, checksum, expected_version):
        require(dispatch.phase == "PLAN", "DEDICATED_PLAN_ONLY")
        row = self._run()
        self._proof(dispatch, provider, version, checksum)
        return self._advance(row, "PLAN_FAILED", expected_version, {"expiredPreview": checksum})

    def failed(self, dispatch, provider, expected_version):
        row = self._run()
        attempt = self._attempt(dispatch)
        require(provider.get("buildArn") == attempt["build_arn"] and provider.get("dispatchSha256") == dispatch.identity
                and provider.get("complete") is True
                and provider.get("status") in {"FAILED", "FAULT", "STOPPED", "TIMED_OUT"},
                "PROVIDER_FAILURE_UNVERIFIED")
        return self._advance(row, dispatch.phase + "_FAILED", expected_version, provider)

    def verify(self, verified, evidence_sha256, expected_version):
        """Caller validates the real provisioning role, exact registered
        secret, and fresh discovery against the certified names before verified=True."""
        require(type(verified) is bool and is_sha(evidence_sha256), "VERIFICATION_EVIDENCE_REQUIRED")
        row = self._run()
        return self._advance(row, "VERIFIED" if verified else "VERIFICATION_FAILED", expected_version,
                             {"verificationEvidenceSha256": evidence_sha256})
