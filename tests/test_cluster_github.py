"""GitHub authorization boundaries for the cluster API. No live GitHub calls."""
import json
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import MagicMock

import pytest

from test_cluster import repository, row
from navigan.modules.cluster_management import handler, github_owner
from navigan.modules.cluster_management.github_app import GitHubApp
from navigan.modules.cluster_management.service import Service
from navigan.shared.access import EffectiveAccess, Scope
from navigan.shared.errors import ApiError

from navigan.modules.cluster_management.repository import Repository


def test_retry_retires_pending_sessions_without_database_delete():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [
        {"organization_login": "keystone", "repository_name": "demo-system"},
        {"connection_id": "GHC-1"},
    ]
    cluster = {
        "cluster_id": "CLU-1", "customer_id": "CUS-1",
        "configuration": {"platformBaseline": {"repository": {
            "organization": "keystone", "name": "demo-system",
        }}},
    }
    result = Repository(db, MagicMock(user_id="reviewer")).begin_github_authorization(cluster, "a" * 64)
    assert result["connectionId"] == "GHC-1"
    writes = [(sql, args) for (sql, args), _ in db.execute.call_args_list if not sql.startswith("SELECT")]
    assert len(writes) == 2
    assert writes[0] == (
        "UPDATE cluster_management.github_app_authorization_states SET consumed_at=now() "
        "WHERE connection_id=%s AND consumed_at IS NULL",
        ["GHC-1"],
    )
    assert writes[1][0].startswith("INSERT INTO cluster_management.github_app_authorization_states")
    assert writes[1][1][:3] == ["a" * 64, "GHC-1", "reviewer"]


def configure_owner(monkeypatch, app, organization="Keystone"):
    for key, value in {
        "SLUG": "test-navigation", "ID": "30", "CLIENT_ID": "sample-app",
        "CLIENT_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:example-client",
        "CALLBACK_URL": "https://navigan.example/github/callback",
    }.items():
        monkeypatch.setenv("GITHUB_APP_" + key, value)
    app.secrets.get_secret_value.return_value = {"SecretString": "example-secret-for-tests-only"}
    app.organization_installation.side_effect = ApiError(404, "MISSING", "Not installed")
    app.installation.return_value = {
        "id": 12, "app_id": 30, "target_type": "Organization", "account": {"login": organization, "id": 9},
        "permissions": {"contents": "write", "administration": "write", "members": "read"},
    }
    owner = {"state": "active", "role": "admin", "user": {"id": 7},
             "organization": {"id": 9, "login": organization.lower()}}

    def respond(url, *, token=None, form=None):
        if url == "https://github.com/login/oauth/access_token":
            return {"access_token": "unit-user-token", "token_type": "bearer"}
        assert token == "unit-user-token"
        if url.startswith("https://api.github.com/user/memberships/orgs/"):
            return owner
        assert url.startswith("https://api.github.com/user/installations?")
        return {"installations": [app.installation.return_value]}

    monkeypatch.setattr(github_owner, "_request", MagicMock(side_effect=respond))


@pytest.fixture(name="flow")
def github_flow(monkeypatch):
    value = row("UNDER_REVIEW")
    value["configuration"]["platformBaseline"] = {
        "repository": {"organization": "keystone", "name": "demo-system",
                       "connectionStatus": "AUTHORIZATION_REQUIRED"}
    }
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    repo.begin_github_authorization.return_value = {"connectionId": "GHC-test"}
    repo.complete_github_authorization.return_value = {
        "connectionId": "GHC-test", "organization": "keystone", "installationId": 12,
    }
    repo.system_repository.return_value = {"organization_login": "keystone", "repository_name": "demo-system"}
    app = MagicMock()
    configure_owner(monkeypatch, app)
    app.ensure_private_repository.return_value = {
        "id": 123, "html_url": "https://github.com/keystone/demo-system",
    }
    planner = MagicMock()
    planner.start.return_value = ("job-1", "scope")
    return Service(repo, "trace", planner), app, value


