"""Request shaping for the real connector, exercised with a fake transport (no network)."""
from datetime import date
from decimal import Decimal

import pytest

from ads_monitor.connectors.base import RequestContext
from ads_monitor.connectors.google_ads import (
    GoogleAdsReadOnlyConnector,
    campaign_daily_gaql,
    normalize_customer_id,
)
from ads_monitor.errors import ConnectorError


def make(transport=None):
    kw = {"transport": transport} if transport else {}
    return GoogleAdsReadOnlyConnector(api_version="v99", developer_token_provider=lambda: "DEV-TOKEN",
                                      access_token_provider=lambda: "ACCESS-TOKEN", **kw)


def test_login_customer_id_vs_customer_id():
    c = make()
    req = c.build_search_request(RequestContext("123-456-7890", "111-222-3333"), "SELECT customer.id FROM customer")
    assert req.path == "/v99/customers/1234567890/googleAds:searchStream"  # target account in URL
    assert req.headers["login-customer-id"] == "1112223333"                 # manager in header
    direct = c.build_search_request(RequestContext("1234567890"), "SELECT customer.id FROM customer")
    assert "login-customer-id" not in direct.headers                        # direct access


def test_secrets_are_redacted_for_logging():
    req = make().build_search_request(RequestContext("1234567890"), "q")
    safe = req.redacted_headers()
    assert safe["Authorization"] == "***" and safe["developer-token"] == "***"
    assert "ACCESS-TOKEN" not in repr(safe) and "DEV-TOKEN" not in repr(safe)


def test_default_transport_never_touches_the_network():
    with pytest.raises(ConnectorError, match="not wired"):
        make().list_accessible_customers()


def test_api_version_must_be_pinned_explicitly():
    with pytest.raises(ValueError):
        GoogleAdsReadOnlyConnector(api_version="latest", developer_token_provider=str,
                                   access_token_provider=str)


@pytest.mark.parametrize("bad", ["123456789", "12345678901", "abc-def-ghij", "1234567890; DROP"])
def test_customer_id_validation(bad):
    with pytest.raises(ValueError):
        normalize_customer_id(bad)


def test_gaql_window():
    q = campaign_daily_gaql(date(2026, 11, 1), date(2026, 11, 7))
    assert "segments.date BETWEEN '2026-11-01' AND '2026-11-07'" in q
    assert "metrics.cost_micros" in q
    with pytest.raises(ValueError):
        campaign_daily_gaql(date(2026, 11, 7), date(2026, 11, 1))


def test_parses_search_stream_payload_with_int64_strings():
    seen = []

    def fake(req):
        seen.append(req)
        return [{"results": [{
            "customer": {"id": "1234567890", "currencyCode": "KRW"},
            "campaign": {"id": "111"},
            "segments": {"date": "2026-11-01"},
            "metrics": {"costMicros": "52000000000", "impressions": "4000", "clicks": "180",
                        "conversions": 12.0, "conversionsValue": 1450000.0},
        }]}]

    rows = make(fake).fetch_campaign_daily_metrics(RequestContext("1234567890"),
                                                   date(2026, 11, 1), date(2026, 11, 1))
    assert len(seen) == 1 and seen[0].method == "POST"
    r = rows[0]
    assert r.cost_micros == 52_000_000_000 and isinstance(r.cost_micros, int)
    assert r.conversions == Decimal("12.0") and r.date == date(2026, 11, 1)
