from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text

from ads_monitor.db import tenant_tx
from ads_monitor.errors import AuthExpiredError, RateLimitedError, TransientUpstreamError
from ads_monitor.freshness import freshness
from ads_monitor.scheduler import (
    backoff,
    latest_due_slot,
    plan_jobs,
    run_due_jobs,
    run_scheduler_once,
)

ROLE = "ads_monitor_app"
# 2026-11-08 00:00 UTC = 09:00 in Seoul (slot @06 due) = 16:00 on 11-07 in Los Angeles
NOW = datetime(2026, 11, 8, 0, 0, tzinfo=UTC)


def once(engine, connector, now=NOW):
    return run_scheduler_once(engine, connector, app_role=ROLE, lookback_days=14, now_utc=now)


def job(engine, tenant):
    with tenant_tx(engine, tenant["id"], ROLE) as c:
        return c.execute(text("SELECT * FROM sync_jobs ORDER BY created_at DESC LIMIT 1")).mappings().first()


def account(engine, tenant, key="kr"):
    with tenant_tx(engine, tenant["id"], ROLE) as c:
        return c.execute(text("SELECT * FROM ad_accounts WHERE id = :a"),
                         {"a": tenant["accounts"][key]}).mappings().one()


@pytest.mark.parametrize("now,tz,expected", [
    (datetime(2026, 11, 7, 20, 0, tzinfo=UTC), "Asia/Seoul", None),               # 05:00 local
    (datetime(2026, 11, 7, 22, 0, tzinfo=UTC), "Asia/Seoul", "2026-11-08@06"),     # 07:00 local
    (datetime(2026, 11, 8, 10, 0, tzinfo=UTC), "Asia/Seoul", "2026-11-08@18"),     # 19:00 local
    (datetime(2026, 11, 8, 10, 0, tzinfo=UTC), "America/Los_Angeles", None),       # 02:00 local
    (datetime(2026, 11, 8, 15, 0, tzinfo=UTC), "America/Los_Angeles", "2026-11-08@06"),
])
def test_due_slot_uses_account_local_clock(now, tz, expected):
    slot = latest_due_slot(tz, [6, 18], now)
    assert (slot[0] if slot else None) == expected


def test_backoff_is_exponential_and_capped():
    assert backoff("RATE_LIMITED", 1) == timedelta(minutes=15)
    assert backoff("RATE_LIMITED", 3) == timedelta(minutes=60)
    assert backoff("UPSTREAM_UNAVAILABLE", 1) == timedelta(minutes=5)
    assert backoff("RATE_LIMITED", 20) == timedelta(hours=6)


def test_planning_is_idempotent_and_uses_lookback_window(engine, tenant_a):
    assert plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW) == 1
    assert plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW) == 0
    j = job(engine, tenant_a)
    assert (j["slot_key"], j["date_from"], j["date_to"]) == ("2026-11-08@06", date(2026, 10, 25), date(2026, 11, 7))


def test_scheduler_runs_each_tenant_once_per_slot(engine, connector, tenant_a, tenant_b):
    r = once(engine, connector)
    # Seoul slot due; LA (16:00 local on 11-07) also has @06 due
    assert (r.planned, r.claimed, r.succeeded) == (2, 2, 2)
    again = once(engine, connector)
    assert (again.planned, again.claimed) == (0, 0)
    assert account(engine, tenant_a)["sync_health"] == "ok"
    with tenant_tx(engine, tenant_b["id"], ROLE) as c:  # LA job still only sees its own rows
        assert c.execute(text("SELECT count(*) FROM sync_jobs")).scalar() == 1


