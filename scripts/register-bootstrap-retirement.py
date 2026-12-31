#!/usr/bin/env python3
"""Platform operator-only registration for independently reviewed legacy state retirement.

The verified custodian receipt stays outside source control. Preview is read-only;
registration uses the existing platform migration-owner database credential and
physical-account lock. The application role cannot insert into the registry.
This does not authorize planning or execution; an independent architect must review.
"""
import argparse
import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path


def require(condition, code):
    if not condition:
        raise ValueError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse_receipt(raw, expected):
    require(0 < len(raw) <= 8192 and sha(raw) == expected, "RETIREMENT_RECEIPT_DIGEST_MISMATCH")
    d = json.loads(raw)
    fields = {"accountId", "archivedStateSha256", "awsWrites", "custodianConfirmedNoOtherActiveStateOrAutomation",
              "legacyManagedRolesAbsent", "managedResourceCount", "operation", "originalWorkspaceAbsent",
              "recordedAt", "region", "retainedKmsAlias", "retainedKmsKeyId", "retainedKmsVerifiedEnabled",
              "reviewRequired", "schemaVersion", "stateLineage", "stateSerial", "stateSha256",
              "terraformOperations", "verifiedAwsPrincipalSha256"}
    require(isinstance(d, dict) and set(d) == fields and
            raw == (json.dumps(d, sort_keys=True, indent=2) + "\n").encode(), "INVALID_RETIREMENT_RECEIPT")
    require(type(d["schemaVersion"]) is int and d["schemaVersion"] == 1
            and d["operation"] == "LEGACY_LOCAL_WORKSPACE_ARCHIVED_FOR_REVIEW"
            and all(d[k] is True for k in ("custodianConfirmedNoOtherActiveStateOrAutomation",
                    "legacyManagedRolesAbsent", "originalWorkspaceAbsent", "retainedKmsVerifiedEnabled", "reviewRequired"))
            and all(type(d[k]) is int and d[k] == 0 for k in ("awsWrites", "terraformOperations"))
            and type(d["managedResourceCount"]) is int and d["managedResourceCount"] > 0
            and type(d["stateSerial"]) is int and d["stateSerial"] >= 0, "RETIREMENT_INCOMPLETE")
    require(all(isinstance(d[k], str) and re.fullmatch(r"[a-f0-9]{64}", d[k]) for k in
                ("stateSha256", "archivedStateSha256", "verifiedAwsPrincipalSha256"))
            and d["stateSha256"] == d["archivedStateSha256"]
            and re.fullmatch(r"[0-9a-f-]{36}", d["stateLineage"])
            and re.fullmatch(r"[0-9]{12}", d["accountId"])
            and re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]+", d["region"])
            and re.fullmatch(r"[0-9a-f-]{36}", d["retainedKmsKeyId"])
            and re.fullmatch(r"alias/[A-Za-z0-9/_-]+", d["retainedKmsAlias"]), "INVALID_RETIREMENT_SCOPE")
    recorded = datetime.fromisoformat(d["recordedAt"])
    require(recorded.tzinfo is not None and recorded <= datetime.now(timezone.utc) + timedelta(minutes=5),
            "INVALID_RETIREMENT_TIME")
    return d


