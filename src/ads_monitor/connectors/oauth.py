"""OAuth2 access tokens from a Keychain-stored refresh token (installed-app flow)."""
from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from ads_monitor.errors import AuthExpiredError, TransientUpstreamError

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/adwords"  # the only Google Ads scope; there is no read-only scope


class RefreshingAccessToken:
    """Callable returning a valid access token; refreshes ~60 s before expiry.
    Secrets are fetched through the given callables each refresh and not kept on the object
    beyond the current access token."""

    def __init__(self, *, client_id: Callable[[], str], client_secret: Callable[[], str],
                 refresh_token: Callable[[], str], http: httpx.Client | None = None) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._http = http or httpx.Client(timeout=30.0)
        self._token: str | None = None
        self._expires_at = 0.0

    def __call__(self) -> str:
        if self._token and time.monotonic() < self._expires_at - 60:
            return self._token
        resp = self._http.post(TOKEN_URL, data={
            "grant_type": "refresh_token",
            "client_id": self._client_id(),
            "client_secret": self._client_secret(),
            "refresh_token": self._refresh_token(),
        })
        if resp.status_code >= 500:
            raise TransientUpstreamError(f"token endpoint {resp.status_code}")
        body = resp.json() if resp.content else {}
        if resp.status_code != 200 or "access_token" not in body:
            # e.g. invalid_grant: refresh token revoked or expired (7 days while the consent
            # screen is in "Testing"). Only the error code is surfaced.
            raise AuthExpiredError(f"token refresh failed: {body.get('error', resp.status_code)}")
        self._token = body["access_token"]
        self._expires_at = time.monotonic() + float(body.get("expires_in", 3600))
        return self._token
