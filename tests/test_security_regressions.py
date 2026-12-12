"""Regression tests for security and data-integrity issues found in code review.

Covers header spoofing, RLS bypass, concurrent first calls, stale runs, rounding and overflow.
"""
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from ads_monitor import repository
from ads_monitor.api.main import create_app
from ads_monitor.audit import verify_chain
from ads_monitor.config import Settings
from ads_monitor.db import assert_rls_effective, tenant_tx
from ads_monitor.errors import TenantScopeError
from ads_monitor.sync import run_sync

ROLE = "ads_monitor_app"
D1, D7 = date(2026, 11, 1), date(2026, 11, 7)


def sync(engine, connector, tenant, key, f=D1, t=D7):
    return run_sync(engine, connector, tenant_id=tenant["id"], account_id=tenant["accounts"]["kr"],
                    date_from=f, date_to=t, idempotency_key=key, app_role=ROLE)


def test_header_auth_is_off_by_default(settings, engine, connector, tenant_a):
    app = create_app(settings=settings.model_copy(update={"dev_header_auth": False}),
                     engine=engine, connector=connector)
    r = TestClient(app).get("/api/v1/accounts", headers={
        "X-Tenant-Id": str(tenant_a["id"]), "X-User-Id": str(tenant_a["users"]["owner"])})
    assert r.status_code == 401
    assert Settings().dev_header_auth is False


def test_app_refuses_to_start_when_rls_would_be_bypassed(engine, connector, settings):
    with pytest.raises(RuntimeError, match="bypasses row-level security"):
        assert_rls_effective(engine, None)  # tests connect as a superuser
    with pytest.raises(RuntimeError):
        create_app(settings=settings.model_copy(update={"db_app_role": ""}), engine=engine,
                   connector=connector)
    assert_rls_effective(engine, ROLE)  # the real app role is fine


def test_app_role_cannot_read_users(engine, tenant_a):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("SELECT email FROM users"))


def test_running_run_is_not_duplicated_by_reentrant_call(engine, connector, tenant_a, monkeypatch):
    orig = connector.fetch_campaign_daily_metrics
    inner = {}

    def fetch(*a):
        inner["r"] = sync(engine, connector, tenant_a, "same")  # same key while first is running
        return orig(*a)

    monkeypatch.setattr(connector, "fetch_campaign_daily_metrics", fetch)
    outer = sync(engine, connector, tenant_a, "same")
    assert inner["r"].reused and inner["r"].status == "running" and inner["r"].run_id == outer.run_id
    assert outer.status == "succeeded" and outer.rows_inserted == 14


def test_crashed_running_run_is_reclaimed_after_lease(engine, connector, tenant_a):
    sync(engine, connector, tenant_a, "k")
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:  # simulate a worker that died mid-run
        c.execute(text("""UPDATE sync_runs SET status = 'running', ended_at = NULL,
                          started_at = now() - interval '2 hours'"""))
    r = sync(engine, connector, tenant_a, "k")
    assert (r.status, r.attempt, r.reused) == ("succeeded", 2, False)


def test_unexpected_parser_error_marks_run_failed(engine, connector, tenant_a, monkeypatch):
    def broken(*a):
        raise KeyError("segments")
    monkeypatch.setattr(connector, "fetch_campaign_daily_metrics", broken)
    r = sync(engine, connector, tenant_a, "k")
    assert (r.status, r.error_code) == ("failed", "CONNECTOR_UNEXPECTED")
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert c.execute(text("SELECT status FROM sync_runs")).scalar() == "failed"


def test_older_batch_finishing_last_does_not_overwrite_newer_data(engine, connector, tenant_a, monkeypatch):
    sync(engine, connector, tenant_a, "base")
    orig = connector.fetch_campaign_daily_metrics
    state = {"nested": False}

    def fetch(*a):
        old_rows = orig(*a)  # observation of the OLD values
        if not state["nested"]:
            state["nested"] = True
            connector.restate("1234567890", "111", D1, conversions=Decimal("20"))
            newer = sync(engine, connector, tenant_a, "newer")  # requested later, finishes first
            assert newer.rows_updated == 1
        return old_rows

    monkeypatch.setattr(connector, "fetch_campaign_daily_metrics", fetch)
    older = sync(engine, connector, tenant_a, "older")
    assert older.status == "succeeded" and older.rows_stale == 14 and older.rows_updated == 0
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        conv = c.execute(text("""SELECT m.conversions FROM campaign_daily_metrics m
                                 JOIN campaigns cp ON cp.id = m.campaign_id
                                 WHERE cp.provider_campaign_id = '111' AND m.date_local = :d"""),
                         {"d": D1}).scalar()
    assert conv == Decimal("20")


def test_hash_uses_same_rounding_as_numeric_column(engine, connector, tenant_a):
    connector.restate("1234567890", "111", D1, conversions=Decimal("1.000000"))
    sync(engine, connector, tenant_a, "a", t=D1)
    connector.restate("1234567890", "111", D1, conversions=Decimal("1.0000005"))
    r = sync(engine, connector, tenant_a, "b", t=D1)
    assert r.rows_updated == 1
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert c.execute(text("""SELECT m.conversions FROM campaign_daily_metrics m
                                 JOIN campaigns cp ON cp.id = m.campaign_id
                                 WHERE cp.provider_campaign_id = '111'""")).scalar() == Decimal("1.000001")


def test_cpa_does_not_overflow_bigint(engine, connector, tenant_a):
    connector.restate("1234567890", "111", D1, cost_micros=10**13, conversions=Decimal("0.000001"))
    sync(engine, connector, tenant_a, "k", t=D1)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        rows = repository.get_metrics(c, tenant_a["id"], tenant_a["accounts"]["kr"], D1, D1)
    big = [r for r in rows if r["provider_campaign_id"] == "111"][0]
    assert big["cpa_micros"] == 10**19 and isinstance(big["cpa_micros"], int)


def test_verify_chain_rejects_wrong_tenant_context(engine, tenant_a, tenant_b):
    with pytest.raises(TenantScopeError):
        with tenant_tx(engine, tenant_b["id"], ROLE) as c:
            verify_chain(c, tenant_a["id"])
