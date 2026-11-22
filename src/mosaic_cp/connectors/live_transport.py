"""Read-only live HTTP transport for GoogleAdsReadOnlyConnector (MCP-002).

Only constructed when MOSAIC_ADS_CONNECTOR=live. Every request is re-checked against
the read-only path allowlist right before it is sent; anything else raises
WriteDisabledError and never reaches the network. Tokens are not logged: only method,
path and status are recorded.
"""
from __future__ import annotations

from typing import Any

import httpx

from mosaic_cp.connectors.google_ads import BASE_URL, HttpRequest, assert_read_only_path
from mosaic_cp.errors import AuthExpiredError, ConnectorError, RateLimitedError, TransientUpstreamError


class AccessLevelError(ConnectorError):
    """The Cloud project is not approved for production accounts (Test access only)."""

    code = "ACCESS_LEVEL"
    retryable = False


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
        if "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION" in detail or "ACTION_NOT_PERMITTED" in detail:
            raise AccessLevelError(f"Cloud project lacks production access ({detail}); apply for Explorer access")
        raise ConnectorError(f"{resp.status_code} from Google Ads API ({detail})")