def registration(query, execute, d, receipt_sha, request_id, custodian, *, commit=False):
    require(re.fullmatch(r"BRQ-[a-f0-9]{32}", request_id) and
            re.fullmatch(r"[a-f0-9-]{36}", custodian), "EXPLICIT_REQUEST_AND_CUSTODIAN_REQUIRED")
    # Existing workflow's account lock is mandatory for the write version.
    if commit:
        execute("SELECT pg_advisory_xact_lock(hashtext(:scope))::text AS locked", {"scope": "cloud-account:"+d["accountId"]})
    # Require an exact current request and previous offboarding, not customer-name inference.
    rows = query("""
        SELECT r.request_id,r.customer_id,r.account_id,r.region,r.version,c.connection_id,
               c.reconnect_after AS previous_connection_id,r.decided_by
        FROM environment_management.bootstrap_remediation_requests r
        JOIN environment_management.cloud_connections c ON c.customer_id=r.customer_id AND c.account_id=r.account_id
        JOIN environment_management.cloud_connections p ON p.connection_id=c.reconnect_after
        WHERE r.request_id=:request AND r.account_id=:account AND r.region=:region
          AND r.status='APPROVED' AND r.decided_by=:custodian
          AND c.status='VERIFIED' AND c.discovery_role_arn=r.discovery_role_arn
          AND p.account_id=c.account_id AND p.status='OFFBOARDED'
          AND p.offboarding->>'discoveryAssumption'='DENIED'
          AND coalesce(p.offboarding->>'completedAt','')<>''
          AND coalesce(p.offboarding->>'completedBy','')<>''
          AND coalesce(p.offboarding->>'revocationEvidence','')<>''
          AND NOT EXISTS(SELECT 1 FROM environment_management.cloud_connections other
                         WHERE other.account_id=c.account_id AND other.connection_id<>c.connection_id
                           AND other.status<>'OFFBOARDED')
          AND NOT EXISTS(SELECT 1 FROM environment_management.bootstrap_remediation_requests other
                         WHERE other.account_id=r.account_id AND other.request_id<>r.request_id
                           AND other.status IN ('PLAN_RUNNING','PLAN_READY','APPLY_RUNNING'))
        """, {"request": request_id, "account": d["accountId"], "region": d["region"], "custodian": custodian})
    require(len(rows) == 1, "RETIREMENT_REQUEST_CUSTODIAN_OR_CONNECTION_NOT_VERIFIED")
    row = rows[0]
    values = {"request_id": row["request_id"], "account_id": row["account_id"], "customer_id": row["customer_id"],
              "region": row["region"], "connection_id": row["connection_id"], "request_version": row["version"],
              "previous_connection_id": row["previous_connection_id"], "receipt_sha256": receipt_sha,
              "state_sha256": d["stateSha256"],
              "kms_key_arn": f"arn:aws:kms:{d['region']}:{d['accountId']}:key/{d['retainedKmsKeyId']}",
              "custodian_actor": custodian}
    if not commit:
        # Migration 046 is not required for a read-only pre-release registration preview.
        if query("SELECT to_regclass('environment_management.bootstrap_execution_lineages') IS NOT NULL AS installed", {})[0]["installed"]:
            require(not query("SELECT lineage_id FROM environment_management.bootstrap_execution_lineages WHERE account_id=:account",
                              {"account": d["accountId"]}), "EXISTING_GOVERNED_LINEAGE")
        return values
    privilege = query("""SELECT has_table_privilege(current_user,'environment_management.bootstrap_legacy_retirements','INSERT') AS owner_insert,
                         has_table_privilege('navigan_api','environment_management.bootstrap_legacy_retirements','INSERT,UPDATE,DELETE,TRUNCATE') AS api_insert,
                         has_table_privilege('navigan_api','environment_management.bootstrap_legacy_retirements','SELECT') AS api_select,
                         CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname='navigan_prod_api')
                              THEN has_table_privilege('navigan_prod_api','environment_management.bootstrap_legacy_retirements','INSERT,UPDATE,DELETE,TRUNCATE')
                              ELSE false END AS prod_write,
                         CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname='navigan_prod_api')
                              THEN has_table_privilege('navigan_prod_api','environment_management.bootstrap_legacy_retirements','SELECT')
                              ELSE true END AS prod_select""", {})[0]
    require(privilege["owner_insert"] and not privilege["api_insert"] and privilege["api_select"]
            and not privilege["prod_write"] and privilege["prod_select"], "RETIREMENT_REGISTRY_PRIVILEGES")
    require(not query("SELECT lineage_id FROM environment_management.bootstrap_execution_lineages WHERE account_id=:account",
                      {"account": d["accountId"]}), "EXISTING_GOVERNED_LINEAGE")
    columns = list(values)
    existing = query("SELECT " + ",".join(columns) + " FROM environment_management.bootstrap_legacy_retirements "
                     "WHERE account_id=:account OR receipt_sha256=:receipt",
                     {"account": d["accountId"], "receipt": receipt_sha})
    if existing:
        require(existing == [values], "RETIREMENT_REGISTRY_CONFLICT")
    else:
        execute("INSERT INTO environment_management.bootstrap_legacy_retirements (" + ",".join(columns)
                + ") VALUES (" + ",".join(":"+c for c in columns) + ")", values)
        require(query("SELECT " + ",".join(columns) + " FROM environment_management.bootstrap_legacy_retirements "
                      "WHERE account_id=:account", {"account": d["accountId"]}) == [values],
                "RETIREMENT_REGISTRY_WRITE_NOT_VERIFIED")
    return values


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("receipt", "receipt-sha", "request", "custodian", "profile", "platform-account", "platform-region",
                 "db-arn", "admin-secret-arn"):
        p.add_argument("--"+name, required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approved-scope-sha")
    a = p.parse_args()
    import boto3
    d = parse_receipt(Path(a.receipt).read_bytes(), a.receipt_sha)
    session = boto3.Session(profile_name=a.profile, region_name=a.platform_region)
    account = session.client("sts").get_caller_identity()["Account"]
    require(account == a.platform_account and account != d["accountId"], "PLATFORM_ACCOUNT_MISMATCH")
    require(a.db_arn.startswith(f"arn:aws:rds:{a.platform_region}:{account}:cluster:") and
            a.admin_secret_arn.startswith(f"arn:aws:secretsmanager:{a.platform_region}:{account}:secret:"),
            "PLATFORM_DATABASE_SCOPE_MISMATCH")
    client = session.client("rds-data")
    cfg = dict(resourceArn=a.db_arn, secretArn=a.admin_secret_arn, database="navigan")
    txn = {}
    def run(sql, params):
        return client.execute_statement(**cfg, **txn, sql=sql, parameters=[
            {"name": k, "value": {"longValue": v} if type(v) is int else {"stringValue": v}}
            for k,v in params.items()], formatRecordsAs="JSON")
    def query(sql, params):
        return json.loads(run(sql, params).get("formattedRecords", "[]"))
    values = registration(query, run, d, a.receipt_sha, a.request, a.custodian)
    scope = sha(json.dumps(values, sort_keys=True, separators=(",",":")).encode())
    if a.apply:
        require(a.approved_scope_sha == scope, "RETIREMENT_PREVIEW_SCOPE_MISMATCH")
        txn["transactionId"] = client.begin_transaction(**cfg)["transactionId"]
        try:
            registered = registration(query, run, d, a.receipt_sha, a.request, a.custodian, commit=True)
            require(registered == values, "RETIREMENT_CONTEXT_CHANGED")
            client.commit_transaction(resourceArn=a.db_arn, secretArn=a.admin_secret_arn, **txn)
        except Exception:
            client.rollback_transaction(resourceArn=a.db_arn, secretArn=a.admin_secret_arn, **txn)
            raise
    print(json.dumps(values, sort_keys=True))
    print("RETIREMENT_SCOPE_SHA256", scope)
    print("REGISTERED_REVIEW_REQUIRED" if a.apply else "RETIREMENT_REGISTRATION_PREVIEW_ONLY")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+", str(exc)) else type(exc).__name__
        raise SystemExit("STOP " + code) from None
