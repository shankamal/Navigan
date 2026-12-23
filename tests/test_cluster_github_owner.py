"""Only simulated GitHub responses and secrets are used in this suite."""

import hashlib
import json
from base64 import urlsafe_b64encode
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from pydantic import ValidationError

from navigan.modules.cluster_management import github_owner
from navigan.modules.cluster_management.github_app import GitHubApp
from navigan.modules.cluster_management.models import CompleteGitHubAuthorization
from navigan.shared.errors import ApiError
from test_cluster_github import callback, github_flow as github_flow


def proof_steps(app):
    return [
        {"access_token": "owner-token", "refresh_token": "owner-refresh", "token_type": "bearer"},
        {
            "organization": {"login": "keystone", "id": 9},
            "user": {"id": 7},
            "state": "active",
            "role": "admin",
        },
        {"installations": [app.installation.return_value]},
    ]


@pytest.mark.parametrize("installed", [False, True])
def test_code_exchange_binds_approved_callback_and_pkce_without_token_storage(flow, installed):
    service, app, _ = flow
    if installed:
        app.organization_installation.side_effect = None
        app.organization_installation.return_value = app.installation.return_value
    result = service.begin_github_authorization("CLU-test", {"version": 1}, app)
    if installed:
        assert result["installationId"] == 12 and "ownerState" not in result
    else:
        assert result["ownerState"] != result["state"]
    url = urlsplit(result.get("ownerAuthorizationUrl", result["authorizationUrl"]))
    query = parse_qs(url.query)
    assert (url.scheme, url.netloc, url.path) == ("https", "github.com", "/login/oauth/authorize")
    assert query["client_id"] == ["sample-app"] and query["code_challenge_method"] == ["S256"]
    assert "scope" not in query
    state = query["state"][0]
    response = service.complete_github_authorization("CLU-test", {**callback(), "state": state}, app)
    token, member, installs = github_owner._request.call_args_list
    form = token.kwargs["form"]
    assert form["redirect_uri"] == query["redirect_uri"][0] == "https://navigan.example/github/callback"
    assert form["code"] == callback()["code"]
    assert form["client_id"] == "sample-app"
    assert member.args[0] == "https://api.github.com/user/memberships/orgs/Keystone"
    assert installs.args[0] == "https://api.github.com/user/installations?per_page=100&page=1"
    verifier = form["code_verifier"]
    assert query["code_challenge"] == [
        urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    ]
    assert len(verifier) == 43 and verifier != state
    proof = service.repo.complete_github_authorization.call_args.args[4]["_naviganOwner"]
    assert proof["userId"] == 7 and proof["organizationId"] == 9
    saved = str([result, response, service.repo.method_calls])
    for private in (form["client_secret"], form["code"], verifier, "unit-user-token"):
        assert private not in saved


@pytest.mark.parametrize(
    "invalid",
    [
        {"role": "member"},
        {"role": "billing_manager"},
        {"state": "pending"},
        {"state": "inactive"},
        {"user": {}},
        {"user": {"id": True}},
        {"organization": {"login": "other", "id": 9}},
        {"organization": {"login": "keystone", "id": 23}},
    ],
)
def test_denied_owner_never_creates_repo_or_resumes_preapproved_plan(flow, invalid):
    service, app, cluster = flow
    cluster["status"] = "APPROVED"
    steps = proof_steps(app)
    steps[1].update(invalid)
    github_owner._request.side_effect = steps
    with pytest.raises(ApiError) as caught:
        service.complete_github_authorization("CLU-test", callback(), app)
    assert caught.value.code == "GITHUB_OWNER_REQUIRED"
    service.repo.complete_github_authorization.assert_not_called()
    service.repo.save.assert_not_called()
    app.ensure_private_repository.assert_not_called()
    service.provisioner.start.assert_not_called()


@pytest.mark.parametrize("members", [None, "write", "none"])
def test_only_read_members_access_is_accepted(flow, members):
    service, app, _ = flow
    app.installation.return_value["permissions"]["members"] = members
    with pytest.raises(ApiError, match="Members read"):
        service.complete_github_authorization("CLU-test", callback(), app)
    github_owner._request.assert_not_called()
    service.repo.complete_github_authorization.assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        {"id": 42},
        {"app_id": 99},
        {"suspended_at": "today"},
        {"target_type": "User"},
        {"account": {"id": 24, "login": "keystone"}},
        {"account": {"id": 9, "login": "other"}},
    ],
)
def test_owner_cannot_use_an_unrelated_or_suspended_installation(flow, invalid):
    service, app, _ = flow
    steps = proof_steps(app)
    steps[2]["installations"] = [{**app.installation.return_value, **invalid}]
    github_owner._request.side_effect = steps
    with pytest.raises(ApiError):
        service.complete_github_authorization("CLU-test", callback(), app)
    service.repo.complete_github_authorization.assert_not_called()
    app.ensure_private_repository.assert_not_called()