def callback():
    return {"version": 1, "state": "a" * 43, "installationId": 12, "code": "test-code"}


@pytest.mark.parametrize("status", ["UNDER_REVIEW", "APPROVED", "ACTIVE", "BOOTSTRAP_FAILED"])
def test_connect_private_system_repo_and_only_resume_preapproved_plan(flow, status):
    service, app, value = flow
    value["status"] = status
    start = service.begin_github_authorization("CLU-test", {"version": 1}, app)
    assert start["authorizationUrl"] == f"https://github.com/apps/test-navigation/installations/new?state={start['state']}"
    assert start["expiresInSeconds"] == 900
    digest = service.repo.begin_github_authorization.call_args.args[1]
    assert len(digest) == 64 and start["state"] not in digest
    result = service.complete_github_authorization("CLU-test", {**callback(), "state": start["ownerState"]}, app)
    service.repo.lock_github_authorization.assert_called_once_with(value, digest)
    assert service.repo.complete_github_authorization.call_args.args[1] == digest
    assert result["clusterVersion"] == 2
    assert value["configuration"]["platformBaseline"]["repository"]["connectionStatus"] == "ACTIVE"
    assert value["configuration"]["platformBaseline"]["repository"]["ownerVerified"] is True
    assert value["configuration"]["platformBaseline"]["repository"]["accessVerifiedAt"]
    app.ensure_private_repository.assert_called_once_with(12, "keystone", "demo-system", registered=False)
    if status == "APPROVED":
        assert value["status"] == "PLAN_RUNNING"
        service.provisioner.start.assert_called_once()
        assert service.provisioner.start.call_args.args[0] == "plan"
    else:
        assert value["status"] == status
        service.provisioner.start.assert_not_called()


def test_state_is_bound_to_the_actor_customer_cluster_version_repository_and_nonce(flow):
    service, _, value = flow

    def digest(cluster, nonce="a"):
        return service._github_state(cluster, cluster["configuration"]["platformBaseline"]["repository"], nonce)

    original = digest(value)
    for key in ("customer_id", "cluster_id", "version"):
        assert digest({**value, key: "other"}) != original
    for key in ("organization", "name"):
        other = deepcopy(value)
        other["configuration"]["platformBaseline"]["repository"][key] = "other"
        assert digest(other) != original
    assert digest(value, "b") != original
    service.repo.principal = MagicMock(user_id="other")
    assert digest(value) != original


@pytest.mark.parametrize("case", ["stale", "ineligible", "no-repository", "used"])
def test_invalid_request_is_rejected_before_github(flow, case):
    service, app, value = flow
    if case == "stale":
        value["version"] += 1
    if case == "ineligible":
        value["status"] = "REJECTED"
    if case == "no-repository":
        value["configuration"].clear()
    if case == "used":
        service.repo.lock_github_authorization.side_effect = ApiError(422, "EXPIRED", "Expired")
    with pytest.raises(ApiError):
        service.complete_github_authorization("CLU-test", callback(), app)
    app.installation.assert_not_called()
    service.repo.complete_github_authorization.assert_not_called()


@pytest.mark.parametrize("change", [
    {"target_type": "User"}, {"account": {"login": "other"}}, {"suspended_at": "2026-12-23"},
    {"id": 45}, {"permissions": {"contents": "write"}}, {"permissions": {"administration": "write"}},
])
def test_invalid_installation_cannot_activate_connection(flow, change):
    service, app, _ = flow
    app.installation.return_value.update(change)
    with pytest.raises(ApiError):
        service.complete_github_authorization("CLU-test", callback(), app)
    service.repo.complete_github_authorization.assert_not_called()
    app.ensure_private_repository.assert_not_called()
    service.provisioner.start.assert_not_called()


