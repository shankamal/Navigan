"""GitHub App web sign-in for cluster authorization. User tokens stay inside this call."""

import hashlib
import hmac
import json
import os
import re
import secrets
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from botocore.exceptions import BotoCoreError, ClientError

from navigan.shared.errors import ApiError


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(url, *, token=None, form=None):
    headers = {"Accept": "application/json", "User-Agent": "Navigan-Cluster-Management"}
    if token:
        headers.update({"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2026-03-10"})
    request = Request(url, data=urlencode(form).encode() if form else None, headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=5) as response:
            result = json.load(response)
            if isinstance(result, dict):
                return result
    except HTTPError as error:
        error.close()
        if error.code in {400, 401, 403, 404, 422}:
            raise ApiError(
                403,
                "GITHUB_OWNER_ACCESS_DENIED",
                "Sign in as an organization owner and check the GitHub App's Members read access.",
            ) from None
    except (URLError, OSError, ValueError):
        pass
    raise ApiError(
        502, "GITHUB_SIGN_IN_UNAVAILABLE", "GitHub verification is unavailable. Reconnect to retry."
    )


def _encode(value):
    return urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _configuration_error():
    return ApiError(
        503, "GITHUB_SIGN_IN_NOT_CONFIGURED", "Ask the platform administrator to configure GitHub sign-in."
    )


