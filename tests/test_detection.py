"""Detection end to end: mock history -> sync -> rules -> anomalies API."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from ads_monitor.api.main import create_app
from ads_monitor.connectors.base import AccountInfo, CampaignDailyRow, CampaignInfo
from ads_monitor.connectors.mock_google_ads import MockGoogleAdsConnector
from ads_monitor.db import tenant_tx
from ads_monitor.detection.service import run_detection
from ads_monitor.sync import run_sync

ROLE = "ads_monitor_app"
AS_OF = date(2026, 11, 21)
NOW = datetime(2026, 11, 21, 3, 0, tzinfo=UTC)  # 12:00 in Seoul
FIRST, LAST = date(2026, 10, 1), date(2026, 11, 20)
M = 1_000_000


def history_connector() -> MockGoogleAdsConnector:
    """111 is healthy. 112 has a conversion collapse (11-11..11-17) and a spend spike on 11-20."""
    c = MockGoogleAdsConnector()
    c.add_account(AccountInfo("1234567890", "Demo KR", "KRW", "Asia/Seoul"), managers={"1112223333"})
    c.add_campaign("1234567890", CampaignInfo("111", "Brand", "ENABLED", "SEARCH", 60_000 * M))
    c.add_campaign("1234567890", CampaignInfo("112", "PMax", "ENABLED", "PERFORMANCE_MAX", 32_000 * M))
    d = FIRST
    while d <= LAST:
        c.put_row(CampaignDailyRow("1234567890", "111", d, 52_000 * M, 4000, 180, Decimal(12),
                                   Decimal(1_450_000), "KRW"))
        conv = Decimal(1) if date(2026, 11, 11) <= d <= date(2026, 11, 17) else Decimal("4.5")
        cost = 90_000 * M if d == LAST else 31_500 * M
        c.put_row(CampaignDailyRow("1234567890", "112", d, cost, 9000, 95, conv, Decimal(380_000), "KRW"))
        d += timedelta(days=1)
    return c


@pytest.fixture
def hist(engine, tenant_a):
    conn = history_connector()
    r = run_sync(engine, conn, tenant_id=tenant_a["id"], account_id=tenant_a["accounts"]["kr"],
                 date_from=FIRST, date_to=LAST, idempotency_key="hist", app_role=ROLE)
    assert r.status == "succeeded" and r.rows_inserted == 2 * 51
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:  # pin freshness to the test clock
        c.execute(text("UPDATE ad_accounts SET last_success_at = :t"), {"t": NOW - timedelta(hours=2)})
    return conn


def detect(engine, tenant, **kw):
    return run_detection(engine, tenant_id=tenant["id"], account_id=tenant["accounts"]["kr"],
                         app_role=ROLE, now_utc=NOW, **kw)


def verdicts(out):
    return {(r["scope"]["campaign_id"], r["rule_id"]): (r["decision"], r["severity"], r["hold_reason"])
            for r in out.results}


def test_expected_verdicts_on_mock_history(engine, tenant_a, hist):
    out = detect(engine, tenant_a)
    assert out.as_of == AS_OF
    assert verdicts(out) == {
        ("111", "CPA_INCREASE"): ("no_fire", None, None),
        ("111", "SPEND_SPIKE"): ("no_fire", None, None),
        ("111", "CONVERSION_DROP"): ("no_fire", None, None),
        ("111", "BUDGET_DEPLETION_RISK"): ("no_fire", None, None),       # 52k of 60k = 87%
        ("112", "CPA_INCREASE"): ("fire", "high", None),                 # 31.5k/1 vs 7k
        ("112", "SPEND_SPIKE"): ("fire", "high", None),                  # 90k vs 31.5k avg
        ("112", "CONVERSION_DROP"): ("fire", "high", None),              # 7 vs 31.5 expected
        ("112", "BUDGET_DEPLETION_RISK"): ("fire", "medium", None),      # 98%, 98%, 281%
        # account level dilutes 112's problem:
        # CPA 584,500/91 = 6,423 vs 2,338,000/462 = 5,061 -> x1.27 < 1.30
        (None, "CPA_INCREASE"): ("no_fire", None, None),
        (None, "SPEND_SPIKE"): ("fire", "medium", None),                 # 142k vs 83.5k = x1.70
        (None, "CONVERSION_DROP"): ("no_fire", None, None),              # 91 vs 115.5 = 0.79
    }
    assert len(out.new_anomaly_ids) == 5


def test_evidence_row_ids_point_to_real_rows_of_this_tenant(engine, tenant_a, hist):
    out = detect(engine, tenant_a)
    fired = [r for r in out.results if r["decision"] == "fire"]
    ids = {i for r in fired for part in r["source_row_ids"].values() for i in part}
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        found = c.execute(text("SELECT count(*) FROM campaign_daily_metrics WHERE id = ANY(CAST(:ids AS uuid[]))"),
                          {"ids": list(ids)}).scalar()
        # the spend-spike row really has the cost the evidence claims
        spike = next(r for r in fired if r["rule_id"] == "SPEND_SPIKE" and r["scope"]["campaign_id"] == "112")
        cost = c.execute(text("SELECT cost_micros FROM campaign_daily_metrics WHERE id = :i"),
                         {"i": spike["source_row_ids"]["current"][0]}).scalar()
    assert found == len(ids)
    assert cost == spike["values"]["current"]["cost_micros"] == 90_000 * M


def test_rerun_is_idempotent(engine, tenant_a, hist):
    first = detect(engine, tenant_a)
    second = detect(engine, tenant_a)
    assert len(first.new_anomaly_ids) == 5 and second.new_anomaly_ids == []
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert c.execute(text("SELECT count(*) FROM anomalies")).scalar() == 5
        assert c.execute(text("SELECT count(*) FROM detection_runs")).scalar() == 2


def test_stale_account_produces_only_holds(engine, tenant_a, hist):
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE ad_accounts SET last_success_at = :t"), {"t": NOW - timedelta(days=3)})
    out = detect(engine, tenant_a)
    assert {r["hold_reason"] for r in out.results} == {"STALE_DATA"} and out.new_anomaly_ids == []


def test_unmatured_conversions_are_held(engine, tenant_a, hist):
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:  # pretend rows were fetched the next day
        c.execute(text("UPDATE campaign_daily_metrics SET fetched_at = (date_local + 1)::timestamptz"))
    v = verdicts(detect(engine, tenant_a))
    assert v[("112", "CPA_INCREASE")] == ("hold", None, "CONVERSION_LAG")
    assert v[("112", "CONVERSION_DROP")] == ("hold", None, "CONVERSION_LAG")
    assert v[("112", "SPEND_SPIKE")] == ("fire", "high", None)  # spend is not lag-sensitive


def test_other_tenant_sees_no_anomalies(engine, tenant_a, tenant_b, hist):
    detect(engine, tenant_a)
    with tenant_tx(engine, tenant_b["id"], ROLE) as c:
        assert c.execute(text("SELECT count(*) FROM anomalies")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM detection_runs")).scalar() == 0


# ---------------------------------------------------------------- API
@pytest.fixture
def client(settings, engine, hist):
    return TestClient(create_app(settings=settings, engine=engine, connector=hist, clock=lambda: NOW))


def h(t, role):
    return {"X-Tenant-Id": str(t["id"]), "X-User-Id": str(t["users"][role])}


def test_api_detect_list_and_get_with_evidence(client, tenant_a):
    acct = tenant_a["accounts"]["kr"]
    r = client.post(f"/api/v1/accounts/{acct}/detect", headers=h(tenant_a, "operator"))
    assert r.status_code == 200 and len(r.json()["new_anomaly_ids"]) == 5
    lst = client.get("/api/v1/anomalies", params={"status": "open"}, headers=h(tenant_a, "viewer")).json()
    assert len(lst) == 5 and lst[0]["severity"] == "high"  # severity-ordered
    one = client.get(f"/api/v1/anomalies/{lst[0]['id']}", headers=h(tenant_a, "viewer")).json()
    ev = one["evidence"]
    assert ev["rule_id"] == one["rule_id"] and ev["window"]["from"] == one["window_from"]
    assert ev["source_row_ids"]["current"] and ev["currency_code"] == "KRW"
    assert one["provider_campaign_id"] in ("112", None)


def test_api_detect_requires_operator(client, tenant_a):
    r = client.post(f"/api/v1/accounts/{tenant_a['accounts']['kr']}/detect", headers=h(tenant_a, "viewer"))
    assert r.status_code == 403


def test_api_anomalies_are_tenant_scoped(client, tenant_a, tenant_b):
    client.post(f"/api/v1/accounts/{tenant_a['accounts']['kr']}/detect", headers=h(tenant_a, "operator"))
    a_id = client.get("/api/v1/anomalies", headers=h(tenant_a, "viewer")).json()[0]["id"]
    assert client.get("/api/v1/anomalies", headers=h(tenant_b, "owner")).json() == []
    assert client.get(f"/api/v1/anomalies/{a_id}", headers=h(tenant_b, "owner")).status_code == 404
    r = client.post(f"/api/v1/accounts/{tenant_a['accounts']['kr']}/detect", headers=h(tenant_b, "operator"))
    assert r.status_code == 404


def test_api_metrics_and_accounts_include_freshness(client, tenant_a):
    acct = tenant_a["accounts"]["kr"]
    m = client.get(f"/api/v1/accounts/{acct}/metrics", params={"from": "2026-11-20", "to": "2026-11-20"},
                   headers=h(tenant_a, "viewer")).json()
    assert m["freshness"]["is_stale"] is False and m["freshness"]["data_through"] == "2026-11-20"
    accts = client.get("/api/v1/accounts", headers=h(tenant_a, "viewer")).json()
    assert accts[0]["freshness"]["sync_health"] == "ok"


def test_api_rejects_unknown_status(client, tenant_a):
    assert client.get("/api/v1/anomalies", params={"status": "bogus"}, headers=h(tenant_a, "viewer")).status_code == 422