@pytest.mark.parametrize("change", [{"organization_login": "other"}, {"repository_name": "other"}, {"repository_id": 14}])
def test_repository_binding_drift_stops_planning(flow, change):
    service, app, value = flow
    value["status"] = "APPROVED"
    service.repo.system_repository.return_value.update(change)
    with pytest.raises(ApiError, match="registered"):
        service.complete_github_authorization("CLU-test", callback(), app)
    service.repo.mark_system_repository_active.assert_not_called()
    service.provisioner.start.assert_not_called()


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("change", [{}, {"private": False}, {"visibility": "internal"},
                                    {"full_name": "other/demo"}, {"html_url": "https://example.org/org/demo"}, {"id": None}])
def test_created_or_existing_repository_is_private_and_exact(existing, change):
    app = GitHubApp(MagicMock())
    app.installation_token = MagicMock(return_value="test-only")
    result = {"id": 2, "full_name": "Org/demo", "private": True, "html_url": "https://github.com/Org/demo", **change}
    app.repository_token = MagicMock(return_value={"token": "scoped-token"})
    app._request = MagicMock(side_effect=([ApiError(422, "EXISTS", "Exists")] if existing else []) + [result, result])
    if change:
        with pytest.raises(ApiError):
            app.ensure_private_repository(12, "org", "demo")
    else:
        assert app.ensure_private_repository(12, "org", "demo") == result
        app.repository_token.assert_called_once_with(12, "demo")
        assert app._request.call_args_list[-1].args == ("GET", "/repos/org/demo", "scoped-token")
    assert app._request.call_args_list[0].args[3]["private"] is True


@pytest.mark.parametrize("route", ["authorize", "complete", "prepare"])
@pytest.mark.parametrize("grants,customer", [(set(), "CUS-test"), ({"cluster.approve"}, "CUS-other")])
def test_revoked_access_denied_before_idempotency_replay(flow, monkeypatch, route, grants, customer):
    service, _, _ = flow
    evaluator = MagicMock()
    evaluator.evaluate.return_value = EffectiveAccess(
        "architect", "Architect", 1, frozenset(grants), (Scope("CUSTOMER", customer),),
    )
    cache = MagicMock()
    monkeypatch.setattr(handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(handler, "Repository", lambda *_: service.repo)
    monkeypatch.setattr(handler, "CustomerRepository", lambda *_: cache)
    monkeypatch.setattr(handler, "AccessEvaluator", lambda _: evaluator)
    result = handler.lambda_handler({
        "rawPath": f"/api/v1/clusters/CLU-test/github/{'authorize' if route == 'prepare' else route}",
        "headers": {"Content-Type": "application/json", "Idempotency-Key": "replay-key", "If-Match": "1"},
        "requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": {
            "sub": "architect", "roles": ["PLATFORM_ARCHITECT"], "customer_ids": ["CUS-test"],
        }}}},
        "body": json.dumps(callback() if route == "complete" else {
            "version": 1, **({"prepareRepository": True} if route == "prepare" else {}),
        }),
    }, None)
    assert result["statusCode"] == 403
    cache.idempotency_get.assert_not_called()


def test_registered_repository_is_only_read_never_recreated():
    app = GitHubApp(MagicMock())
    app.repository_token = MagicMock(return_value={"token": "test-only"})
    app._request = MagicMock(side_effect=ApiError(404, "MISSING", "Missing"))
    with pytest.raises(ApiError, match="Missing"):
        app.ensure_private_repository(12, "example", "demo", registered=True)
    app._request.assert_called_once_with("GET", "/repos/example/demo", "test-only")


def test_installation_conflict_does_not_bind_repository():
    db = MagicMock()
    db.execute.return_value.fetchone.side_effect = [{"connection_id": "GHC-1"}, None]
    with pytest.raises(ApiError, match="cannot be linked"):
        Repository(db, MagicMock(user_id="reviewer")).complete_github_authorization(
            {"customer_id": "CUS-1"}, "a" * 64, {"connection_id": "GHC-1", "organization_login": "keystone"}, 12, {},
        )
    assert db.execute.call_count == 2


