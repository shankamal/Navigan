"""Non-destructive cloud-account relinquishment using existing ownership archival."""
import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone

from botocore.exceptions import ClientError
from navigan.shared.errors import ApiError
from navigan.modules.customer_management.repository import json_text
from navigan.modules.cluster_management.repository import Repository as ClusterRepository

# The same lock serializes account registration, legacy discovery and environment
# changes. Caller first locks its scoped customer row, then the physical account.
def account_lock(db, account):
    db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ["cloud-account:" + account])


def assert_account_available(db, account, customer=None, *, registration=False):
    if not account:
        return
    account_lock(db, account)
    # Never allow access while relinquishment is in progress. A completed
    # handover is historical, but legacy paths must remain closed until a
    # newly verified connection exists for the explicitly scoped customer.
    if db.execute(
        "SELECT 1 FROM environment_management.cloud_connections c WHERE c.account_id=%s "
        "AND (c.status IN ('OFFBOARD_REQUESTED','OFFBOARDING') OR "
        "(c.status='OFFBOARDED' AND NOT %s AND NOT EXISTS ("
        "SELECT 1 FROM environment_management.cloud_connections n "
        "WHERE n.account_id=c.account_id AND n.customer_id=%s AND n.status='VERIFIED' "
        "AND n.reconnect_after IS NOT NULL))) LIMIT 1",
        [account, registration, customer],
    ).fetchone():
        raise ApiError(409, "CLOUD_ACCOUNT_OFFBOARDING",
                       "Account offboarding is in progress or fresh registered discovery authorization is required.")


def audit(service, row, action, evidence):
    service.db.execute(
        "INSERT INTO environment_management.cloud_connection_history "
        "(event_id,connection_id,action,actor,evidence) VALUES (%s,%s,%s,%s,%s::jsonb)",
        ["CAE-" + uuid.uuid4().hex, row["connection_id"], action, service.principal.user_id, json_text(evidence)],
    )


def _accounts(row):
    def account(config):
        value = (config or {}).get("account", {})
        return value.get("accountId") if isinstance(value, dict) else None
    snapshot = row.get("approved_snapshot") or {}
    return {x for x in (account(row["configuration"]), account(snapshot.get("configuration"))) if x}


def inventory(service, row, lock=False):
    db, account, customer = service.db, row["account_id"], row["customer_id"]
    # Compare BOTH current and immutable approved configurations. Never detach
    # an environment which has a live association with another account.
    envs = db.execute(
        """SELECT e.*,v.snapshot AS approved_snapshot FROM environment_management.environments e
        LEFT JOIN environment_management.environment_versions v
          ON v.environment_id=e.environment_id AND v.version=e.approved_version
        WHERE e.provider_code='AWS' AND
         (e.configuration#>>'{account,accountId}'=%s OR
          v.snapshot#>>'{configuration,account,accountId}'=%s)
        ORDER BY e.environment_id""" + (" FOR UPDATE OF e" if lock else ""), [account, account],
    ).fetchall()
    clusters = db.execute(
        """SELECT k.*,v.snapshot#>>'{configuration,account,accountId}' AS pinned_account,
               v.snapshot#>>'{configuration,location,region}' AS pinned_region
        FROM cluster_management.clusters k
        JOIN environment_management.environment_versions v
          ON v.environment_id=k.environment_id AND v.version=k.environment_approved_version
        WHERE (split_part(k.provisioning_role_arn,':',5)=%s OR
          v.snapshot#>>'{configuration,account,accountId}'=%s OR k.environment_id=ANY(%s))
        AND coalesce(k.workflow->>'ownershipStatus','')<>'ARCHIVED'
        AND k.status<>'DELETED' ORDER BY k.cluster_id""" + (" FOR UPDATE OF k" if lock else ""),
        [account, account, [e["environment_id"] for e in envs]],
    ).fetchall()
    blockers = []
    own_envs, own_clusters = [], []
    for e in envs:
        if e["status"] == "DEACTIVATED" and e.get("approved_status") not in {"ACTIVE", "SUSPENDED"}:
            continue
        if e["customer_id"] != customer or _accounts(e) != {account}:
            blockers.append("Conflicting or cross-customer environment binding requires administrator review.")
        else:
            own_envs.append(e)
    for k in clusters:
        if (k["customer_id"] != customer or k["pinned_account"] != account
                or k["provisioning_role_arn"].split(":")[4:5] != [account]):
            blockers.append("Conflicting or cross-customer cluster binding requires administrator review.")
        else:
            own_clusters.append(k)
            if k["status"] not in {"ACTIVE", "STOPPED", "DRAFT", "REJECTED", "CANCELLED"}:
                blockers.append(f"{k['cluster_name']}: resolve cluster state {k['status']} before offboarding.")
    # Do not disturb saved or executing work, or independently approved
    # migration workers. These must be explicitly resolved first.
    if own_clusters:
        busy = db.execute(
            "SELECT DISTINCT a.cluster_id,a.kind FROM environment_management.cloud_offboarding_activity a "
            "WHERE a.cluster_id=ANY(%s) ORDER BY a.cluster_id,a.kind",
            [[k["cluster_id"] for k in own_clusters]],
        ).fetchall()
        labels = {k["cluster_id"]: k["cluster_name"] for k in own_clusters}
        blockers.extend(f"{labels[b['cluster_id']]}: {b['kind']} requires resolution." for b in busy)
    if db.execute(
        "SELECT 1 FROM environment_management.bootstrap_remediation_requests WHERE customer_id=%s "
        "AND account_id=%s AND status NOT IN ('COMPLETED','REJECTED') "
        # A closed plan-only preview cannot have changed the account. Keep all
        # outstanding requests and failed account provisioning as blockers.
        "AND (dedicated_environment IS NULL OR status<>'FAILED') LIMIT 1",
        [customer, account],
    ).fetchone():
        blockers.append("Resolve outstanding account setup/remediation requests.")
    plan = {
        "environments": [{"id": e["environment_id"], "name": e["environment_name"],
                          "status": e["status"], "version": e["version"]} for e in own_envs],
        "clusters": [{"id": k["cluster_id"], "name": k["cluster_name"],
                     "status": k["status"], "version": k["version"]} for k in own_clusters],
        "blockers": sorted(set(blockers)),
        "revocation": {
            "discoveryRoleArn": row["discovery_role_arn"],
            "provisioningRoleArns": sorted({k["provisioning_role_arn"] for k in own_clusters}),
            "regions": sorted({row["default_region"], *[k["pinned_region"] for k in own_clusters if k["pinned_region"]]}),
        },
    }
    plan["digest"] = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return plan, own_envs, own_clusters


