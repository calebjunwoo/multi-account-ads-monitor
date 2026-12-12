"""MCP-002 smoke test: list accessible customers, then campaign IDs of ONE account.

Two read calls (listAccessibleCustomers + one searchStream). Every request path is
checked against the read-only allowlist, and the report counts write calls (must be 0).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ads_monitor.connectors.base import RequestContext
from ads_monitor.connectors.google_ads import GoogleAdsReadOnlyConnector, assert_read_only_path, normalize_customer_id
from ads_monitor.connectors.live_transport import HttpxTransport

CAMPAIGN_IDS_GAQL = "SELECT campaign.id FROM campaign"


@dataclass
class SmokeReport:
    accessible_customer_ids: list[str]
    target_accessible: bool
    campaign_ids: list[str] = field(default_factory=list)
    calls: list[tuple[str, str, int]] = field(default_factory=list)
    write_calls: int = 0
    passed: bool = False


def run_smoke(connector: GoogleAdsReadOnlyConnector, transport: HttpxTransport, *, customer_id: str,
              login_customer_id: str | None) -> SmokeReport:
    cid = normalize_customer_id(customer_id)
    accessible = connector.list_accessible_customers()
    rep = SmokeReport(accessible, cid in accessible or bool(login_customer_id))
    rows = connector.search(RequestContext(cid, normalize_customer_id(login_customer_id)
                                           if login_customer_id else None), CAMPAIGN_IDS_GAQL)
    rep.campaign_ids = sorted(str(r["campaign"]["id"]) for r in rows)
    rep.calls = list(transport.calls)
    for method, path, _status in rep.calls:
        assert_read_only_path(path)          # raises if anything else slipped through
        if ":mutate" in path or method not in ("GET", "POST"):
            rep.write_calls += 1
    rep.passed = rep.write_calls == 0 and all(s == 200 for _, _, s in rep.calls)
    return rep