def test_rate_limit_schedules_backoff_then_succeeds(engine, connector, tenant_a):
    connector.fail_next(RateLimitedError("429"))
    r = once(engine, connector)
    assert r.retry_scheduled == 1
    j = job(engine, tenant_a)
    assert j["status"] == "pending" and j["next_attempt_at"] == NOW + timedelta(minutes=15)
    assert account(engine, tenant_a)["sync_health"] == "rate_limited"
    assert once(engine, connector, NOW + timedelta(minutes=10)).claimed == 0  # not yet due
    r2 = once(engine, connector, NOW + timedelta(minutes=16))
    assert r2.succeeded == 1
    j = job(engine, tenant_a)
    assert (j["status"], j["attempts"]) == ("succeeded", 2)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        run = c.execute(text("SELECT attempt, status FROM sync_runs WHERE id = :r"), {"r": j["sync_run_id"]}).one()
    assert tuple(run) == (2, "succeeded")  # same sync_run, retried
    assert account(engine, tenant_a)["sync_health"] == "ok"


def test_auth_expiry_fails_job_and_stops_planning(engine, connector, tenant_a):
    connector.fail_next(AuthExpiredError("invalid_grant"))
    r = once(engine, connector)
    assert r.failed == 1 and job(engine, tenant_a)["status"] == "failed"
    a = account(engine, tenant_a)
    assert (a["sync_health"], a["last_error_code"]) == ("auth_expired", "AUTH_EXPIRED")
    later = once(engine, connector, NOW + timedelta(hours=10))  # @18 slot due, but auth expired
    assert later.planned == 0 and later.claimed == 0


def test_job_goes_dead_after_max_attempts(engine, connector, tenant_a):
    plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE sync_jobs SET max_attempts = 2"))
    connector.fail_next(TransientUpstreamError("503"), TransientUpstreamError("503"))
    run_due_jobs(engine, connector, tenant_a["id"], app_role=ROLE, now_utc=NOW)
    r = run_due_jobs(engine, connector, tenant_a["id"], app_role=ROLE, now_utc=NOW + timedelta(minutes=6))
    assert r.dead == 1 and job(engine, tenant_a)["status"] == "dead"
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert "sync_job.dead" in c.execute(text("SELECT event_type FROM audit_events")).scalars().all()


def test_crashed_worker_job_is_reclaimed(engine, connector, tenant_a):
    plan_jobs(engine, tenant_a["id"], app_role=ROLE, lookback_days=14, now_utc=NOW)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE sync_jobs SET status = 'running', locked_by = 'dead-worker', locked_at = :t"),
                  {"t": NOW - timedelta(hours=2)})
    r = run_due_jobs(engine, connector, tenant_a["id"], app_role=ROLE, now_utc=NOW)
    assert r.succeeded == 1


def test_freshness_flags_stale_data(engine, connector, tenant_a):
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        f = freshness(c, tenant_a["id"], tenant_a["accounts"]["kr"], NOW)
    assert f["is_stale"] and set(f["stale_reasons"]) == {"NEVER_SYNCED", "DATA_BEHIND"}
    once(engine, connector)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE ad_accounts SET last_success_at = :t"), {"t": NOW})
        f = freshness(c, tenant_a["id"], tenant_a["accounts"]["kr"], NOW)
        assert not f["is_stale"] and f["data_through"] == date(2026, 11, 7)
        later = freshness(c, tenant_a["id"], tenant_a["accounts"]["kr"], NOW + timedelta(days=3))
        assert set(later["stale_reasons"]) == {"SYNC_TOO_OLD", "DATA_BEHIND"}
        c.execute(text("UPDATE ad_accounts SET sync_health = 'auth_expired'"))
        assert "AUTH_EXPIRED" in freshness(c, tenant_a["id"], tenant_a["accounts"]["kr"], NOW)["stale_reasons"]


def test_due_tenants_function_returns_ids_only_and_needs_grant(engine, tenant_a, tenant_b):
    from ads_monitor.scheduler import due_tenants
    assert set(due_tenants(engine, ROLE)) == {tenant_a["id"], tenant_b["id"]}
    with engine.connect() as c:
        grantees = set(c.execute(text(
            """SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END
               FROM pg_proc p, aclexplode(p.proacl) a
               WHERE p.proname = 'adsmon_due_tenants' AND p.pronamespace = 'mcp_test'::regnamespace
                 AND a.privilege_type = 'EXECUTE'""")).scalars())
    assert "ads_monitor_app" in grantees and "PUBLIC" not in grantees