def _detach(service, row, envs, clusters, reason, correlation):
    db = service.db
    actor = service.principal.user_id
    now = datetime.now(timezone.utc)
    repo = ClusterRepository(db, service.principal)
    marker = {"by": actor, "at": now.isoformat(), "reason": reason,
              "connectionId": row["connection_id"]}
    for raw in clusters:
        old = {k: v for k, v in raw.items() if k not in {"pinned_account", "pinned_region"}}
        new = copy.deepcopy(old)
        new["workflow"] = {**new["workflow"], "ownershipStatus": "ARCHIVED", "accountOffboarding": marker}
        new.update(version=old["version"] + 1, updated_by=actor, updated_at=now)
        # Preserve physical status, Terraform backend key, outputs, node groups,
        # credentials references and history; no Terraform or Kubernetes call.
        db.execute(
            "UPDATE cluster_management.clusters SET workflow=%s::jsonb,version=%s,updated_by=%s,updated_at=%s "
            "WHERE cluster_id=%s", [json_text(new["workflow"]), new["version"], actor, now, new["cluster_id"]],
        )
        repo.record(old, new, "CloudAccountManagementRelinquished", {"reason": reason}, correlation)
        identifier = new["cluster_id"]
        db.execute(
            "UPDATE cluster_management.cluster_connectors SET status='REVOKED',revoked_by=%s,revoked_at=%s "
            "WHERE cluster_id=%s AND status<>'REVOKED'", [actor, now, identifier],
        )
        db.execute(
            "UPDATE cluster_management.cluster_tool_sessions SET status='REVOKED',closed_at=%s,close_reason='ACCOUNT_OFFBOARDED' "
            "WHERE cluster_id=%s AND status IN ('ISSUED','ACTIVE')", [now, identifier],
        )
        db.execute("UPDATE cluster_management.cluster_tool_tunnels SET status='DISCONNECTED',updated_at=%s "
                   "WHERE cluster_id=%s", [now, identifier])
    for raw in envs:
        old = {k: v for k, v in raw.items() if k != "approved_snapshot"}
        new = copy.deepcopy(old)
        new.update(status="DEACTIVATED", approved_status="DEACTIVATED" if old["approved_version"] else None,
                   pending_approved_version=None, version=old["version"] + 1, updated_by=actor, updated_at=now)
        new["workflow"]["deactivated"] = {"by": actor, "at": now.isoformat(), "reason": reason,
                                           "comments": "Cloud account management relinquished; infrastructure preserved."}
        service.repo.save(new)
        service.repo.record(old, new, "deactivate", {"reason": reason}, correlation, "EnvironmentDeactivated")


