from datetime import date
from decimal import Decimal

from ads_monitor.connectors.base import RequestContext
from ads_monitor.db import tenant_tx
from ads_monitor.reconcile import REAL_DATA_PENDING, build_report, render_markdown
from ads_monitor.sync import run_sync

ROLE = "ads_monitor_app"
D1, D7 = date(2026, 11, 1), date(2026, 11, 7)
CTX = RequestContext("1234567890", "1112223333")


def _report(engine, connector, tenant, **kw):
    with tenant_tx(engine, tenant["id"], ROLE) as c:
        return build_report(c, tenant["id"], tenant["accounts"]["kr"],
                            connector.fetch_campaign_daily_metrics(CTX, D1, D7),
                            date_from=D1, date_to=D7, reference_source="mock_google_ads", **kw)


def _sync(engine, connector, tenant):
    run_sync(engine, connector, tenant_id=tenant["id"], account_id=tenant["accounts"]["kr"],
             date_from=D1, date_to=D7, idempotency_key="k", app_role=ROLE)


def test_thirty_samples_all_match_after_clean_sync(engine, connector, tenant_a):
    _sync(engine, connector, tenant_a)
    rep = _report(engine, connector, tenant_a)
    assert len(rep.samples) == 30 and rep.counts()["MATCH"] == 30
    assert all(s.stored_row_id for s in rep.samples)
    assert rep.real_data_verified is False


def test_sampling_is_deterministic(engine, connector, tenant_a):
    _sync(engine, connector, tenant_a)
    a = [(s.campaign_id, s.date, s.metric) for s in _report(engine, connector, tenant_a).samples]
    b = [(s.campaign_id, s.date, s.metric) for s in _report(engine, connector, tenant_a).samples]
    assert a == b


def test_differences_are_classified(engine, connector, tenant_a):
    _sync(engine, connector, tenant_a)
    connector.restate("1234567890", "112", date(2026, 11, 5), conversions=Decimal("9"))
    connector.restate("1234567890", "111", date(2026, 11, 6), cost_micros=1)
    from ads_monitor.connectors.base import CampaignDailyRow
    connector.put_row(CampaignDailyRow("1234567890", "113", D1, 1, 1, 1, Decimal(0), Decimal(0), "KRW"))
    rep = _report(engine, connector, tenant_a, sample_size=1000)  # all 70 stored values
    by = {(s.campaign_id, s.date, s.metric): s.category for s in rep.samples}
    assert by[("112", date(2026, 11, 5), "conversions")] == "ATTRIBUTION_RESTATEMENT"
    assert by[("111", date(2026, 11, 6), "cost_micros")] == "UNEXPLAINED"
    assert rep.missing_in_db == [("113", D1)]
    assert rep.counts()["MATCH"] == 68


def test_markdown_states_real_data_not_verified(engine, connector, tenant_a):
    _sync(engine, connector, tenant_a)
    md = render_markdown(_report(engine, connector, tenant_a))
    assert REAL_DATA_PENDING in md and "**no**" in md
    assert "Asia/Seoul" in md and "micros" in md