@pytest.mark.parametrize("response", [{"error": "bad_verification_code"}, {}, {"access_token": "token"}])
def test_failed_code_exchange_never_activates_grant(flow, response):
    service, app, _ = flow
    github_owner._request.side_effect = [response]
    with pytest.raises(ApiError, match="did not complete"):
        service.complete_github_authorization("CLU-test", callback(), app)
    service.repo.complete_github_authorization.assert_not_called()


def test_lookup_uses_fixed_origin_across_pages(flow):
    service, app, _ = flow
    steps = proof_steps(app)
    steps.insert(2, {"installations": [{"id": 13}] * 100, "next": "https://example.invalid"})
    github_owner._request.side_effect = steps
    service.complete_github_authorization("CLU-test", callback(), app)
    assert (
        github_owner._request.call_args.args[0]
        == "https://api.github.com/user/installations?per_page=100&page=2"
    )


@pytest.mark.parametrize(
    "key,invalid",
    [
        ("ID", ""),
        ("CLIENT_ID", ""),
        ("CLIENT_SECRET_ARN", "*"),
        ("SLUG", "../other"),
        ("CALLBACK_URL", "http://localhost/github/callback"),
        ("CALLBACK_URL", "https://navigan.example/github/callback?next=https://example.invalid"),
    ],
)
def test_invalid_configuration_stops_before_starting_session(flow, monkeypatch, key, invalid):
    service, app, _ = flow
    monkeypatch.setenv("GITHUB_APP_" + key, invalid)
    with pytest.raises(ApiError, match="configure GitHub sign-in"):
        service.begin_github_authorization("CLU-test", {"version": 1}, app)
    service.repo.begin_github_authorization.assert_not_called()
    app.organization_installation.assert_not_called()


def test_missing_secret_fails_closed(flow):
    service, app, _ = flow
    app.secrets.get_secret_value.return_value = {}
    with pytest.raises(ApiError, match="configure GitHub sign-in"):
        service.begin_github_authorization("CLU-test", {"version": 1}, app)
    service.repo.begin_github_authorization.assert_not_called()


def test_reused_grant_requires_matching_immutable_organization(flow, monkeypatch):
    service, app, _ = flow
    monkeypatch.setattr("navigan.modules.cluster_management.service.GitHubApp", lambda: app)
    service.repo.active_github_connection.return_value = {
        "connection_id": "GHC-test",
        "installation_id": 12,
        "permissions": {"_naviganOwner": {"organizationId": 90}},
    }
    with pytest.raises(ApiError, match="Reconnect"):
        service.change("CLU-test", "approve", {"version": 1})
    app.ensure_private_repository.assert_not_called()
    service.provisioner.start.assert_not_called()


def test_installation_id_alone_is_never_an_owner_credential():
    invalid = callback()
    invalid.pop("code")
    with pytest.raises(ValidationError):
        CompleteGitHubAuthorization.model_validate(invalid)
    assert "test-code" not in repr(CompleteGitHubAuthorization.model_validate(callback()))


def test_organization_lookup_uses_app_credentials_and_escaped_slug():
    app = GitHubApp(MagicMock())
    app._jwt = MagicMock(return_value="app-only")
    app._request = MagicMock()
    app.organization_installation("one/two")
    app._request.assert_called_once_with("GET", "/orgs/one%2Ftwo/installation", "app-only")


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404, 422, 500])
def test_auth_http_errors_are_sanitized_and_redirects_blocked(monkeypatch, status):
    opener = MagicMock()
    opener.open.side_effect = HTTPError(
        "https://github.com/login/oauth/access_token",
        status,
        "sensitive",
        {},
        BytesIO(b"sensitive"),
    )
    make = MagicMock(return_value=opener)
    monkeypatch.setattr(github_owner, "build_opener", make)
    with pytest.raises(ApiError) as caught:
        github_owner._request("https://github.com/login/oauth/access_token", form={"code": "sensitive"})
    assert "sensitive" not in json.dumps(caught.value.payload("trace"))
    assert make.call_args.args[0].redirect_request(None) is None
    request = opener.open.call_args.args[0]
    assert request.get_method() == "POST" and "sensitive" not in request.full_url


