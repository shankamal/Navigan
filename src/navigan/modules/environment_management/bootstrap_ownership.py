"""Read-only ownership evidence and an independent review intake.

A completed account offboarding proves revocation of the former discovery
grant, not retirement of arbitrary customer-managed Terraform state. This
review intentionally has no release/approve-for-execution transition. The
immutable history is scoped to the current remediation; no former customer
identifier, credentials, state bytes or secret references are returned.
"""
from .bootstrap_contract import digest, require
import re

SCHEMA = "environment_management."
REQUESTED = "OWNERSHIP_REVIEW_REQUESTED"
RECORDED = "OWNERSHIP_REVIEW_RECORDED"
OUTCOMES = {"STATE_RETIREMENT_EVIDENCE_REQUIRED", "OWNERSHIP_CONFLICT"}


def ownership_facts(db, request, connection):
    old = db.execute(
        "SELECT count(*) AS n, coalesce(bool_and("
        "coalesce(offboarding->>'discoveryAssumption'='DENIED',false) "
        "AND coalesce(offboarding->>'completedAt','')<>'' "
        "AND coalesce(offboarding->>'completedBy','')<>'' "
        "AND coalesce(offboarding->>'revocationEvidence','')<>''),false) AS verified "
        "FROM " + SCHEMA + "cloud_connections WHERE account_id=%s AND status='OFFBOARDED'",
        [request["accountId"]],
    ).fetchone()
    other = db.execute(
        "SELECT 1 FROM " + SCHEMA + "bootstrap_remediation_requests WHERE account_id=%s "
        "AND request_id<>%s AND status NOT IN ('REJECTED','REQUESTED') LIMIT 1",
        [request["accountId"], request["requestId"]],
    ).fetchone()
    lineage = db.execute(
        "SELECT 1 FROM " + SCHEMA + "bootstrap_execution_lineages WHERE account_id=%s",
        [request["accountId"]],
    ).fetchone()
    previous = bool(connection.get("reconnect_after") or old["n"] or other or lineage)
    # A positive discovery-revocation record is deliberately not a claim that
    # the previous provisioning role, KMS key or external state was retired.
    return {"previousOwnership": previous,
            "recordedDiscoveryRevocation": bool(old["n"] and old["verified"]),
            "priorBootstrapRecord": bool(other or lineage),
            "stateRetirementVerified": False}


def latest_review(db, request, connection):
    row = db.execute(
        "SELECT history_id,status,performed_by,performed_at,details FROM " + SCHEMA
        + "bootstrap_remediation_history WHERE request_id=%s AND status IN (%s,%s) "
        "AND details->>'connectionId'=%s AND details->>'requestVersion'=%s "
        "ORDER BY history_id DESC LIMIT 1",
        [request["requestId"], REQUESTED, RECORDED, connection["connection_id"], str(request["version"])],
    ).fetchone()
    if not row:
        return {"status": "NOT_REQUESTED"}
    details = row["details"]
    return {"status": "AWAITING_REVIEW" if row["status"] == REQUESTED else "REVIEW_RECORDED",
            "reviewId": str(row["history_id"]), "actor": row["performed_by"],
            "evidenceReference": details.get("evidenceReference") or "",
            "outcome": details.get("outcome"), "factsSha256": details["factsSha256"]}


def submit_review(db, service, request, connection, body, actor):
    require(request["status"] == "APPROVED" and body["version"] == request["version"],
            "BOOTSTRAP_CONTEXT_CHANGED")
    facts = ownership_facts(db, request, connection)
    require(facts["previousOwnership"], "OWNERSHIP_REVIEW_NOT_REQUIRED")
    latest = latest_review(db, request, connection)
    context = {"connectionId": connection["connection_id"], "requestVersion": request["version"],
               "factsSha256": digest(facts), "facts": facts}
    if body["action"] == "requestOwnershipReview":
        reference = body["evidenceReference"]
        # Accept ticket IDs only, not URLs, AWS credentials, free text or state.
        require(isinstance(reference, str) and (not reference or
                re.fullmatch(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,15}", reference)), "INVALID_EVIDENCE_REFERENCE")
        if latest["status"] == "AWAITING_REVIEW":
            require(latest["evidenceReference"] == reference, "OWNERSHIP_REVIEW_ALREADY_PENDING")
            return
        service._history(request["requestId"], REQUESTED, {**context, "evidenceReference": reference})
    else:
        require(latest["status"] == "AWAITING_REVIEW" and latest["reviewId"] == body["reviewId"],
                "OWNERSHIP_REVIEW_CHANGED")
        require(actor not in {request["requestedBy"], latest["actor"]}, "INDEPENDENT_REVIEW_REQUIRED")
        require(latest["factsSha256"] == context["factsSha256"], "OWNERSHIP_REVIEW_CHANGED")
        require(isinstance(body["outcome"], str) and body["outcome"] in OUTCOMES, "INVALID_REVIEW_OUTCOME")
        # No outcome can authorize a fresh lineage, even after review.
        service._history(request["requestId"], RECORDED, {
            **context, "reviewId": latest["reviewId"], "reviewRequestedBy": latest["actor"],
            "evidenceReference": latest["evidenceReference"], "outcome": body["outcome"],
        })
