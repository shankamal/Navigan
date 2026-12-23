"""Exercise the real authorization SQL under the restricted API role in disposable PostgreSQL."""
import os
from pathlib import Path
from unittest.mock import MagicMock

import psycopg
from psycopg.rows import dict_row
import pytest

from navigan.modules.cluster_management.repository import Repository
from navigan.modules.cluster_management.service import Service
from navigan.shared.auth import Principal
from navigan.shared.errors import ApiError
from test_cluster import row
from test_cluster_github import configure_owner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL"),
]


def test_retries_expiry_replay_and_private_repository_binding(monkeypatch):
    principal = Principal("reviewer", frozenset({"PLATFORM_ARCHITECT"}), frozenset({"CUS-test"}), False)
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db, db.transaction(force_rollback=True):
        db.execute(Path("database/bootstrap/roles.sql").read_text())
        db.execute("""
            INSERT INTO customer_management.customers
              (customer_id,onboarding_request_id,name,status,created_by)
              VALUES ('CUS-test','req-gh','GitHub fixture','ACTIVE','engineer');
            INSERT INTO customer_management.customer_cloud_providers(customer_id,provider_code,created_by)
              VALUES ('CUS-test','AWS','engineer');
            INSERT INTO environment_management.environments
              (environment_id,customer_id,provider_code,kubernetes_distribution,environment_name,
               environment_type,status,configuration_schema_version,approved_version,created_by)
              VALUES ('ENV-test','CUS-test','AWS','EKS','Demo','DEV','ACTIVE','1',7,'engineer');
            INSERT INTO environment_management.environment_versions(environment_id,version,snapshot,created_by)
              VALUES ('ENV-test',7,'{}','engineer');
            SET LOCAL ROLE navigan_api;
        """)
        assert not db.execute(
            "SELECT has_table_privilege('cluster_management.github_app_authorization_states','DELETE') AS allowed"
        ).fetchone()["allowed"]
        repo = Repository(db, principal)
        service = Service(repo, "local", MagicMock())
        app = MagicMock()
        configure_owner(monkeypatch, app, "example-org")
        app.ensure_private_repository.return_value = {
            "id": 31, "html_url": "https://github.com/example-org/demo-system",
        }
        cluster = row("UNDER_REVIEW")
        cluster["configuration"]["platformBaseline"] = {
            "repository": {"organization": "example-org", "name": "demo-system"}
        }
        repo.save(cluster, create=True)
        repo.create_system_repository("CLU-test", "CUS-test", "example-org", "demo-system")

        def begin():
            flow = service.begin_github_authorization("CLU-test", {"version": 1}, app)
            return {"version": 1, "state": flow["ownerState"], "installationId": 12, "code": "test-code"}

        discarded, expired = begin(), begin()
        with pytest.raises(ApiError, match="expired"):
            service.complete_github_authorization("CLU-test", discarded, app)
        db.execute("UPDATE cluster_management.github_app_authorization_states "
                   "SET expires_at=now() WHERE requested_by='reviewer' AND consumed_at IS NULL")
        with pytest.raises(ApiError, match="expired"):
            service.complete_github_authorization("CLU-test", expired, app)
        request = begin()
        settings = cluster["configuration"]["platformBaseline"]["repository"]
        digest = service._github_state(cluster, settings, request["state"])
        for other in [
            {**cluster, "customer_id": "other"},
            {**cluster, "cluster_id": "other"},
        ]:
            with pytest.raises(ApiError, match="expired"):
                repo.lock_github_authorization(other, digest)
        with pytest.raises(ApiError, match="expired"):
            Repository(db, MagicMock(user_id="other")).lock_github_authorization(cluster, digest)
        app.installation.assert_not_called()
        # Migration 021 allows a shared installation but never a shared grant.
        db.execute("""
            INSERT INTO customer_management.customers
              (customer_id,onboarding_request_id,name,status,created_by)
              VALUES ('CUS-other','req-other','Other fixture','ACTIVE','engineer');
            INSERT INTO cluster_management.github_app_connections
              (connection_id,customer_id,organization_login,installation_id,status,created_by,updated_by)
              VALUES ('GHC-other','CUS-other','example-org',12,'ACTIVE','another','another');
        """)
        assert not repo.active_github_connection("CUS-other", "example-org")
        with pytest.raises(ApiError, match="expired"):
            service.complete_github_authorization("CLU-test", {**request, "state": "b"*43}, app)
        app.installation.assert_not_called()
        with pytest.raises(ApiError, match="unavailable"), db.transaction():
            app.ensure_private_repository.side_effect = ApiError(502, "UNAVAILABLE", "unavailable")
            service.complete_github_authorization("CLU-test", request, app)
        assert not repo.active_github_connection("CUS-test", "example-org")
        app.ensure_private_repository.side_effect = None
        request = begin()  # GitHub codes are one-use even after a database rollback.
        digest = service._github_state(cluster, settings, request["state"])
        service.complete_github_authorization("CLU-test", request, app)
        with pytest.raises(ApiError, match="expired"):
            repo.lock_github_authorization(cluster, digest)
        assert repo.active_github_connection("CUS-test", "example-org")["installation_id"] == 12
        assert not repo.active_github_connection("CUS-other", "example-org")
        assert repo.system_repository("CLU-test")["repository_id"] == 31
        assert repo.get("CLU-test")["status"] == "UNDER_REVIEW"
        service.provisioner.start.assert_not_called()
        other = db.execute("SELECT * FROM cluster_management.github_app_connections "
                           "WHERE connection_id='GHC-other'").fetchone()
        assert other["permissions"] == {} and other["updated_by"] == "another"
        connection = repo.active_github_connection("CUS-test", "example-org")
        proof = connection["permissions"]["_naviganOwner"]
        assert (proof["userId"], proof["organizationId"], proof["appId"]) == (7, 9, 30)
        assert "test-code" not in str(connection) and "unit-user-token" not in str(connection)
        monkeypatch.setenv("GITHUB_APP_ID", "31")
        assert not repo.active_github_connection("CUS-test", "example-org")