def test_client_secret_exposed_only_to_cluster_api_as_an_arn():
    root = Path("infrastructure/template.yaml").read_text()
    child = Path("infrastructure/modules/cluster-management/template.yaml").read_text()
    for text in (root, child):
        yaml.compose(text)
    assert root.count("!Ref GitHubAppClientSecretArn") == 1
    function = child.split("  ClusterFunction:", 1)[1].split("  Type: AWS::Serverless::Function", 2)
    assert "GITHUB_APP_CLIENT_SECRET_ARN: !Ref GitHubAppClientSecretArn" in function[1]
    assert "- HasGitHubAppClientSecret" in function[1]
    assert child.count("!Ref GitHubAppClientSecretArn") == 3
    assert child.count("GITHUB_APP_CLIENT_SECRET_ARN:") == 1


def test_lambda_authorize_and_complete_no_code_or_user_token_in_replay(flow, monkeypatch):
    from contextlib import nullcontext
    from navigan.modules.cluster_management import handler
    from navigan.shared.access import EffectiveAccess, Scope

    service, app, _ = flow
    evaluator = MagicMock()
    evaluator.evaluate.return_value = EffectiveAccess(
        "architect",
        "Architect",
        1,
        frozenset({"cluster.approve"}),
        (Scope("CUSTOMER", "CUS-test"),),
    )
    cache = MagicMock()
    cache.idempotency_get.return_value = None
    monkeypatch.setattr(handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(handler, "Repository", lambda *_: service.repo)
    monkeypatch.setattr(handler, "CustomerRepository", lambda *_: cache)
    monkeypatch.setattr(handler, "AccessEvaluator", lambda _: evaluator)
    monkeypatch.setattr("navigan.modules.cluster_management.service.GitHubApp", lambda: app)

    def call(route, body):
        return handler.lambda_handler(
            {
                "rawPath": f"/api/v1/clusters/CLU-test/github/{route}",
                "headers": {"Content-Type": "application/json", "Idempotency-Key": route, "If-Match": "1"},
                "requestContext": {
                    "http": {"method": "POST"},
                    "authorizer": {
                        "jwt": {
                            "claims": {
                                "sub": "architect",
                                "roles": ["PLATFORM_ARCHITECT"],
                                "customer_ids": ["CUS-test"],
                            }
                        }
                    },
                },
                "body": json.dumps(body),
            },
            None,
        )

    result = call("authorize", {"version": 1})
    assert result["statusCode"] == 200
    approved = json.loads(result["body"])
    payload = {"version": 1, "state": approved["ownerState"], "installationId": 12}
    assert call("complete", payload)["statusCode"] == 400
    app.installation.assert_not_called()
    payload["code"] = "one-time-code"
    connected = call("complete", payload)
    assert connected["statusCode"] == 200 and connected["headers"]["Cache-Control"] == "no-store"
    assert json.loads(connected["body"])["clusterVersion"] == 2
    cache.idempotency_get.return_value = cache.idempotency_put.call_args.args[3]
    replay = call("complete", payload)
    assert replay["headers"]["Idempotency-Replayed"] == "true"
    app.installation.assert_called_once()
    app.ensure_private_repository.assert_called_once()
    assert "one-time-code" not in str([cache.method_calls, connected, replay])
    assert "unit-user-token" not in str([cache.method_calls, connected, replay])


def test_lookup_failure_is_not_treated_as_missing_installation(flow):
    service, app, _ = flow
    app.organization_installation.side_effect = ApiError(401, "BAD_APP", "example")
    with pytest.raises(ApiError) as error:
        service.begin_github_authorization("CLU-test", {"version": 1}, app)
    assert error.value.status == 502
    service.repo.begin_github_authorization.assert_not_called()


def test_installation_page_limit_fails_closed(flow):
    service, app, _ = flow
    github_owner._request.side_effect = proof_steps(app)[:2] + [{"installations": [{"id": 5}] * 100}] * 5
    with pytest.raises(ApiError) as error:
        service.complete_github_authorization("CLU-test", callback(), app)
    assert error.value.code == "GITHUB_INSTALLATION_LOOKUP_LIMIT"
    service.repo.complete_github_authorization.assert_not_called()
