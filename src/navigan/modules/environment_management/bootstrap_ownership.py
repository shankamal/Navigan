"""Read-only ownership evidence and an independent review intake.

A completed account offboarding proves revocation of the former discovery
grant, not retirement of arbitrary customer-managed Terraform state. This
positive review requires a separately registered authority record, inserted
by the platform database administrator, never by the application principal.
Immutable review history is scoped to the current remediation.
"""
from .bootstrap_contract import digest, require, validate_retirement_proof
import re

SCHEMA = "environment_management."
REQUESTED = "OWNERSHIP_REVIEW_REQUESTED"
RECORDED = "OWNERSHIP_REVIEW_RECORDED"
OUTCOMES = {"STATE_RETIREMENT_EVIDENCE_REQUIRED", "OWNERSHIP_CONFLICT"}


def ownership_facts(db, request, connection, lineage_id=None):
    old = db.execute(
        "SELECT count(*) AS n, coalesce(bool_and("
        "coalesce(offboarding->>'discoveryAssumption'='DENIED',false) "
        "AND coalesce(offboarding->>'completedAt','')<>'' "
        "AND coalesce(offboarding->>'completedBy','')<>'' "
        "AND coalesce(offboarding->>'revocationEvidence','')<>''),false) AS verified, "
        "jsonb_agg(jsonb_build_array(connection_id,offboarding->>'completedAt',"
        "offboarding->>'completedBy',offboarding->>'discoveryAssumption',"
        "offboarding->>'revocationEvidence') ORDER BY connection_id) AS history "
        "FROM " + SCHEMA + "cloud_connections WHERE account_id=%s AND status='OFFBOARDED'",
        [request["accountId"]],
    ).fetchone()
    other = db.execute(
        "SELECT 1 FROM " + SCHEMA + "bootstrap_remediation_requests WHERE account_id=%s "
        "AND dedicated_environment IS NULL AND request_id<>%s AND status NOT IN ('REJECTED','REQUESTED') LIMIT 1",
        [request["accountId"], request["requestId"]],
    ).fetchone()
    lineage = db.execute(
        "SELECT 1 FROM " + SCHEMA + "bootstrap_execution_lineages WHERE account_id=%s "
        "AND plan_request_id IS NULL AND lineage_id IS DISTINCT FROM %s",
        [request["accountId"], lineage_id],
    ).fetchone()
    previous = bool(connection.get("reconnect_after") or old["n"] or other or lineage)
    # A positive discovery-revocation record is deliberately not a claim that
    # the previous provisioning role, KMS key or external state was retired.
    return {"previousOwnership": previous,
            "recordedDiscoveryRevocation": bool(old["n"] and old["verified"]),
            "priorBootstrapRecord": bool(other or lineage),
            "priorGovernedLineage": bool(lineage),
            "historicalConnectionSha256": digest(old.get("history")),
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
            "outcome": details.get("outcome"), "factsSha256": details["factsSha256"],
            "retirementEvidenceSha256": details.get("retirementEvidenceSha256"),
            "reviewRequestedBy": details.get("reviewRequestedBy")}


def registered_retirement(db, request, connection, facts):
    """Read-only trusted registry; do not derive authority from browser input."""
    if (not facts["previousOwnership"] or not facts["recordedDiscoveryRevocation"]
            or facts["priorGovernedLineage"] or not connection.get("reconnect_after")):
        return None
    row = db.execute(
        "SELECT t.* FROM " + SCHEMA + "bootstrap_legacy_retirements t "
        "JOIN " + SCHEMA + "cloud_connections p ON p.connection_id=t.previous_connection_id "
        "WHERE t.request_id=%s AND t.request_version=%s AND t.account_id=%s "
        "AND t.customer_id=%s AND t.region=%s AND t.connection_id=%s AND t.previous_connection_id=%s "
        "AND p.account_id=t.account_id AND p.status='OFFBOARDED' "
        "AND p.offboarding->>'discoveryAssumption'='DENIED' "
        "AND NOT EXISTS (SELECT 1 FROM " + SCHEMA + "cloud_connections c "
        "WHERE c.account_id=t.account_id AND c.connection_id<>t.connection_id AND c.status<>'OFFBOARDED') "
        "AND NOT EXISTS (SELECT 1 FROM " + SCHEMA + "bootstrap_remediation_requests r "
        "WHERE r.account_id=t.account_id AND r.request_id<>t.request_id "
        "AND r.status IN ('PLAN_RUNNING','PLAN_READY','APPLY_RUNNING'))",
        [request["requestId"], request["version"], request["accountId"], request["customerId"],
         request["region"], connection["connection_id"], connection["reconnect_after"]],
    ).fetchone()
    if not row:
        return None
    return {"requestId": row["request_id"], "requestVersion": row["request_version"],
            "accountId": row["account_id"], "customerId": row["customer_id"], "region": row["region"],
            "connectionId": row["connection_id"], "previousConnectionId": row["previous_connection_id"],
            "receiptSha256": row["receipt_sha256"], "stateSha256": row["state_sha256"],
            "kmsKeyArn": row["kms_key_arn"], "custodianActor": row["custodian_actor"]}


def approved_retirement(request, connection, facts, registry, review):
    if (not registry or review.get("outcome") != "RETIREMENT_VERIFIED"
            or review.get("status") != "REVIEW_RECORDED"
            or review.get("factsSha256") != digest(facts)
            or review.get("retirementEvidenceSha256") != digest(registry)):
        return None
    proof = {**registry, "reviewId": review["reviewId"], "reviewer": review["actor"],
             "reviewRequestedBy": review["reviewRequestedBy"], "factsSha256": digest(facts)}
    validate_retirement_proof(request, connection, proof)
    return proof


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
        if body["action"] == "confirmOwnershipRetirement":
            registry = registered_retirement(db, request, connection, facts)
            require(registry is not None and body["evidenceSha256"] == digest(registry),
                    "OWNERSHIP_RETIREMENT_EVIDENCE_REQUIRED")
            require(actor != registry["custodianActor"], "INDEPENDENT_REVIEW_REQUIRED")
            proof = {**registry, "reviewId": latest["reviewId"], "reviewer": actor,
                     "reviewRequestedBy": latest["actor"], "factsSha256": digest(facts)}
            validate_retirement_proof(request, connection, proof)
            result = {"outcome": "RETIREMENT_VERIFIED", "retirementEvidenceSha256": digest(registry)}
        else:
            require(isinstance(body["outcome"], str) and body["outcome"] in OUTCOMES, "INVALID_REVIEW_OUTCOME")
            result = {"outcome": body["outcome"]}
        service._history(request["requestId"], RECORDED, {
            **context, "reviewId": latest["reviewId"], "reviewRequestedBy": latest["actor"],
            "evidenceReference": latest["evidenceReference"], **result,
        })