def test_expiry_during_installation_check_blocks_activation():
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = None
    with pytest.raises(ApiError, match="expired"):
        Repository(db, MagicMock(user_id="reviewer")).complete_github_authorization(
            {"customer_id": "CUS-1"}, "a" * 64, {"connection_id": "GHC-1", "organization_login": "keystone"}, 12, {},
        )
    db.execute.assert_called_once()


def test_review_connect_then_approve_plans_once_against_the_registered_repository(flow, monkeypatch):
    service, app, value = flow
    monkeypatch.setattr("navigan.modules.cluster_management.service.GitHubApp", lambda: app)
    value["status"] = "SUBMITTED"
    value["workflow"] = {"submitted": {"by": "engineer"}}
    reviewed = service.change("CLU-test", "review", {"version": 1})
    assert reviewed["status"] == "UNDER_REVIEW"
    authorization = service.begin_github_authorization("CLU-test", {"version": reviewed["version"]}, app)
    result = service.complete_github_authorization(
        "CLU-test", {"version": reviewed["version"], "installationId": 12, "state": authorization["ownerState"], "code": "test-code"}, app,
    )
    service.provisioner.start.assert_not_called()
    service.repo.active_github_connection.return_value = {
        "connection_id": "GHC-test", "installation_id": 12,
        "permissions": service.repo.complete_github_authorization.call_args.args[4],
    }
    service.repo.system_repository.return_value["repository_id"] = 123
    decision = {"version": result["clusterVersion"], "comments": "Reviewed"}
    approved = service.change("CLU-test", "approve", decision)
    assert approved["status"] == "PLAN_RUNNING"
    app.ensure_private_repository.assert_called_with(12, "keystone", "demo-system", registered=True)
    with pytest.raises(ApiError, match="Reload"):
        service.change("CLU-test", "approve", decision)
    service.provisioner.start.assert_called_once()
    assert service.provisioner.start.call_args.args[0] == "plan"


def test_mismatched_registered_organization_cannot_retire_other_sessions():
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = {
        "organization_login": "other-org", "repository_name": "demo-system",
    }
    cluster = {"cluster_id": "CLU-test", "configuration": {"platformBaseline": {
        "repository": {"organization": "keystone", "name": "demo-system"},
    }}}
    with pytest.raises(ApiError, match="registered"):
        Repository(db, MagicMock()).begin_github_authorization(cluster, "a" * 64)
    db.execute.assert_called_once()


@pytest.mark.parametrize("stage,status,code", [
    ("REGISTERED_REPOSITORY_TOKEN", 401, "GITHUB_APP_AUTHENTICATION_FAILED"),
    ("REGISTERED_REPOSITORY_TOKEN", 422, "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED"),
    ("REGISTERED_REPOSITORY_READ", 403, "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED"),
    ("REGISTERED_REPOSITORY_READ", 404, "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED"),
    ("REGISTERED_REPOSITORY_READ", 429, "GITHUB_REPOSITORY_CHECK_UNAVAILABLE"),
    ("REGISTERED_REPOSITORY_READ", 503, "GITHUB_REPOSITORY_CHECK_UNAVAILABLE"),
])
def test_registered_github_errors_show_safe_stage_without_recreation(stage, status, code):
    app = GitHubApp(MagicMock())
    failure = ApiError(status, "GITHUB_API_REQUEST_FAILED", "raw secret-bearing provider response")
    failure.github_details = "private-provider-content"
    app.repository_token = MagicMock(return_value={"token": "test-token"})
    app._request = MagicMock(return_value={"private": True, "id": 91})
    failing = app.repository_token if stage.endswith("TOKEN") else app._request
    failing.side_effect = failure
    with pytest.raises(ApiError) as exc:
        app.ensure_private_repository(12, "sample-org", "original", registered=True)
    error = exc.value
    assert error.code == code
    assert error.status == (502 if status >= 429 else 409)
    assert error.details == {"githubStage": stage, "githubStatus": status}
    serialized = json.dumps(error.payload("reference"))
    assert "raw secret" not in serialized and "private-provider-content" not in serialized
    assert "test-token" not in serialized
    assert "replacement" in error.message.lower()
    if stage.endswith("TOKEN"):
        app._request.assert_not_called()
    else:
        app._request.assert_called_once_with("GET", "/repos/sample-org/original", "test-token")