@dataclass(frozen=True)
class OwnerSignIn:
    app_id: int
    slug: str
    client_id: str
    callback: str
    secret_arn: str

    @classmethod
    def configured(cls):
        app_id, slug, client_id, callback, arn = (
            os.getenv("GITHUB_APP_" + key, "").strip()
            for key in ("ID", "SLUG", "CLIENT_ID", "CALLBACK_URL", "CLIENT_SECRET_ARN")
        )
        if (
            not re.fullmatch(r"[1-9][0-9]{0,17}", app_id)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", slug)
            or not re.fullmatch(r"[A-Za-z0-9._-]+", client_id)
            or not re.fullmatch(r"https://[A-Za-z0-9.-]+/github/callback", callback)
            or not re.fullmatch(r"arn:[a-z-]+:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:[\w/+=.@-]+", arn)
        ):
            raise _configuration_error()
        return cls(int(app_id), slug, client_id, callback, arn)

    def _secret(self, app):
        try:
            value = app.secrets.get_secret_value(SecretId=self.secret_arn).get("SecretString")
        except (ClientError, BotoCoreError):
            raise _configuration_error() from None
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{20,256}", value.strip()):
            raise _configuration_error()
        return value.strip()

    @staticmethod
    def _verifier(secret, state):
        # A fresh 256-bit state per flow, with a server-only verifier reproducible
        # on any Lambda instance. Never persist a verifier or send it to the UI.
        return _encode(hmac.digest(secret.encode(), b"navigan/github-pkce/v1\x00" + state.encode(), "sha256"))

    def begin(self, app, organization):
        state = secrets.token_urlsafe(32)
        verifier = self._verifier(self._secret(app), state)
        sign_in = "https://github.com/login/oauth/authorize?" + urlencode(
            {
                "state": state,
                "client_id": self.client_id,
                "redirect_uri": self.callback,
                "code_challenge": _encode(hashlib.sha256(verifier.encode()).digest()),
                "code_challenge_method": "S256",
            }
        )
        # Already installed organizations can sign in directly, without visiting
        # installation settings or modifying an existing app's repository access.
        try:
            existing = app.organization_installation(organization)
        except ApiError as error:
            if error.status != 404:
                raise ApiError(
                    502,
                    "GITHUB_INSTALLATION_LOOKUP_FAILED",
                    "The platform could not check the GitHub App installation. Reconnect to retry.",
                ) from None
            setup_state = secrets.token_urlsafe(32)
            return {
                "state": setup_state,
                "authorizationUrl": f"https://github.com/apps/{self.slug}/installations/new?state={setup_state}",
                "ownerState": state,
                "ownerAuthorizationUrl": sign_in,
            }
        if not isinstance(existing, dict):
            raise ApiError(
                502, "GITHUB_INSTALLATION_NOT_VERIFIED", "GitHub returned an invalid installation."
            )
        self.validate_installation(existing, organization, existing.get("id"))
        return {"state": state, "authorizationUrl": sign_in, "installationId": existing["id"]}

    def validate_installation(self, installation, organization, installation_id):
        if not isinstance(installation, dict):
            raise ApiError(
                502, "GITHUB_INSTALLATION_NOT_VERIFIED", "GitHub returned an invalid installation."
            )
        account = installation.get("account")
        if (
            type(installation_id) is not int
            or installation_id <= 0
            or installation.get("id") != installation_id
            or installation.get("app_id") != self.app_id
            or installation.get("suspended_at") is not None
        ):
            raise ApiError(422, "GITHUB_INSTALLATION_NOT_VERIFIED", "Check the GitHub App installation.")
        if (
            installation.get("target_type") != "Organization"
            or not isinstance(account, dict)
            or type(account.get("id")) is not int
            or account["id"] <= 0
            or str(account.get("login", "")).casefold() != organization.casefold()
        ):
            raise ApiError(
                422,
                "GITHUB_ORGANIZATION_MISMATCH",
                "Connect the organization selected in the cluster request.",
            )
        permissions = installation.get("permissions") or {}
        if (
            not isinstance(permissions, dict)
            or permissions.get("administration") != "write"
            or permissions.get("contents") != "write"
            or permissions.get("members") != "read"
        ):
            raise ApiError(
                422,
                "GITHUB_APP_PERMISSIONS_INSUFFICIENT",
                "The GitHub App requires Members read access and repository administration and contents write access.",
            )

    def verify_owner(self, app, installation, state, code):
        secret = self._secret(app)
        result = _request(
            "https://github.com/login/oauth/access_token",
            form={
                "client_id": self.client_id,
                "client_secret": secret,
                "code": code,
                "redirect_uri": self.callback,
                "code_verifier": self._verifier(secret, state),
            },
        )
        token = result.get("access_token")
        if (
            result.get("error")
            or not isinstance(token, str)
            or not token
            or not token.isprintable()
            or str(result.get("token_type", "")).lower() != "bearer"
        ):
            raise ApiError(
                403, "GITHUB_SIGN_IN_FAILED", "GitHub sign-in did not complete. Reconnect and try again."
            )
        account = installation["account"]
        login = account["login"]
        membership = _request(
            f"https://api.github.com/user/memberships/orgs/{quote(login, safe='')}",
            token=token,
        )
        org = membership.get("organization")
        user = membership.get("user")
        user_id = user.get("id") if isinstance(user, dict) else None
        if (
            not isinstance(org, dict)
            or membership.get("state") != "active"
            or membership.get("role") != "admin"
            or org.get("id") != account["id"]
            or str(org.get("login", "")).casefold() != login.casefold()
            or type(user_id) is not int
            or user_id <= 0
        ):
            raise ApiError(403, "GITHUB_OWNER_REQUIRED", f"Sign in with an active owner account for {login}.")
        # Membership alone does not associate the user's grant with this installation.
        # Page only on GitHub's fixed origin, never follow a response-supplied URL.
        for page in range(1, 6):
            data = _request(
                f"https://api.github.com/user/installations?per_page=100&page={page}", token=token
            )
            items = data.get("installations")
            if not isinstance(items, list):
                break
            for item in items:
                if isinstance(item, dict) and item.get("id") == installation["id"]:
                    self.validate_installation(item, login, installation["id"])
                    if item["account"]["id"] != account["id"]:
                        raise ApiError(403, "GITHUB_ORGANIZATION_MISMATCH", "GitHub organization IDs differ.")
                    return {
                        "userId": user_id,
                        "organizationId": account["id"],
                        "appId": self.app_id,
                        "installationId": installation["id"],
                    }
            if len(items) < 100:
                break
        else:
            raise ApiError(
                422,
                "GITHUB_INSTALLATION_LOOKUP_LIMIT",
                "Navigan could not finish checking your GitHub installations. Contact the platform administrator.",
            )
        raise ApiError(
            403,
            "GITHUB_INSTALLATION_ACCESS_DENIED",
            "The signed-in owner must have access to this GitHub App installation.",
        )
