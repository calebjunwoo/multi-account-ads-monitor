"""Google Ads read-only connector (W1 skeleton — **no live network calls**).

What exists here:
* GAQL query builders for the only reads the MVP needs.
* Header construction that keeps `login-customer-id` (the manager we act
  through) separate from `customer_id` (the account whose data we read).
* A transport seam with a path allowlist: only search / searchStream /
  listAccessibleCustomers may pass. Any `:mutate` path raises before a request
  object is built.

The default transport refuses to send anything. The live transport
(`live_transport.HttpxTransport`) is only built when ADS_MONITOR_ADS_CONNECTOR=live —
see docs/connect-real-account.md. The API version is not hard-coded; it is pinned
via config from the official release notes.

Developer tokens were sunset on 2026-09-09 (access is now tied to the Google Cloud
project of the OAuth client) and are ignored by the API, so the header is only sent
if a provider is explicitly given.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from ads_monitor.connectors.base import (
    AccountInfo,
    CampaignDailyRow,
    CampaignInfo,
    RequestContext,
    refuse_write,
)
from ads_monitor.errors import ConnectorError, WriteDisabledError

BASE_URL = "https://googleads.googleapis.com"
_CUSTOMER_ID = re.compile(r"^\d{10}$")
_API_VERSION = re.compile(r"^v\d+$")

# The only RPCs this connector may ever issue in the MVP.
_READ_PATH_PATTERNS = (
    re.compile(r"^/v\d+/customers:listAccessibleCustomers$"),
    re.compile(r"^/v\d+/customers/\d{10}/googleAds:search$"),
    re.compile(r"^/v\d+/customers/\d{10}/googleAds:searchStream$"),
)


def normalize_customer_id(raw: str) -> str:
    """'123-456-7890' -> '1234567890'. Raises on anything else."""
    cid = raw.replace("-", "").strip()
    if not _CUSTOMER_ID.match(cid):
        raise ValueError(f"invalid Google Ads customer id: {raw!r}")
    return cid


def campaign_daily_gaql(date_from: date, date_to: date) -> str:
    if date_from > date_to:
        raise ValueError("date_from must be <= date_to")
    return (
        "SELECT customer.id, customer.currency_code, campaign.id, segments.date, "
        "metrics.cost_micros, metrics.impressions, metrics.clicks, "
        "metrics.conversions, metrics.conversions_value "
        "FROM campaign "
        f"WHERE segments.date BETWEEN '{date_from.isoformat()}' AND '{date_to.isoformat()}'"
    )


CAMPAIGNS_GAQL = (
    "SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
    "campaign_budget.amount_micros FROM campaign"
)
ACCOUNT_GAQL = (
    "SELECT customer.id, customer.descriptive_name, customer.currency_code, "
    "customer.time_zone, customer.manager FROM customer LIMIT 1"
)


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    headers: Mapping[str, str]
    json: Mapping[str, Any] | None = None

    @property
    def url(self) -> str:
        return BASE_URL + self.path

    def redacted_headers(self) -> dict[str, str]:
        """Safe for logs."""
        hidden = {"authorization", "developer-token"}
        return {k: ("***" if k.lower() in hidden else v) for k, v in self.headers.items()}


Transport = Callable[[HttpRequest], Any]


def _disabled_transport(_req: HttpRequest) -> Any:
    raise ConnectorError(
        "live Google Ads transport is not wired in W1; real-account reads need explicit approval"
    )


def _opt_int(v: Any) -> int | None:
    return None if v is None else int(v)


def assert_read_only_path(path: str) -> None:
    if ":mutate" in path or not any(p.match(path) for p in _READ_PATH_PATTERNS):
        raise WriteDisabledError(f"path not in read-only allowlist: {path}")


class GoogleAdsReadOnlyConnector:
    source_name = "google_ads"

    def __init__(
        self,
        *,
        api_version: str,
        access_token_provider: Callable[[], str],
        developer_token_provider: Callable[[], str] | None = None,
        transport: Transport = _disabled_transport,
    ) -> None:
        if not _API_VERSION.match(api_version):
            raise ValueError("api_version must look like 'vNN' and be pinned from release notes")
        self.api_version = api_version
        self.source_version = api_version
        # Providers are called per request; tokens are never stored on the object.
        self._developer_token = developer_token_provider
        self._access_token = access_token_provider
        self._transport = transport

    # ---- request construction --------------------------------------------
    def build_headers(self, login_customer_id: str | None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._access_token()}",
            "Content-Type": "application/json",
        }
        if self._developer_token is not None:  # legacy, ignored by the API since 2026-09-09
            headers["developer-token"] = self._developer_token()
        if login_customer_id:
            headers["login-customer-id"] = normalize_customer_id(login_customer_id)
        return headers

    def build_search_request(self, ctx: RequestContext, query: str, stream: bool = True) -> HttpRequest:
        cid = normalize_customer_id(ctx.customer_id)
        rpc = "searchStream" if stream else "search"
        path = f"/{self.api_version}/customers/{cid}/googleAds:{rpc}"
        assert_read_only_path(path)
        return HttpRequest("POST", path, self.build_headers(ctx.login_customer_id), {"query": query})

    def _send(self, req: HttpRequest) -> Any:
        assert_read_only_path(req.path)  # re-check at the last moment
        return self._transport(req)

    @staticmethod
    def _results(payload: Any) -> list[dict]:
        # searchStream returns a list of batches; search returns one object.
        batches = payload if isinstance(payload, list) else [payload]
        return [r for b in batches for r in b.get("results", [])]

    def search(self, ctx: RequestContext, query: str) -> list[dict]:
        """Run one read-only GAQL query (searchStream) and return the result rows."""
        return self._results(self._send(self.build_search_request(ctx, query)))

    # ---- ReadOnlyAdsConnector --------------------------------------------
    def list_accessible_customers(self) -> list[str]:
        path = f"/{self.api_version}/customers:listAccessibleCustomers"
        assert_read_only_path(path)
        payload = self._send(HttpRequest("GET", path, self.build_headers(None)))
        return sorted(n.split("/")[-1] for n in payload.get("resourceNames", []))

    def get_account(self, ctx: RequestContext) -> AccountInfo:
        rows = self._results(self._send(self.build_search_request(ctx, ACCOUNT_GAQL)))
        if not rows:
            raise ConnectorError("customer query returned no rows")
        c = rows[0]["customer"]
        return AccountInfo(str(c["id"]), c.get("descriptiveName", ""), c["currencyCode"],
                           c["timeZone"], bool(c.get("manager", False)))

    def list_campaigns(self, ctx: RequestContext) -> list[CampaignInfo]:
        rows = self._results(self._send(self.build_search_request(ctx, CAMPAIGNS_GAQL)))
        return [
            CampaignInfo(str(r["campaign"]["id"]), r["campaign"].get("name", ""),
                         r["campaign"].get("status", "UNKNOWN"),
                         r["campaign"].get("advertisingChannelType"),
                         _opt_int(r.get("campaignBudget", {}).get("amountMicros")))
            for r in rows
        ]

    def fetch_campaign_daily_metrics(self, ctx: RequestContext, date_from: date, date_to: date
                                     ) -> list[CampaignDailyRow]:
        req = self.build_search_request(ctx, campaign_daily_gaql(date_from, date_to))
        out = []
        for r in self._results(self._send(req)):
            m = r.get("metrics", {})
            out.append(CampaignDailyRow(
                customer_id=str(r["customer"]["id"]),
                campaign_id=str(r["campaign"]["id"]),
                date=date.fromisoformat(r["segments"]["date"]),
                # REST encodes int64 as strings
                cost_micros=int(m.get("costMicros", 0)),
                impressions=int(m.get("impressions", 0)),
                clicks=int(m.get("clicks", 0)),
                conversions=Decimal(str(m.get("conversions", 0))),
                conversions_value=Decimal(str(m.get("conversionsValue", 0))),
                currency_code=r["customer"]["currencyCode"],
            ))
        return out

    def mutate(self, operation: str, *_a, **_k):
        refuse_write(operation)