@pytest.mark.parametrize("status,stage", [(403, "REPOSITORY_CREATE"), (422, "EXISTING_REPOSITORY_READ")])
def test_new_repository_failure_identifies_create_or_read_without_extra_requests(status, stage):
    app = GitHubApp(MagicMock())
    app.installation_token = MagicMock(return_value="test-token")
    app._request = MagicMock(side_effect=[
        ApiError(status, "GITHUB_API_REQUEST_FAILED", "upstream detail"),
        ApiError(404, "GITHUB_API_REQUEST_FAILED", "private detail"),
    ])
    with pytest.raises(ApiError) as exc:
        app.ensure_private_repository(12, "sample-org", "original")
    assert exc.value.code == "GITHUB_REPOSITORY_PROVISIONING_FAILED"
    assert exc.value.details["githubStage"] == stage
    assert app._request.call_count == (2 if status == 422 else 1)
    assert app._request.call_args_list[0].args[0] == "POST"


def test_upstream_installation_unauthorized_does_not_expire_navigan_session():
    app = GitHubApp(MagicMock())
    app._jwt = MagicMock(return_value="test-only")
    app._request = MagicMock(side_effect=ApiError(401, "GITHUB_API_REQUEST_FAILED", "private detail"))
    with pytest.raises(ApiError) as exc:
        app.installation(12)
    assert exc.value.status == 409
    assert exc.value.code == "GITHUB_APP_AUTHENTICATION_FAILED"
    assert exc.value.details == {"githubStage": "INSTALLATION_LOOKUP", "githubStatus": 401}


def test_registered_repository_failure_does_not_save_approval_or_start_plan(flow, monkeypatch):
    service, app, value = flow
    monkeypatch.setattr("navigan.modules.cluster_management.service.GitHubApp", lambda: app)
    value["workflow"] = {"submitted": {"by": "engineer"}}
    service.repo.active_github_connection.return_value = {
        "connection_id": "GHC-test", "installation_id": 12, "permissions": {
            "_naviganOwner": {"organizationId": 9},
        },
    }
    service.repo.system_repository.return_value["repository_id"] = 123
    app.ensure_private_repository.side_effect = ApiError(
        409, "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED", "Restore original repository access.",
        {"githubStage": "REGISTERED_REPOSITORY_TOKEN", "githubStatus": 404},
    )
    with pytest.raises(ApiError) as exc:
        service.change("CLU-test", "approve", {"version": value["version"], "comments": "Reviewed"})
    assert exc.value.code == "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED"
    app.ensure_private_repository.assert_called_once_with(12, "keystone", "demo-system", registered=True)
    service.repo.save.assert_not_called()
    service.repo.record.assert_not_called()
    service.repo.mark_system_repository_active.assert_not_called()
    service.provisioner.start.assert_not_called()


