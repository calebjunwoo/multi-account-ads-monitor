"""Regression tests for W2/W3 worker ownership, data coverage, zero-cost comparisons and budget-rate edge cases."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from alembic import command
from sqlalchemy import create_engine, text

from ads_monitor.db import tenant_tx
from ads_monitor.detection.rules import Context, DayPoint, Series, budget_depletion_risk, cpa_increase
from ads_monitor.errors import AuthExpiredError, RateLimitedError
from ads_monitor.freshness import freshness
from ads_monitor.scheduler import plan_jobs, run_due_jobs
from ads_monitor.sync import run_sync
from conftest import DB_URL, alembic_cfg, drop_schema

ROLE = "ads_monitor_app"
NOW = datetime(2026, 11, 8, 0, 0, tzinfo=UTC)
AS_OF = date(2026, 11, 21)
M = 1_000_000


def _job(engine, tenant):
    with tenant_tx(engine, tenant["id"], ROLE) as c:
        return c.execute(text("SELECT * FROM sync_jobs")).mappings().one()


# 1. ownership -------------------------------------------------------------
def test_reclaimed_job_is_not_overwritten_by_the_old_worker(engine, connector, tenant_a, monkeypatch):
    plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW)
    orig = connector.fetch_campaign_daily_metrics

    def slow_fetch(*a):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:  # another worker reclaims meanwhile
            c.execute(text("UPDATE sync_jobs SET locked_by = 'w2', attempts = attempts + 1"))
        return orig(*a)

    monkeypatch.setattr(connector, "fetch_campaign_daily_metrics", slow_fetch)
    r = run_due_jobs(engine, connector, tenant_a["id"], app_role=ROLE, now_utc=NOW, worker_id="w1")
    assert r.superseded == 1 and r.succeeded == 0
    j = _job(engine, tenant_a)
    assert (j["status"], j["locked_by"]) == ("running", "w2")


def test_superseded_sync_attempt_does_not_touch_account_health(engine, connector, tenant_a, monkeypatch):
    def fetch(*a):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:  # a newer attempt took the run over
            c.execute(text("UPDATE sync_runs SET attempt = attempt + 1"))
        raise AuthExpiredError("invalid_grant")

    monkeypatch.setattr(connector, "fetch_campaign_daily_metrics", fetch)
    r = run_sync(engine, connector, tenant_id=tenant_a["id"], account_id=tenant_a["accounts"]["kr"],
                 date_from=date(2026, 11, 1), date_to=date(2026, 11, 7), idempotency_key="k", app_role=ROLE)
    assert r.status == "superseded"
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert c.execute(text("SELECT sync_health FROM ad_accounts")).scalar() == "unknown"
        assert c.execute(text("SELECT status FROM sync_runs")).scalar() == "running"


# 2. coverage ----------------------------------------------------------------
def test_zero_activity_yesterday_is_not_data_behind(engine, connector, tenant_a):
    # mock has rows for 11-01..11-07 only; sync through 11-09 succeeds with no rows for 11-08/09
    run_sync(engine, connector, tenant_id=tenant_a["id"], account_id=tenant_a["accounts"]["kr"],
             date_from=date(2026, 11, 1), date_to=date(2026, 11, 9), idempotency_key="k", app_role=ROLE)
    now = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)  # Seoul 11-10 09:00
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE ad_accounts SET last_success_at = :t"), {"t": now})
        f = freshness(c, tenant_a["id"], tenant_a["accounts"]["kr"], now)
    assert f["data_through"] == date(2026, 11, 9) and not f["is_stale"]


def _pts(start, end, cost, conv):
    out, d = {}, start
    while d <= end:
        out[d] = DayPoint(d, cost * M, Decimal(conv), 10, (f"r{d}",), AS_OF)
        d += timedelta(days=1)
    return out


def test_gap_in_sync_coverage_holds_instead_of_counting_zero():
    pts = {**_pts(date(2026, 10, 14), date(2026, 11, 17), 100, 1)}
    covered = ((date(2026, 10, 14), date(2026, 10, 31)), (date(2026, 11, 5), date(2026, 11, 20)))
    s = Series(pts, date(2026, 11, 20), "KRW", "Asia/Seoul", "111", None, covered)
    r = cpa_increase(s, Context(as_of=AS_OF))
    assert (r.decision, r.hold_reason) == ("hold", "MISSING_DATA")


# 3. zero baseline cost ------------------------------------------------------
def test_zero_baseline_cost_holds_instead_of_dividing_by_zero():
    pts = {**_pts(date(2026, 10, 14), date(2026, 11, 10), 0, 1), **_pts(date(2026, 11, 11), date(2026, 11, 17), 100, 1)}
    s = Series(pts, date(2026, 11, 20), "KRW", "Asia/Seoul", "111")
    r = cpa_increase(s, Context(as_of=AS_OF))
    assert (r.decision, r.hold_reason) == ("hold", "INSUFFICIENT_SAMPLE")


# 4. migration with duplicate account-level anomalies ---------------------------
def test_0002_migration_dedupes_account_level_anomalies():
    schema = "mcp_test_dedupe"
    drop_schema(schema)
    try:
        cfg = alembic_cfg(schema)
        command.upgrade(cfg, "0001")
        eng = create_engine(DB_URL, connect_args={"options": f"-csearch_path={schema}"})
        with eng.begin() as c:
            t = c.execute(text("INSERT INTO tenants (name) VALUES ('t') RETURNING id")).scalar()
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(t)})
            a = c.execute(text("""INSERT INTO ad_accounts (tenant_id, provider_customer_id, currency_code, timezone)
                                  VALUES (:t, '1234567890', 'KRW', 'Asia/Seoul') RETURNING id"""), {"t": t}).scalar()
            for _ in range(3):
                c.execute(text("""INSERT INTO anomalies (tenant_id, account_id, rule_id, rule_version, window_from,
                                      window_to, severity, evidence_json)
                                  VALUES (:t, :a, 'SPEND_SPIKE', '1', '2026-11-20', '2026-11-20', 'high', '{}')"""),
                          {"t": t, "a": a})
        command.upgrade(cfg, "head")
        with eng.connect() as c:
            assert c.execute(text("SELECT count(*) FROM anomalies")).scalar() == 1
        eng.dispose()
    finally:
        drop_schema(schema)


# 5. paused account -----------------------------------------------------------
def test_pending_job_of_paused_account_is_not_run(engine, connector, tenant_a):
    plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE ad_accounts SET status = 'paused'"))
    r = run_due_jobs(engine, connector, tenant_a["id"], app_role=ROLE, now_utc=NOW)
    assert r.claimed == 0 and connector.read_calls == []


# 6. immature baseline -------------------------------------------------------
def test_immature_conversions_in_baseline_hold():
    pts = {**_pts(date(2026, 10, 14), date(2026, 11, 17), 100, 1)}
    d = date(2026, 10, 20)
    pts[d] = DayPoint(d, 100 * M, Decimal(1), 10, ("x",), d + timedelta(days=1))  # fetched next day
    s = Series(pts, date(2026, 11, 20), "KRW", "Asia/Seoul", "111")
    r = cpa_increase(s, Context(as_of=AS_OF))
    assert (r.decision, r.hold_reason) == ("hold", "CONVERSION_LAG")
    assert r.evidence["immature_days"] == ["2026-10-20"]


# 7. backoff measured from when the failure happened --------------------------
def test_backoff_counts_from_failure_time(engine, connector, tenant_a):
    plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW)
    connector.fail_next(RateLimitedError("429"))
    ticks = iter([NOW, NOW + timedelta(minutes=20), NOW + timedelta(minutes=20)])
    run_due_jobs(engine, connector, tenant_a["id"], app_role=ROLE, clock=lambda: next(ticks), limit=1)
    j = _job(engine, tenant_a)
    assert j["next_attempt_at"] == NOW + timedelta(minutes=20 + 15)


# 8. budget threshold compares exact values -----------------------------------
def test_budget_threshold_is_not_reached_by_rounding():
    budget = 100_000 * M
    pts = {d: DayPoint(d, 94_999_990_000, Decimal(1), 10, (str(d),), AS_OF)
           for d in (date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20))}
    s = Series(pts, date(2026, 11, 20), "KRW", "Asia/Seoul", "111", budget)
    r = budget_depletion_risk(s, Context(as_of=AS_OF))
    assert r.decision == "no_fire"
    assert r.evidence["values"]["days"][0]["utilization"] == "0.9500"  # display only
