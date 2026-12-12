"""Read-only live HTTP transport for GoogleAdsReadOnlyConnector (MCP-002).

Only constructed when ADS_MONITOR_ADS_CONNECTOR=live. Every request is re-checked against
the read-only path allowlist right before it is sent; anything else raises
WriteDisabledError and never reaches the network. Tokens are not logged: only method,
path and status are recorded.
"""
from __future__ import annotations

from typing import Any

import httpx

from ads_monitor.connectors.google_ads import BASE_URL, HttpRequest, assert_read_only_path
from ads_monitor.errors import AuthExpiredError, ConnectorError, RateLimitedError, TransientUpstreamError


class AccessLevelError(ConnectorError):
    """The Cloud project is not approved for production accounts (Test access only)."""

    code = "ACCESS_LEVEL"
    retryable = False


class AuthorizationError(ConnectorError):
    """Authenticated, but not authorized for this account/project (403 AuthorizationError)."""

    code = "AUTHORIZATION"
    retryable = False


TEST_ACCESS_HINT = (
    "the Google Cloud project only has Test access, which cannot call production accounts. "
    "Apply for Explorer access on the Google Ads API Overview page in Cloud Console "
    "(docs/connect-real-account.md step 4)."
)
AUTHORIZATION_HINTS = {
    "USER_PERMISSION_DENIED": "the signed-in Google user has no access to this account; if you reach it through "
                              "a manager (MCC) account, pass --login-customer-id",
    "CUSTOMER_NOT_ENABLED": "the Google Ads account is not enabled (cancelled or not set up)",
}
GENERIC_AUTHORIZATION_HINT = (
    "check the account permission of the signed-in user and --login-customer-id. Known issue (official docs): "
    "projects upgraded after 2026-09-09 may get AUTHORIZATION_ERROR on production calls; the workaround is a new "
    "Cloud project with Explorer access."
)


def _error_codes(resp: httpx.Response) -> list[tuple[str, str]]:
    """[(category, value)] e.g. [("authorizationError", "USER_PERMISSION_DENIED")]."""
    try:
        body = resp.json()
    except ValueError:
        return []
    if isinstance(body, list) and body:
        body = body[0]
    err = body.get("error", {}) if isinstance(body, dict) else {}
    out: list[tuple[str, str]] = []
    for d in err.get("details", []) or []:
        for e in d.get("errors", []) or []:
            out.extend((str(k), str(v)) for k, v in (e.get("errorCode") or {}).items())
    return out


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    if isinstance(body, list) and body:
        body = body[0]
    err = body.get("error", {}) if isinstance(body, dict) else {}
    codes: list[str] = []
    for d in err.get("details", []) or []:
        for e in d.get("errors", []) or []:
            codes.extend(str(v) for v in (e.get("errorCode") or {}).values())
    return ",".join(codes) or str(err.get("status", ""))


class HttpxTransport:
    def __init__(self, *, timeout: float = 30.0, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(base_url=BASE_URL, timeout=timeout)
        self.calls: list[tuple[str, str, int]] = []  # (method, path, status) — no headers, no bodies

    def __call__(self, req: HttpRequest) -> Any:
        assert_read_only_path(req.path)
        if req.method not in ("GET", "POST"):
            raise ConnectorError(f"method {req.method} not allowed")
        resp = self._client.request(req.method, req.path, headers=dict(req.headers), json=req.json)
        self.calls.append((req.method, req.path, resp.status_code))
        if resp.status_code == 200:
            return resp.json()
        detail = _error_detail(resp)
        if resp.status_code == 401:
            raise AuthExpiredError(f"401 from Google Ads API ({detail})")
        if resp.status_code == 429:
            raise RateLimitedError(f"429 from Google Ads API ({detail})")
        if resp.status_code >= 500:
            raise TransientUpstreamError(f"{resp.status_code} from Google Ads API ({detail})")
        codes = _error_codes(resp)
        values = {v for _, v in codes}
        if "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION" in values or (
                "ACTION_NOT_PERMITTED" in values and resp.status_code == 403):
            raise AccessLevelError(f"{resp.status_code} {detail}: {TEST_ACCESS_HINT}")
        if any(cat == "authorizationError" for cat, _ in codes):
            hint = next((AUTHORIZATION_HINTS[v] for v in values if v in AUTHORIZATION_HINTS),
                        GENERIC_AUTHORIZATION_HINT)
            raise AuthorizationError(f"{resp.status_code} {detail}: {hint}")
        raise ConnectorError(f"{resp.status_code} from Google Ads API ({detail})")
