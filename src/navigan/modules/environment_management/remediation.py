import json
import uuid
from datetime import datetime, timezone

from navigan.shared.errors import ApiError
from navigan.modules.customer_management.repository import scope_clause
from .repository import page_result, serialize
from .cloud_offboarding import assert_account_available


class BootstrapRemediationService:
    def __init__(self, repo, correlation):
        self.repo = repo
        self.db = repo.db
        self.principal = repo.principal
        self.correlation = correlation

    def create(self, body):
        self.principal.require("CLOUD_ENGINEER")
        self.repo.validate_parent(body["customerId"], "AWS", active=True)
        assert_account_available(self.db, body["accountId"], body["customerId"])
        now = datetime.now(timezone.utc)
        dedicated = body.get("dedicatedEnvironment")
        if dedicated:
            from .bootstrap_control import GovernedBootstrap, check_dedicated_inventory
            from .bootstrap_contract import BootstrapContractError
            controller = GovernedBootstrap(None, self.principal, self.correlation)
            if not controller.release:
                raise ApiError(409, "BOOTSTRAP_EXECUTOR_UNAVAILABLE", "Dedicated planning is unavailable.")
            conn = self.db.execute(
                "SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s "
                "AND customer_id=%s AND account_id=%s AND status='VERIFIED' AND discovery_role_arn=%s",
                [body["dedicatedConnectionId"], body["customerId"], body["accountId"], body["discoveryRoleArn"]],
            ).fetchone()
            if not conn:
                raise ApiError(409, "VERIFIED_CONNECTION_REQUIRED", "Check the selected AWS connection again.")
            try:
                check_dedicated_inventory(body, controller.inventory(self.repo, conn, body))
            except BootstrapContractError as exc:
                raise ApiError(409, str(exc), "The dedicated resources changed. Check AWS again.") from None
        existing = self.db.execute(
            "SELECT request_id,requested_by,dedicated_connection_id,missing_resources "
            "FROM environment_management.bootstrap_remediation_requests "
            "WHERE customer_id=%s AND account_id=%s AND region=%s "
            "AND dedicated_environment IS NOT DISTINCT FROM %s "
            "AND status IN ('REQUESTED','APPROVED','PLAN_RUNNING','PLAN_READY','APPLY_RUNNING') "
            "FOR UPDATE",
            [body["customerId"], body["accountId"], body["region"], dedicated],
        ).fetchone()
        if (dedicated and existing and existing["requested_by"] == self.principal.user_id
                and existing["dedicated_connection_id"] == body["dedicatedConnectionId"]):
            # Only a new, explicit request after server rediscovery can supersede
            # this engineer's stale, undispatched preview. Never touch a worker
            # intent, another environment, or account-level approval.
            # An expired dedicated certificate can only be replaced by a new
            # explicit request before any apply intent. Preserve all audit rows.
            stale = self.db.execute(
                "UPDATE environment_management.bootstrap_remediation_requests r SET status='FAILED',version=r.version+1 "
                "FROM environment_management.bootstrap_execution_runs g "
                "JOIN environment_management.bootstrap_execution_certificates c USING(request_id,approval_cycle) "
                "WHERE r.request_id=%s AND r.request_id=g.request_id AND r.dedicated_apply AND r.status='APPROVED' "
                "AND g.status IN ('PLAN_READY','AWAITING_APPLY_AUTHORIZATION','READY_TO_APPLY') "
                "AND c.expires_at<=now() AND NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_attempts a "
                "WHERE a.request_id=r.request_id AND a.phase='APPLY') RETURNING r.request_id",
                [existing["request_id"]],
            ).fetchone()
            changed = set(existing["missing_resources"]) != set(body["missingResources"])
            closed = self.db.execute(
                "UPDATE environment_management.bootstrap_remediation_requests r SET status='FAILED',version=r.version+1 "
                "WHERE r.request_id=%s AND r.status IN ('REQUESTED','APPROVED') "
                "AND NOT EXISTS (SELECT 1 FROM environment_management.bootstrap_execution_attempts a "
                "WHERE a.request_id=r.request_id) AND (%s OR EXISTS ("
                "SELECT 1 FROM environment_management.bootstrap_execution_authorizations g "
                "WHERE g.request_id=r.request_id AND g.phase='PLAN' AND g.expires_at<=now())) RETURNING request_id",
                [existing["request_id"], changed],
            ).fetchone()
            if stale or closed:
                self._history((stale or closed)["request_id"], "DEDICATED_PLAN_SUPERSEDED",
                              {"reason": "CERTIFICATE_EXPIRED" if stale else "INVENTORY_CHANGED" if changed else "GRANT_EXPIRED"})
                existing = None
        if existing:
            raise ApiError(
                409,
                "REMEDIATION_ALREADY_OPEN",
                "A plan request is already open for this environment." if dedicated else
                "An unresolved bootstrap remediation request already exists for this customer account and region.",
                {"requestId": existing["request_id"]},
            )
        row = {
            "request_id": "BRQ-" + uuid.uuid4().hex,
            "customer_id": body["customerId"],
            "account_id": body["accountId"],
            "region": body["region"],
            "discovery_role_arn": body["discoveryRoleArn"],
            "missing_resources": body["missingResources"],
            "requested_actions": body["requestedActions"],
            "desired_resources": body.get("desiredResources", {}),
            **({"dedicated_environment": dedicated, "dedicated_apply": body.get("dedicatedApply", False),
                "dedicated_connection_id": body["dedicatedConnectionId"]} if dedicated else {}),
            "verification_details": {},
            "verified_by": None,
            "verified_at": None,
            "status": "REQUESTED",
            "confirmed_by": self.principal.user_id,
            "confirmed_at": now,
            "requested_by": self.principal.user_id,
            "requested_at": now,
            "decided_by": None,
            "decided_at": None,
            "decision_reason": None,
            "version": 1,
            "correlation_id": self.correlation,
        }
        columns = list(row)
        json_columns = {
            "missing_resources",
            "requested_actions",
            "desired_resources",
            "verification_details",
        }
        values = [json.dumps(value) if key in json_columns else value for key, value in row.items()]
        slots = ["%s::jsonb" if key in json_columns else "%s" for key in columns]
        self.db.execute(
            f"INSERT INTO environment_management.bootstrap_remediation_requests ({','.join(columns)}) VALUES ({','.join(slots)})",
            values,
        )
        self._history(
            row["request_id"],
            "REQUESTED",
            {
                "confirmed": True,
                "desiredResources": body.get("desiredResources", {}),
            },
        )
        return self.get(row["request_id"])

    def get(self, request_id, lock=False):
        scope, params = scope_clause(self.principal)
        row = self.db.execute(
            "SELECT r.*,c.name AS customer_name "
            "FROM environment_management.bootstrap_remediation_requests r "
            "JOIN customer_management.customers c USING(customer_id) "
            "WHERE r.request_id=%s AND "
            + scope
            + (" FOR UPDATE OF r" if lock else ""),
            [request_id, *params],
        ).fetchone()
        if not row:
            raise ApiError(404, "BOOTSTRAP_REQUEST_NOT_FOUND", "Bootstrap remediation request not found.")
        return serialize(row)

    def list(self, query):
        self.principal.require("PLATFORM_ARCHITECT")
        scope, params = scope_clause(self.principal)
        conditions = [scope]
        ledger = self.db.execute(
            "SELECT to_regclass('environment_management.bootstrap_execution_runs') AS ledger"
        ).fetchone()["ledger"]
        if query.get("status"):
            if ledger and query["status"] == "REQUESTED":
                # Both independent planning requests and certified execution
                # decisions belong in the architect's existing work queue.
                conditions.append("(r.status=%s OR (g.status='PLAN_READY' AND (r.dedicated_environment IS NULL OR r.dedicated_apply) AND r.status='APPROVED') "
                                  "OR (r.status='APPROVED' AND o.status='OWNERSHIP_REVIEW_REQUESTED') "
                                  "OR (g.status='AWAITING_APPLY_AUTHORIZATION' AND f.status='FRESH_PLAN_REQUESTED'))")
            else:
                conditions.append("r.status=%s")
            params.append(query["status"])
        if query.get("customerId"):
            conditions.append("r.customer_id=%s")
            params.append(query["customerId"])
        if query.get("search"):
            conditions.append(
                "(strpos(lower(r.request_id),lower(%s))>0 "
                "OR strpos(lower(c.name),lower(%s))>0 "
                "OR strpos(lower(r.account_id),lower(%s))>0)"
            )
            params.extend([query["search"]] * 3)
        base = (
            " FROM environment_management.bootstrap_remediation_requests r "
            "JOIN customer_management.customers c USING(customer_id) "
            + ("LEFT JOIN environment_management.bootstrap_execution_runs g ON g.request_id=r.request_id "
               "LEFT JOIN LATERAL (SELECT h.status FROM environment_management.bootstrap_remediation_history h "
               "JOIN environment_management.cloud_connections c2 ON c2.account_id=r.account_id "
               "AND c2.customer_id=r.customer_id AND c2.status='VERIFIED' "
               "WHERE h.request_id=r.request_id AND h.status IN ('OWNERSHIP_REVIEW_REQUESTED','OWNERSHIP_REVIEW_RECORDED') "
               "AND h.details->>'requestVersion'=r.version::text AND h.details->>'connectionId'=c2.connection_id "
               "ORDER BY h.history_id DESC LIMIT 1) o ON TRUE "
               "LEFT JOIN LATERAL (SELECT h.status FROM environment_management.bootstrap_remediation_history h "
               "WHERE h.request_id=r.request_id AND h.details->>'runVersion'=g.version::text "
               "AND h.status IN ('FRESH_PLAN_REQUESTED','FRESH_PLAN_DECLINED') "
               "ORDER BY h.history_id DESC LIMIT 1) f ON TRUE " if ledger else "")
            + "WHERE " + " AND ".join(conditions)
        )
        count = self.db.execute("SELECT count(*) AS n" + base, params).fetchone()["n"]
        rows = self.db.execute(
            "SELECT r.*,c.name AS customer_name"
            + (",CASE WHEN g.status='AWAITING_APPLY_AUTHORIZATION' AND f.status='FRESH_PLAN_REQUESTED' "
               "THEN f.status WHEN g.status IS NOT NULL THEN g.status WHEN o.status='OWNERSHIP_REVIEW_REQUESTED' THEN 'OWNERSHIP_REVIEW_PENDING' END AS execution_status" if ledger else "")
            + base
            + " ORDER BY r.requested_at DESC,r.request_id LIMIT %s OFFSET %s",
            [*params, query["pageSize"], query["page"] * query["pageSize"]],
        ).fetchall()
        return page_result(
            [serialize(row) for row in rows],
            count,
            query["page"],
            query["pageSize"],
        )

    def decide(self, request_id, action, body):
        self.principal.require("PLATFORM_ARCHITECT")
        row = self.get(request_id, lock=True)
        if row["version"] != body["version"]:
            raise ApiError(409, "CONCURRENT_UPDATE", "Reload the latest remediation request.")
        if row["status"] != "REQUESTED":
            raise ApiError(409, "INVALID_STATUS_TRANSITION", "This request has already been decided.")
        if row["requestedBy"] == self.principal.user_id:
            raise ApiError(403, "INDEPENDENT_REVIEW_REQUIRED", "The requester cannot approve remediation.")
        if action == "reject" and not body.get("reason"):
            raise ApiError(422, "REASON_REQUIRED", "Provide a rejection reason.")
        target = "APPROVED" if action == "approve" else "REJECTED"
        now = datetime.now(timezone.utc)
        self.db.execute(
            "UPDATE environment_management.bootstrap_remediation_requests "
            "SET status=%s,decided_by=%s,decided_at=%s,decision_reason=%s,version=version+1 "
            "WHERE request_id=%s",
            [target, self.principal.user_id, now, body.get("reason"), request_id],
        )
        self._history(request_id, target, {"reason": body.get("reason")})
        return self.get(request_id)

    def verify(self, request_id, body, discovery):
        self.principal.require("CLOUD_ENGINEER")
        row = self.get(request_id, lock=True)
        if row["version"] != body["version"]:
            raise ApiError(409, "CONCURRENT_UPDATE", "Reload the latest remediation request.")
        if row["status"] not in {"APPROVED", "PLAN_READY", "APPLY_RUNNING"}:
            raise ApiError(
                409,
                "INVALID_STATUS_TRANSITION",
                "The remediation request must be approved before verification.",
            )
        if row["requestedBy"] != self.principal.user_id and not self.principal.platform_scope:
            raise ApiError(
                403,
                "FORBIDDEN",
                "Only the requester or a platform-scoped Cloud Engineer may verify this request.",
            )

        # A governed lineage must complete its certified apply and verification
        # through the execution ledger; legacy names-only verification cannot
        # advance it. Table-existence guard preserves migration compatibility.
        from .bootstrap_control import governed_run, governed_required
        if row.get("dedicatedEnvironment") or governed_run(self.db, request_id=request_id) or governed_required(self.db, request_id=request_id):
            raise ApiError(409, "GOVERNED_BOOTSTRAP_REQUIRED",
                           "Verify this request through its governed execution workflow.")
        found, missing = self._verification_result(row, discovery)
        now = datetime.now(timezone.utc)
        details = {"found": found, "missing": missing}
        target = "COMPLETED" if not missing else "FAILED"
        self.db.execute(
            "UPDATE environment_management.bootstrap_remediation_requests "
            "SET status=%s,verification_details=%s::jsonb,verified_by=%s,verified_at=%s,"
            "decision_reason=CASE WHEN %s='FAILED' THEN %s ELSE decision_reason END,"
            "version=version+1 WHERE request_id=%s",
            [
                target,
                json.dumps(details),
                self.principal.user_id,
                now,
                target,
                "Rediscovery did not find every approved prerequisite.",
                request_id,
            ],
        )
        self._history(request_id, target, details)
        return self.get(request_id)

    @staticmethod
    def _verification_result(row, discovery):
        desired = row.get("desiredResources") or {}
        found = {}
        missing = []
        roles = {
            item.get("roleName"): item
            for item in discovery.get("iamRoles", [])
            if item.get("eligibility") == "READY"
        }
        provisioning_roles = {
            item.get("roleName"): item for item in discovery.get("provisioningRoles", [])
        }
        secrets = {
            item.get("name"): item for item in discovery.get("provisioningSecrets", [])
        }
        kms_aliases = {
            item.get("aliasName"): item
            for region in discovery.get("regions", [])
            for item in region.get("kmsKeys", [])
            if item.get("eligibility") == "READY"
        }
        inventories = {
            "EKS_CLUSTER_ROLE": {
                name: item for name, item in roles.items() if item.get("roleType") == "CLUSTER"
            },
            "EKS_NODE_ROLE": {
                name: item for name, item in roles.items() if item.get("roleType") == "NODE"
            },
            "PROVISIONING_ROLE": provisioning_roles,
            "EXTERNAL_ID_SECRET": secrets,
            "KMS_KEY": kms_aliases,
        }
        for resource, name in desired.items():
            if inventories.get(resource, {}).get(name):
                found[resource] = name
            else:
                missing.append(resource)

        default_checks = {
            "EKS_CLUSTER_ROLE": any(
                item.get("roleType") == "CLUSTER" for item in roles.values()
            ),
            "EKS_NODE_ROLE": any(
                item.get("roleType") == "NODE" for item in roles.values()
            ),
            "KMS_KEY": bool(kms_aliases),
            "PROVISIONING_ROLE": bool(provisioning_roles),
            "EXTERNAL_ID_SECRET": bool(secrets),
            "KUBERNETES_VERSIONS": any(
                region.get("kubernetesVersions") for region in discovery.get("regions", [])
            ),
        }
        for resource in row.get("missingResources") or []:
            if resource in desired:
                continue
            if default_checks.get(resource):
                found[resource] = "discovered"
            elif resource not in missing:
                missing.append(resource)
        return found, sorted(missing)

    def _history(self, request_id, status, details):
        self.db.execute(
            "INSERT INTO environment_management.bootstrap_remediation_history "
            "(request_id,status,performed_by,details,correlation_id) VALUES (%s,%s,%s,%s::jsonb,%s)",
            [request_id, status, self.principal.user_id, json.dumps(details), self.correlation],
        )
