"""Customer-scoped discovery registrations; no customer infrastructure writes."""
import os
import re
import secrets
import uuid

from botocore.config import Config
from botocore.exceptions import ClientError
from navigan.shared.errors import ApiError
from .onboarding_readiness import verify_discovery_identity
from .discovery_authorization import authorization
from navigan.shared.aws_account_plan import read_account_plan, eligibility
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
        **({"accountPlan": row["account_plan"]} if row.get("account_plan") else {}),
        **({"offboarding": row["offboarding"]} if row.get("offboarding") else {}),
        **({"reonboarding": True} if row.get("reconnect_after") else {}),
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
            "SELECT c.*, (SELECT h.evidence->'accountPlan' FROM environment_management.cloud_connection_history h "
            "WHERE h.connection_id=c.connection_id AND h.evidence ? 'accountPlan' "
            "ORDER BY h.occurred_at DESC,h.event_id DESC LIMIT 1) AS account_plan "
            "FROM environment_management.cloud_connections c "
            "WHERE customer_id=%s AND connection_id=%s FOR UPDATE OF c",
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

    def _approved_plan_session(self, customer, account, configuration):
        """Reuse only an explicitly approved customer-scoped provisioning binding.
        No discovery credential is exchanged or substituted.
        """
        if not isinstance(configuration, dict):
            return None
        extensions = configuration.get("extensions") or {}
        contract = extensions.get("provisioningContract", {}) if isinstance(extensions, dict) else {}
        if not isinstance(contract, dict):
            return None
        role = f"arn:aws:iam::{account}:role/NaviganProvisioningRole"
        name = f"navigan/provisioning/{customer}/{account}/external-id"
        legacy = "provisioningSecrets" not in contract
        if legacy:
            blueprints = [item for item in configuration.get("clusters", []) if isinstance(item, dict)]
            defaults = [item for item in blueprints if item.get("isDefault") is True
                        or str(item.get("name", "")).lower() == "default"]
            chosen = defaults[0] if len(defaults) == 1 else (
                blueprints[0] if not defaults and len(blueprints) == 1 else None
            )
            pinned = (chosen or {}).get("provisioning") or {}
            if not isinstance(pinned, dict):
                return None
            role, arn = pinned.get("roleArn"), pinned.get("externalIdSecretArn")
        else:
            if role not in {r.get("roleArn") for r in contract.get("provisioningRoles", []) if isinstance(r, dict)}:
                return None
            references = {r.get("arn") for r in contract.get("provisioningSecrets", [])
                          if isinstance(r, dict) and r.get("name") == name}
            if len(references) != 1:
                return None
            arn = next(iter(references))
        if not isinstance(role, str) or not re.fullmatch(
            rf"arn:aws:iam::{account}:role/(?:[A-Za-z0-9_+=,.@/-]+)", role
        ):
            return None
        if not isinstance(arn, str):
            return None
        try:
            sts = self.aws.client("sts", config=AWS_CONFIG)
            platform = sts.get_caller_identity()["Account"]
            prefix = f"arn:aws:secretsmanager:{os.environ.get('AWS_REGION', '')}:{platform}:secret:navigan/provisioning/"
            if not arn.startswith(prefix):
                return None
            path = arn.removeprefix(prefix)
            scoped = re.fullmatch(re.escape(f"{customer}/{account}/external-id") + r"-[A-Za-z0-9]{6}", path)
            same_account_legacy = legacy and platform == account and re.fullmatch(r"[A-Za-z0-9_+=.@-]+", path)
            if not (scoped or same_account_legacy):
                return None
            external = self.aws.client("secretsmanager", config=AWS_CONFIG).get_secret_value(SecretId=arn)["SecretString"]
            session_name = f"NaviganAccountPlan-{customer}"[:64]
            creds = sts.assume_role(RoleArn=role, RoleSessionName=session_name,
                                   ExternalId=external, DurationSeconds=900)["Credentials"]
            session = self.aws.Session(aws_access_key_id=creds["AccessKeyId"],
                                       aws_secret_access_key=creds["SecretAccessKey"],
                                       aws_session_token=creds["SessionToken"])
            identity = session.client("sts", config=AWS_CONFIG).get_caller_identity()
            if identity.get("Account") == account and identity.get("Arn") == (
                f"arn:aws:sts::{account}:assumed-role/{role.rsplit('/', 1)[-1]}/{session_name}"
            ):
                return session
        except Exception:
            pass
        return None

    def _effective_plan(self, session, customer, account, configuration=None):
        plan = read_account_plan(session, account)
        if plan["type"] != "UNVERIFIED":
            return plan
        if configuration is None:
            # Existing previously approved account only. Do not trust a draft or
            # retrieve a secret on a different customer's behalf.
            record = self.db.execute(
                "SELECT v.snapshot->'configuration' AS configuration "
                "FROM environment_management.environments e "
                "JOIN environment_management.environment_versions v "
                "ON v.environment_id=e.environment_id AND v.version=e.approved_version "
                "WHERE e.customer_id=%s AND e.provider_code='AWS' AND e.approved_status='ACTIVE' "
                "AND v.snapshot#>>'{configuration,account,accountId}'=%s "
                "ORDER BY e.environment_id LIMIT 1", [customer, account],
            ).fetchone()
            configuration = (record or {}).get("configuration")
        if configuration:
            approved = self._approved_plan_session(customer, account, configuration)
            if approved:
                plan = read_account_plan(approved, account)
        return plan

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
            return self._effective_plan(session, body["customerId"], body["accountId"])
        except ApiError:
            raise
        except Exception:
            raise ApiError(422, "CLOUD_CONNECTION_NOT_AUTHORIZED",
                           "AWS did not authorize the discovery role. Ask the customer administrator to review trust and External ID.") from None

    @staticmethod
    def _consent(plan, acknowledged, previous=None):
        plan = plan if isinstance(plan, dict) else {"type": "UNVERIFIED", "status": "UNVERIFIED"}
        previous = previous or {}
        if plan.get("type") == "FREE":
            if not acknowledged and not (previous.get("type") == "FREE" and previous.get("acknowledgedBy")):
                raise ApiError(409, "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED",
                               "This AWS Free Plan has restricted resource eligibility. Confirm to continue.",
                               {"accountPlan": plan})
            if not acknowledged:
                plan = {**plan, "acknowledgedBy": previous["acknowledgedBy"],
                        "acknowledgedAt": previous.get("acknowledgedAt")}
        return plan

    def _plan_evidence(self, plan, acknowledged, previous=None):
        plan = self._consent(plan, acknowledged, previous)
        if acknowledged and plan.get("type") == "FREE":
            from datetime import datetime, timezone
            plan = {**plan, "acknowledgedBy": self.principal.user_id,
                    "acknowledgedAt": datetime.now(timezone.utc).isoformat()}
        return plan

    def _reserve_verified_account(self, customer, account):
        # Serialize only verified account claims. Pending registrations cannot
        # block another customer's authorized setup.
        account_lock(self.db, account)
        conflict = self.db.execute(
            "SELECT 1 FROM environment_management.cloud_connections "
            "WHERE account_id=%s AND customer_id<>%s AND status NOT IN ('PENDING','OFFBOARDED') "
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
            "SELECT c.*, (SELECT h.evidence->'accountPlan' FROM environment_management.cloud_connection_history h "
            "WHERE h.connection_id=c.connection_id AND h.evidence ? 'accountPlan' "
            "ORDER BY h.occurred_at DESC,h.event_id DESC LIMIT 1) AS account_plan "
            "FROM environment_management.cloud_connections c WHERE customer_id=%s ORDER BY account_id,(status='OFFBOARDED'),created_at DESC,connection_id",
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
        guided = authorization(self.aws, row, principal, external_id)
        return {
            **public(row),
            "setup": {
                "discoveryExternalId": external_id,
                "naviganDiscoveryPrincipalArn": principal,
                **({"authorization": guided} if guided else {}),
            },
        }

    def _adopt_pending(self, row, body, *, availability_checked=False):
        # The caller holds the customer/account and row locks. Do not overwrite
        # a secret, replace the connection ID or touch an existing AWS role.
        customer, account, connection = row["customer_id"], row["account_id"], row["connection_id"]
        external = body.get("externalId")
        if not isinstance(external, str) or not external:
            raise ApiError(422, "CLOUD_CONNECTION_NOT_AUTHORIZED", "Provide the original authorized discovery External ID.")
        if not availability_checked:
            assert_account_available(self.db, account)
        plan = self._plan_evidence(self._verify({"customerId": customer, "accountId": account,
                      "roleArn": row["discovery_role_arn"], "externalId": external}), body.get("acknowledgeFreePlan", False))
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
        audit(self, updated, "ADOPT_PENDING", {"status": "VERIFIED", "previousStatus": "PENDING", "accountPlan": plan})
        return public({**updated, "account_plan": plan})

    def _offboarded_history(self, account):
        rows = list(self.db.execute(
            "SELECT * FROM environment_management.cloud_connections WHERE account_id=%s "
            "AND status='OFFBOARDED' ORDER BY offboarding->>'completedAt' DESC,connection_id DESC",
            [account],
        ).fetchall())
        for old in rows:
            evidence = old.get("offboarding") or {}
            if not (evidence.get("completedAt") and evidence.get("completedBy")
                    and evidence.get("revocationEvidence") and evidence.get("discoveryAssumption") == "DENIED"):
                raise ApiError(409, "REONBOARDING_HANDOVER_UNVERIFIED",
                               "Complete and verify the previous account handover before reconnecting.")
        return rows

    def _deny_previous_discovery(self, history):
        # Verify that a new grant has not revived any completed grants. The old
        # External IDs remain private and are never returned to the new tenant.
        if not history:
            return
        sts = self.aws.client("sts", config=AWS_CONFIG)
        for old in history:
            external = self._external_id(old)
            try:
                sts.assume_role(RoleArn=old["discovery_role_arn"],
                                RoleSessionName=f"navigan-{old['customer_id']}"[:64],
                                DurationSeconds=900, ExternalId=external)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") in {"AccessDenied", "AccessDeniedException"}:
                    continue
                raise ApiError(503, "REONBOARDING_REVOCATION_UNVERIFIED",
                               "AWS could not verify that previous discovery access remains revoked.") from None
            except Exception:
                raise ApiError(503, "REONBOARDING_REVOCATION_UNVERIFIED",
                               "AWS could not verify that previous discovery access remains revoked.") from None
            raise ApiError(409, "REONBOARDING_PREVIOUS_ACCESS_ACTIVE",
                           "The customer administrator must remove previous discovery authorization before verifying the new connection.")

    def create(self, body):
        customer, account = body["customerId"], body["accountId"]
        self._parent(customer)
        account_lock(self.db, account)
        row = self.db.execute(
            "SELECT c.*, (SELECT h.evidence->'accountPlan' FROM environment_management.cloud_connection_history h "
            "WHERE h.connection_id=c.connection_id AND h.evidence ? 'accountPlan' "
            "ORDER BY h.occurred_at DESC,h.event_id DESC LIMIT 1) AS account_plan "
            "FROM environment_management.cloud_connections c WHERE customer_id=%s AND account_id=%s "
            "AND status<>'OFFBOARDED' FOR UPDATE OF c",
            [customer, account],
        ).fetchone()
        # A verified current connection retains its original idempotent behavior.
        if row and row["status"] == "VERIFIED":
            return public(row)
        if row and row["status"] != "PENDING":
            raise ApiError(409, "CLOUD_ACCOUNT_OFFBOARDING", "Complete the current account offboarding before reconnecting.")
        assert_account_available(self.db, account, registration=True)
        history = self._offboarded_history(account)
        previous = history[0]["connection_id"] if history else None
        if previous:
            if body["mode"] != "GUIDED":
                raise ApiError(409, "REONBOARDING_GUIDED_REQUIRED",
                               "Use guided setup to reconnect with fresh customer-authorized discovery access.")
            # Block conflicting verified ownership before generating new inputs.
            self._reserve_verified_account(customer, account)
        if row and row["status"] == "PENDING":
            if body["mode"] == "GUIDED" and row.get("reconnect_after") == previous:
                return self._setup(row, self._external_id(row))
            if body["mode"] == "ADOPT":
                return self._adopt_pending(row, body, availability_checked=True)
            # A pending registration predating the most recent offboarding is
            # not authorization to reconnect. Refresh only this pending row's
            # private grant; never mutate a completed connection.
        if body["mode"] == "GUIDED" and not os.environ.get("NAVIGAN_DISCOVERY_PRINCIPAL_ARN"):
            raise ApiError(503, "DISCOVERY_PRINCIPAL_UNAVAILABLE", "Discovery setup is not configured.")
        role = f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"
        external = body.get("externalId") or secrets.token_urlsafe(48)
        verified = body["mode"] == "ADOPT"
        plan = None
        if verified:
            plan = self._plan_evidence(self._verify({"customerId": customer, "accountId": account, "roleArn": role, "externalId": external}), body.get("acknowledgeFreePlan", False))
            self._reserve_verified_account(customer, account)
        connection = row["connection_id"] if row else "CAC-" + uuid.uuid4().hex
        # Use the existing immutable secret naming and permissions when
        # refreshing an old pending grant. Never replace the old secret.
        name = f"navigan/discovery/{customer}/{connection}"
        if row:
            name += f"/adoption-{uuid.uuid4().hex}"
        try:
            arn = self.aws.client("secretsmanager", config=AWS_CONFIG).create_secret(
                Name=name, SecretString=external,
                Tags=[{"Key": "CustomerId", "Value": customer}, {"Key": "ConnectionId", "Value": connection}],
            )["ARN"]
            if previous and not re.fullmatch(
                r"arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:" + re.escape(name) + r"-[A-Za-z0-9]{6}", arn
            ):
                raise ValueError("Secret binding mismatch.")
        except Exception:
            raise ApiError(503, "CLOUD_CONNECTION_STORAGE_UNAVAILABLE", "Connection could not be registered securely. Contact the administrator.") from None
        if row:
            row = self.db.execute(
                "UPDATE environment_management.cloud_connections SET external_id_secret_arn=%s,"
                "default_region=%s,reconnect_after=%s WHERE connection_id=%s AND status='PENDING' RETURNING *",
                [arn, body["region"], previous, connection],
            ).fetchone()
            if not row:
                raise ApiError(409, "CONCURRENT_UPDATE", "Concurrent update; reload and retry.")
        else:
            row = self.db.execute(
                "INSERT INTO environment_management.cloud_connections "
                "(connection_id,customer_id,account_id,discovery_role_arn,external_id_secret_arn,default_region,status,created_by,verified_at,reconnect_after) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() ELSE NULL END,%s) RETURNING *",
                [connection, customer, account, role, arn, body["region"], "VERIFIED" if verified else "PENDING", self.principal.user_id, verified, previous],
            ).fetchone()
        audit(self, row, "REONBOARD_REGISTER" if previous else "REGISTER",
              {"status": row["status"], **({"accountPlan": plan} if plan else {})})
        return public({**row, "account_plan": plan}) if verified else self._setup(row, external)

    def verify(self, customer, connection, acknowledge_free_plan=False):
        self._parent(customer)
        row = self._get(customer, connection)
        if row["status"] not in {"PENDING", "VERIFIED"}:
            raise ApiError(409, "CLOUD_ACCOUNT_OFFBOARDING", "Offboarding or offboarded accounts cannot be verified.")
        assert_account_available(self.db, row["account_id"], registration=True)
        history = self._offboarded_history(row["account_id"])
        if history and row.get("reconnect_after") != history[0]["connection_id"]:
            raise ApiError(409, "REONBOARDING_GUIDED_REQUIRED",
                           "Resume guided setup to obtain fresh discovery authorization before verifying.")
        external = self._external_id(row)
        plan = self._plan_evidence(self._verify({"customerId": customer, "accountId": row["account_id"], "roleArn": row["discovery_role_arn"], "externalId": external}),
                                   acknowledge_free_plan, row.get("account_plan"))
        self._deny_previous_discovery(history)
        self._reserve_verified_account(customer, row["account_id"])
        row = self.db.execute(
            "UPDATE environment_management.cloud_connections SET status='VERIFIED', verified_at=now() "
            "WHERE customer_id=%s AND connection_id=%s RETURNING *",
            [customer, connection],
        ).fetchone()
        audit(self, row, "VERIFY", {"status": row["status"], "accountPlan": plan})
        return public({**row, "account_plan": plan})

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

    def capacity_options(self, customer, configuration):
        account = configuration.get("account", {}).get("accountId")
        row = self.db.execute(
            "SELECT * FROM environment_management.cloud_connections WHERE customer_id=%s AND account_id=%s AND status='VERIFIED'",
            [customer, account],
        ).fetchone()
        if not row:
            session = self._approved_plan_session(customer, account, configuration)
            if session:
                try:
                    return eligibility(session, configuration, read_account_plan(session, account))
                except ApiError:
                    pass
            return {"status": "UNVERIFIED", "eligibleInstanceTypes": [],
                    "accountPlan": {"type": "UNVERIFIED", "status": "UNVERIFIED"}}
        try:
            name = f"navigan-{customer}"[:64]
            external = self._external_id(row)
            credentials = self.aws.client("sts", config=AWS_CONFIG).assume_role(
                RoleArn=row["discovery_role_arn"], RoleSessionName=name,
                ExternalId=external, DurationSeconds=900)["Credentials"]
            session = self.aws.Session(aws_access_key_id=credentials["AccessKeyId"],
                                       aws_secret_access_key=credentials["SecretAccessKey"],
                                       aws_session_token=credentials["SessionToken"])
            verify_discovery_identity({"accountId": account, "roleArn": row["discovery_role_arn"]},
                                      session.client("sts", config=AWS_CONFIG).get_caller_identity(), name)
            plan = self._effective_plan(session, customer, account, configuration)
            return eligibility(session, configuration, plan)
        except Exception:
            return {"status": "UNVERIFIED", "eligibleInstanceTypes": [],
                    "accountPlan": {"type": "UNVERIFIED", "status": "UNVERIFIED"}}
