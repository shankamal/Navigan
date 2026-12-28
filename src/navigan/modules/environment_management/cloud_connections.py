"""Customer-scoped discovery registrations; no customer infrastructure writes."""
import os
import re
import secrets
import uuid

from botocore.config import Config
from botocore.exceptions import ClientError
from navigan.shared.errors import ApiError
from .onboarding_readiness import verify_discovery_identity
from .cloud_offboarding import account_lock, assert_account_available, audit, offboard

AWS_CONFIG = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})


def public(row):
    return {
        "connectionId": row["connection_id"],
        "customerId": row["customer_id"],
        "cloudProvider": "AWS",
        "accountId": row["account_id"],
        "roleArn": row["discovery_role_arn"],
        "defaultRegion": row["default_region"],
        "status": row["status"],
        "verifiedAt": row["verified_at"],
        **({"offboarding": row["offboarding"]} if row.get("offboarding") else {}),
    }


class CloudConnections:
    def __init__(self, repo, *, aws=None):
        self.repo = repo
        self.db = repo.db
        self.principal = repo.principal
        if aws is None:
            import boto3 as aws
        self.aws = aws

    public = staticmethod(public)

    def _parent(self, customer, role="CLOUD_ENGINEER"):
        self.principal.require(role)
        self.repo.validate_parent(customer, "AWS", active=True)

    def _get(self, customer, connection):
        row = self.db.execute(
            "SELECT * FROM environment_management.cloud_connections "
            "WHERE customer_id=%s AND connection_id=%s FOR UPDATE",
            [customer, connection],
        ).fetchone()
        if not row:
            raise ApiError(404, "CLOUD_CONNECTION_NOT_FOUND", "Cloud account connection not found.")
        return row

    def _external_id(self, row):
        try:
            arn = row["external_id_secret_arn"]
            expected = re.escape(f"navigan/discovery/{row['customer_id']}/{row['connection_id']}")
            # A pending adoption may bind a new immutable secret in the same
            # exact tenant/connection lineage. The original name remains valid.
            if not re.fullmatch(r"arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:" + expected
                                + r"(?:/adoption-[a-f0-9]{32})?-[A-Za-z0-9]{6}", arn):
                raise ValueError("Secret binding mismatch.")
            value = self.aws.client("secretsmanager", config=AWS_CONFIG).get_secret_value(
                SecretId=arn
            )["SecretString"]
            if not isinstance(value, str) or not value:
                raise ValueError("Invalid secret.")
            return value
        except Exception:
            raise ApiError(409, "CLOUD_CONNECTION_SECRET_UNAVAILABLE", "Ask the administrator to review this connection.") from None

    def _verify(self, body):
        session_name = f"navigan-{body['customerId']}"[:64]
        try:
            sts = self.aws.client("sts", config=AWS_CONFIG)
            request = {"RoleArn": body["roleArn"], "RoleSessionName": session_name, "DurationSeconds": 900}
            assumed = sts.assume_role(**request, ExternalId=body["externalId"])["Credentials"]
            session = self.aws.Session(
                aws_access_key_id=assumed["AccessKeyId"],
                aws_secret_access_key=assumed["SecretAccessKey"],
                aws_session_token=assumed["SessionToken"],
            )
            verify_discovery_identity(body, session.client("sts", config=AWS_CONFIG).get_caller_identity(), session_name)
            # A successful assumption alone does not demonstrate that the
            # External ID is required. Test the same caller without it and
            # with a distinct random value. Never use any returned credentials.
            for invalid in ({}, {"ExternalId": "navigan-invalid-" + secrets.token_urlsafe(32)}):
                try:
                    sts.assume_role(**request, **invalid)
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") in {"AccessDenied", "AccessDeniedException"}:
                        continue
                    raise
                raise ApiError(422, "CLOUD_CONNECTION_EXTERNAL_ID_NOT_ENFORCED",
                               "The discovery role permits access without the authorized External ID. Ask the customer administrator to correct the trust.")
        except ApiError:
            raise
        except Exception:
            raise ApiError(422, "CLOUD_CONNECTION_NOT_AUTHORIZED",
                           "AWS did not authorize the discovery role. Ask the customer administrator to review trust and External ID.") from None

    def _reserve_verified_account(self, customer, account):
        # Serialize only verified account claims. Pending registrations cannot
        # block another customer's authorized setup.
        account_lock(self.db, account)
        conflict = self.db.execute(
            "SELECT 1 FROM environment_management.cloud_connections "
            "WHERE account_id=%s AND customer_id<>%s AND status<>'PENDING' "
            "UNION ALL SELECT 1 FROM environment_management.environments e "
            "JOIN environment_management.environment_versions v "
            "ON v.environment_id=e.environment_id AND v.version=e.approved_version "
            "WHERE e.customer_id<>%s AND e.provider_code='AWS' "
            "AND e.approved_status IN ('ACTIVE','SUSPENDED') "
            "AND v.snapshot#>>'{configuration,account,accountId}'=%s LIMIT 1",
            [account, customer, customer, account],
        ).fetchone()
        if conflict:
            raise ApiError(409, "CLOUD_CONNECTION_CONFLICT", "This account cannot be registered. Contact the platform administrator.")

    def list(self, customer):
        role = "PLATFORM_ARCHITECT" if "PLATFORM_ARCHITECT" in self.principal.roles else "CLOUD_ENGINEER"
        self._parent(customer, role=role)
        items = [public(row) for row in self.db.execute(
            "SELECT * FROM environment_management.cloud_connections WHERE customer_id=%s ORDER BY account_id",
            [customer],
        ).fetchall()]
        # Approved immutable environment snapshots are evidence that an account
        # existed, not evidence that discovery authorization is still valid.
        # Do not read or substitute provisioning External IDs, create secrets,
        # modify customer AWS resources, or mark inferred connections verified.
        known = {item["accountId"] for item in items}
        candidates = {}
        for row in self.db.execute(
            "SELECT v.snapshot#>>'{configuration,account,accountId}' AS account_id, "
            "v.snapshot#>>'{configuration,location,region}' AS region, e.environment_id "
            "FROM environment_management.environments e "
            "JOIN environment_management.environment_versions v "
            "ON v.environment_id=e.environment_id AND v.version=e.approved_version "
            "WHERE e.customer_id=%s AND e.provider_code='AWS' "
            "AND e.approved_status IN ('ACTIVE','SUSPENDED') "
            "ORDER BY account_id,region,e.environment_id",
            [customer],
        ).fetchall():
            account, region = row["account_id"], row["region"]
            if (account in known or not re.fullmatch(r"[0-9]{12}", account or "")
                    or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", region or "")):
                continue
            candidate = candidates.setdefault(account, {
                "customerId": customer, "accountId": account,
                "cloudProvider": "AWS", "defaultRegion": region,
                "regions": [], "environmentCount": 0,
            })
            if region not in candidate["regions"]:
                candidate["regions"].append(region)
            candidate["environmentCount"] += 1
        return {"items": items, "legacyCandidates": list(candidates.values())}

    def _setup(self, row, external_id):
        principal = os.environ.get("NAVIGAN_DISCOVERY_PRINCIPAL_ARN")
        if not principal:
            raise ApiError(503, "DISCOVERY_PRINCIPAL_UNAVAILABLE", "Discovery setup is not configured.")
        return {
            **public(row),
            "setup": {
                "discoveryExternalId": external_id,
                "naviganDiscoveryPrincipalArn": principal,
            },
        }

    def _adopt_pending(self, row, body):
        # The caller holds the customer/account and row locks. Do not overwrite
        # a secret, replace the connection ID or touch an existing AWS role.
        customer, account, connection = row["customer_id"], row["account_id"], row["connection_id"]
        external = body.get("externalId")
        if not isinstance(external, str) or not external:
            raise ApiError(422, "CLOUD_CONNECTION_NOT_AUTHORIZED", "Provide the original authorized discovery External ID.")
        assert_account_available(self.db, account)
        self._verify({"customerId": customer, "accountId": account,
                      "roleArn": row["discovery_role_arn"], "externalId": external})
        self._reserve_verified_account(customer, account)

        # A unique immutable name uses the existing discovery-only CreateSecret
        # grant. Only publish its reference after successful AWS verification.
        # If the database transaction fails, the new secret is unreferenced;
        # the pending row and its original secret remain intact.
        name = f"navigan/discovery/{customer}/{connection}/adoption-{uuid.uuid4().hex}"
        try:
            arn = self.aws.client("secretsmanager", config=AWS_CONFIG).create_secret(
                Name=name, SecretString=external,
                Tags=[{"Key": "CustomerId", "Value": customer}, {"Key": "ConnectionId", "Value": connection}],
            )["ARN"]
            if not re.fullmatch(r"arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:"
                                + re.escape(name) + r"-[A-Za-z0-9]{6}", arn):
                raise ValueError("Secret binding mismatch.")
        except Exception:
            raise ApiError(503, "CLOUD_CONNECTION_STORAGE_UNAVAILABLE", "Connection could not be registered securely. Contact the administrator.") from None

        updated = self.db.execute(
            "UPDATE environment_management.cloud_connections SET external_id_secret_arn=%s, "
            "status='VERIFIED', verified_at=now() WHERE customer_id=%s AND connection_id=%s "
            "AND status='PENDING' AND external_id_secret_arn=%s RETURNING *",
            [arn, customer, connection, row["external_id_secret_arn"]],
        ).fetchone()
        if not updated:
            raise ApiError(409, "CONCURRENT_UPDATE", "Concurrent update; reload and retry.")
        audit(self, updated, "ADOPT_PENDING", {"status": "VERIFIED", "previousStatus": "PENDING"})
        return public(updated)

    def create(self, body):
        customer, account = body["customerId"], body["accountId"]
        self._parent(customer)
        account_lock(self.db, account)
        row = self.db.execute(
            "SELECT * FROM environment_management.cloud_connections WHERE customer_id=%s AND account_id=%s FOR UPDATE",
            [customer, account],
        ).fetchone()
        if row:
            if row["status"] == "PENDING" and body["mode"] == "GUIDED":
                assert_account_available(self.db, account)
                return self._setup(row, self._external_id(row))
            if row["status"] == "PENDING" and body["mode"] == "ADOPT":
                return self._adopt_pending(row, body)
            if row["status"] == "VERIFIED":
                return public(row)
            if row["status"] != "PENDING":
                raise ApiError(409, "CLOUD_ACCOUNT_OFFBOARDING", "Offboarding or offboarded accounts cannot be reconnected automatically.")
            raise ApiError(409, "CLOUD_CONNECTION_PENDING", "Complete the existing registration or adopt the authorized discovery role.")
        assert_account_available(self.db, account)
        if body["mode"] == "GUIDED" and not os.environ.get("NAVIGAN_DISCOVERY_PRINCIPAL_ARN"):
            raise ApiError(503, "DISCOVERY_PRINCIPAL_UNAVAILABLE", "Discovery setup is not configured.")
        role = f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"
        external = body.get("externalId") or secrets.token_urlsafe(48)
        verified = body["mode"] == "ADOPT"
        if verified:
            self._verify({"customerId": customer, "accountId": account, "roleArn": role, "externalId": external})
            self._reserve_verified_account(customer, account)
        connection = "CAC-" + uuid.uuid4().hex
        # The name is tenant/connection specific. Never overwrite a secret.
        # A database failure can leave an unreferenced secret; it cannot grant access.
        try:
            arn = self.aws.client("secretsmanager", config=AWS_CONFIG).create_secret(
                Name=f"navigan/discovery/{customer}/{connection}",
                SecretString=external,
                Tags=[{"Key": "CustomerId", "Value": customer}, {"Key": "ConnectionId", "Value": connection}],
            )["ARN"]
        except Exception:
            raise ApiError(503, "CLOUD_CONNECTION_STORAGE_UNAVAILABLE", "Connection could not be registered securely. Contact the administrator.") from None
        row = self.db.execute(
            "INSERT INTO environment_management.cloud_connections "
            "(connection_id,customer_id,account_id,discovery_role_arn,external_id_secret_arn,default_region,status,created_by,verified_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() ELSE NULL END) RETURNING *",
            [connection, customer, account, role, arn, body["region"], "VERIFIED" if verified else "PENDING", self.principal.user_id, verified],
        ).fetchone()
        audit(self, row, "REGISTER", {"status": row["status"]})
        return public(row) if verified else self._setup(row, external)

    def verify(self, customer, connection):
        self._parent(customer)
        row = self._get(customer, connection)
        if row["status"] not in {"PENDING", "VERIFIED"}:
            raise ApiError(409, "CLOUD_ACCOUNT_OFFBOARDING", "Offboarding or offboarded accounts cannot be verified.")
        assert_account_available(self.db, row["account_id"])
        external = self._external_id(row)
        self._verify({"customerId": customer, "accountId": row["account_id"], "roleArn": row["discovery_role_arn"], "externalId": external})
        self._reserve_verified_account(customer, row["account_id"])
        row = self.db.execute(
            "UPDATE environment_management.cloud_connections SET status='VERIFIED', verified_at=now() "
            "WHERE customer_id=%s AND connection_id=%s RETURNING *",
            [customer, connection],
        ).fetchone()
        audit(self, row, "VERIFY", {"status": row["status"]})
        return public(row)

    def offboard(self, customer, connection, body, correlation):
        return offboard(self, customer, connection, body, correlation)

    def discovery_input(self, body):
        self._parent(body["customerId"])
        row = self._get(body["customerId"], body["connectionId"])
        if row["status"] != "VERIFIED":
            raise ApiError(409, "CLOUD_CONNECTION_NOT_VERIFIED", "Verify the AWS account in the customer profile first.")
        return {
            "customerId": body["customerId"], "accountId": row["account_id"],
            "roleArn": row["discovery_role_arn"], "externalId": self._external_id(row), "regions": body["regions"],
        }