@pytest.mark.parametrize("stage", ["TOKEN", "READ", "ID"])
def test_new_repository_requires_scoped_token_read_and_identical_id(stage):
    app = GitHubApp(MagicMock())
    exact = {"id": 123, "full_name": "org/demo", "private": True,
             "html_url": "https://github.com/org/demo"}
    app.installation_token = MagicMock(return_value="provisioning-token")
    failure = ApiError(422, "GITHUB_API_REQUEST_FAILED", "provider details")
    app.repository_token = MagicMock(
        side_effect=failure if stage == "TOKEN" else None,
        return_value={"token": "scoped-token"},
    )
    app._request = MagicMock(side_effect=[exact, failure if stage == "READ" else {**exact, "id": 456}])
    with pytest.raises(ApiError) as exc:
        app.ensure_private_repository(12, "org", "demo")
    if stage == "ID":
        assert exc.value.code == "SYSTEM_REPOSITORY_MISMATCH"
    else:
        assert exc.value.code == "GITHUB_NEW_REPOSITORY_ACCESS_FAILED"
        assert exc.value.details["githubStage"] == f"NEW_REPOSITORY_{stage}"
    assert sum(call.args[0] == "POST" for call in app._request.call_args_list) == 1
    app.repository_token.assert_called_once_with(12, "demo")


@pytest.mark.parametrize("registered", [False, True])
def test_existing_owner_connection_prepares_repository_without_oauth_or_approval(flow, registered):
    service, app, value = flow
    value["workflow"] = {"submitted": {"by": "engineer"}}
    if registered:
        service.repo.system_repository.return_value["repository_id"] = 123
    service.repo.active_github_connection.return_value = {
        "connection_id": "GHC-test", "installation_id": 12,
        "permissions": {"_naviganOwner": {"organizationId": 9}},
    }
    result = service.begin_github_authorization("CLU-test", {"version": 1, "prepareRepository": True}, app)
    assert result["status"] == "UNDER_REVIEW"
    assert result["version"] == 2
    assert "approved" not in value["workflow"]
    assert value["configuration"]["platformBaseline"]["repository"]["accessVerifiedAt"]
    app.installation.assert_called_once_with(12)
    app.ensure_private_repository.assert_called_once_with(12, "keystone", "demo-system", registered=registered)
    service.repo.begin_github_authorization.assert_not_called()
    service.repo.complete_github_authorization.assert_not_called()
    service.provisioner.start.assert_not_called()
    service.repo.record.assert_called_once()


@pytest.mark.parametrize("case,code", [
    ("missing", "GITHUB_AUTHORIZATION_REQUIRED"),
    ("author", "INDEPENDENT_REVIEW_REQUIRED"),
    ("active", "GITHUB_READINESS_NOT_AVAILABLE"),
    ("wrong-owner", "GITHUB_ORGANIZATION_MISMATCH"),
    ("denied", "GITHUB_NEW_REPOSITORY_ACCESS_FAILED"),
])
def test_preparation_stays_unapproved_on_failure(flow, case, code):
    service, app, value = flow
    value["workflow"] = {"submitted": {"by": "engineer"}}
    connection = {"connection_id": "GHC-test", "installation_id": 12,
                  "permissions": {"_naviganOwner": {"organizationId": 9}}}
    service.repo.active_github_connection.return_value = connection
    if case == "missing":
        service.repo.active_github_connection.return_value = None
    elif case == "author":
        value["created_by"] = "architect"
    elif case == "active":
        value["status"] = "ACTIVE"
    elif case == "wrong-owner":
        connection["permissions"]["_naviganOwner"]["organizationId"] = 99
    elif case == "denied":
        app.ensure_private_repository.side_effect = ApiError(
            409, code, "Restore exact access", {"githubStage": "NEW_REPOSITORY_TOKEN", "githubStatus": 422})
    with pytest.raises(ApiError) as exc:
        service.begin_github_authorization("CLU-test", {"version": 1, "prepareRepository": True}, app)
    assert exc.value.code == code
    if case == "denied":
        assert exc.value.details["githubSettingsUrl"] == "https://github.com/organizations/keystone/settings/installations/12"
    assert value["version"] == 1
    assert "approved" not in value["workflow"]
    service.repo.save.assert_not_called()
    service.repo.mark_system_repository_active.assert_not_called()
    service.provisioner.start.assert_not_called()