def _denied(service, row):
    # Confirm the exact Navigan discovery principal can no longer assume the
    # role. An arbitrary exception, timeout or expired caller token is not proof.
    from .cloud_connections import AWS_CONFIG
    import secrets
    external = service._external_id(row)
    sts = service.aws.client("sts", config=AWS_CONFIG)
    for args in ({"ExternalId": external}, {}, {"ExternalId": "navigan-invalid-" + secrets.token_urlsafe(32)}):
        try:
            sts.assume_role(RoleArn=row["discovery_role_arn"], RoleSessionName=f"navigan-{row['customer_id']}"[:64],
                            DurationSeconds=900, **args)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"AccessDenied", "AccessDeniedException"}:
                continue
            raise ApiError(503, "REVOCATION_UNVERIFIED", "AWS discovery revocation could not be verified.") from None
        except Exception:
            raise ApiError(503, "REVOCATION_UNVERIFIED", "AWS discovery revocation could not be verified.") from None
        raise ApiError(409, "DISCOVERY_TRUST_STILL_ACTIVE", "Customer administrator must revoke the discovery role trust.")


def offboard(service, customer, connection, body, correlation):
    action = body["action"]
    if action in {"PREVIEW", "REQUEST"}:
        service._parent(customer)
    else:
        service._parent(customer, role="PLATFORM_ARCHITECT")
    row = service._get(customer, connection)
    account_lock(service.db, row["account_id"])
    state, old = row["status"], row.get("offboarding") or {}
    now = datetime.now(timezone.utc).isoformat()
    actor = service.principal.user_id
    if action == "PREVIEW":
        if state not in {"VERIFIED", "OFFBOARD_REQUESTED"}:
            raise ApiError(409, "INVALID_OFFBOARD_STATE", "Only a verified account can be offboarded.")
        plan, _, _ = inventory(service, row)
        return {"connection": service.public(row), "plan": plan}
    if action == "REQUEST":
        if state != "VERIFIED":
            raise ApiError(409, "INVALID_OFFBOARD_STATE", "Account is not available for a new offboarding request.")
        plan, _, _ = inventory(service, row)
        if plan["blockers"] or plan["digest"] != body.get("planDigest"):
            raise ApiError(409, "OFFBOARD_PLAN_CHANGED", "Resolve the blockers and review the current offboarding plan.", {"plan": plan})
        status, data = "OFFBOARD_REQUESTED", {"plan": plan, "requestedBy": actor, "requestedAt": now,
                                              "reason": body["reason"]}
    elif action in {"APPROVE", "REJECT"}:
        if state != "OFFBOARD_REQUESTED":
            raise ApiError(409, "INVALID_OFFBOARD_STATE", "No pending offboarding request.")
        if old["requestedBy"] == actor:
            raise ApiError(403, "INDEPENDENT_REVIEW_REQUIRED", "The requester cannot decide this offboarding request.")
        if action == "REJECT":
            status, data = "VERIFIED", {**old, "rejectedBy": actor, "rejectedAt": now, "decisionReason": body["reason"]}
        else:
            plan, envs, clusters = inventory(service, row, lock=True)
            if plan["blockers"] or plan["digest"] != old["plan"]["digest"] or plan["digest"] != body.get("planDigest"):
                raise ApiError(409, "OFFBOARD_PLAN_CHANGED", "Reject the stale request and review a fresh plan.", {"plan": plan})
            _detach(service, row, envs, clusters, old["reason"], correlation)
            status, data = "OFFBOARDING", {**old, "approvedBy": actor, "approvedAt": now}
    else:
        if state != "OFFBOARDING":
            raise ApiError(409, "INVALID_OFFBOARD_STATE", "Approve and detach the account before confirming revocation.")
        if old["requestedBy"] == actor:
            raise ApiError(403, "INDEPENDENT_REVIEW_REQUIRED", "A separate Platform Architect must confirm offboarding.")
        if not body.get("revocationConfirmed"):
            raise ApiError(422, "REVOCATION_CONFIRMATION_REQUIRED", "Confirm customer-authorized access revocation and handover.")
        current, envs, clusters = inventory(service, row, lock=True)
        if envs or clusters or current["blockers"]:
            raise ApiError(409, "OFFBOARD_DEPENDENCIES_REMAIN", "Management relationships or active dependencies remain.")
        _denied(service, row)
        status, data = "OFFBOARDED", {**old, "completedBy": actor, "completedAt": now,
                                     "revocationEvidence": body["reason"], "discoveryAssumption": "DENIED"}
    updated = service.db.execute(
        "UPDATE environment_management.cloud_connections SET status=%s,offboarding=%s::jsonb "
        "WHERE connection_id=%s RETURNING *", [status, json_text(data), connection],
    ).fetchone()
    audit(service, row, action, {"state": status, **data})
    return {"connection": service.public(updated)}
