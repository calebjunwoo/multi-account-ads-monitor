from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from ads_monitor.connectors.base import CampaignDailyRow
from ads_monitor.db import tenant_tx
from ads_monitor.errors import AuthExpiredError, DataValidationError, RateLimitedError
from ads_monitor.sync import run_sync

ROLE = "ads_monitor_app"
D1, D7 = date(2026, 11, 1), date(2026, 11, 7)


def sync(engine, connector, tenant, key, f=D1, t=D7, acct="kr"):
    return run_sync(engine, connector, tenant_id=tenant["id"], account_id=tenant["accounts"][acct],
                    date_from=f, date_to=t, idempotency_key=key, app_role=ROLE)


def counts(engine, tenant):
    with tenant_tx(engine, tenant["id"], ROLE) as c:
        return c.execute(text(
            """SELECT count(*) AS n,
                      count(DISTINCT (tenant_id, account_id, campaign_id, date_local)) AS distinct_keys,
                      coalesce(sum(cost_micros), 0) AS cost
               FROM campaign_daily_metrics""")).one()


def test_first_sync_inserts_all_rows(engine, connector, tenant_a):
    r = sync(engine, connector, tenant_a, "run-1")
    assert (r.status, r.rows_fetched, r.rows_inserted, r.rows_updated) == ("succeeded", 14, 14, 0)
    n, distinct, cost = counts(engine, tenant_a)
    assert n == distinct == 14
    assert cost == 7 * (52_000_000_000 + 31_500_000_000)
    # manager context was used for the read, target customer kept separate
    assert ("fetch_campaign_daily_metrics", "1234567890") in connector.read_calls


def test_same_idempotency_key_does_not_refetch_or_write(engine, connector, tenant_a):
    first = sync(engine, connector, tenant_a, "run-1")
    calls_before = len(connector.read_calls)
    again = sync(engine, connector, tenant_a, "run-1")
    assert again.reused and again.run_id == first.run_id and again.status == "succeeded"
    assert len(connector.read_calls) == calls_before  # no API call
    assert counts(engine, tenant_a)[0] == 14


def test_resync_same_window_new_key_creates_zero_duplicates(engine, connector, tenant_a):
    sync(engine, connector, tenant_a, "run-1")
    r2 = sync(engine, connector, tenant_a, "run-2")
    r3 = sync(engine, connector, tenant_a, "run-3", f=date(2026, 11, 3), t=D7)  # overlapping
    assert (r2.rows_inserted, r2.rows_updated, r2.rows_unchanged) == (0, 0, 14)
    assert (r3.rows_inserted, r3.rows_updated, r3.rows_unchanged) == (0, 0, 10)
    n, distinct, _ = counts(engine, tenant_a)
    assert n == distinct == 14  # duplicate rows: 0


def test_restated_conversions_update_in_place_with_revision(engine, connector, tenant_a):
    sync(engine, connector, tenant_a, "run-1")
    connector.restate("1234567890", "112", date(2026, 11, 3), conversions=Decimal("2"),
                      conversions_value=Decimal("150000"))
    r = sync(engine, connector, tenant_a, "run-2")
    assert (r.rows_inserted, r.rows_updated, r.rows_unchanged) == (0, 1, 13)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        row = c.execute(text(
            """SELECT k.conversions, k.revision, k.cpa_micros FROM campaign_daily_kpis k
               JOIN campaigns cp ON cp.id = k.campaign_id
               WHERE cp.provider_campaign_id = '112' AND k.date_local = '2026-11-03'""")).one()
    assert row.conversions == Decimal("2") and row.revision == 2
    assert row.cpa_micros == 15_750_000_000
    assert counts(engine, tenant_a)[0] == 14


def test_rate_limit_is_recorded_and_retry_with_same_key_succeeds(engine, connector, tenant_a):
    connector.fail_next(RateLimitedError("429 RESOURCE_EXHAUSTED"))
    r1 = sync(engine, connector, tenant_a, "run-1")
    assert (r1.status, r1.error_code) == ("failed", "RATE_LIMITED")
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        st = c.execute(text("SELECT status, retryable, attempt FROM sync_runs")).one()
        assert tuple(st) == ("failed", True, 1)
        assert c.execute(text("SELECT count(*) FROM campaign_daily_metrics")).scalar() == 0
    r2 = sync(engine, connector, tenant_a, "run-1")
    assert (r2.status, r2.attempt, r2.run_id, r2.rows_inserted) == ("succeeded", 2, r1.run_id, 14)


def test_auth_expiry_is_non_retryable_and_writes_nothing(engine, connector, tenant_a):
    connector.fail_next(AuthExpiredError("invalid_grant"))
    r = sync(engine, connector, tenant_a, "run-1")
    assert (r.status, r.error_code) == ("failed", "AUTH_EXPIRED")
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert c.execute(text("SELECT retryable FROM sync_runs")).scalar() is False
        assert c.execute(text("SELECT count(*) FROM campaign_daily_metrics")).scalar() == 0


@pytest.mark.parametrize("bad", [
    dict(currency_code="USD"),                 # currency mismatch with account
    dict(customer_id="9999999999"),            # row from another customer
    dict(date=date(2026, 12, 1)),              # outside requested window
    dict(cost_micros=-1),                      # negative cost
    dict(cost_micros=1.5),                     # float cost (must be int micros)
])
def test_invalid_batch_is_rejected_atomically(engine, connector, tenant_a, bad):
    good = connector.accounts["1234567890"].rows[("111", D1)]
    from dataclasses import replace
    connector.accounts["1234567890"].rows[("999", D1)] = replace(good, campaign_id="999", **bad)
    r = sync(engine, connector, tenant_a, "run-1")
    assert (r.status, r.error_code) == ("failed", "DATA_VALIDATION")
    assert counts(engine, tenant_a)[0] == 0


def test_duplicate_rows_inside_one_batch_are_rejected(engine, connector, tenant_a, monkeypatch):
    orig = connector.fetch_campaign_daily_metrics
    monkeypatch.setattr(connector, "fetch_campaign_daily_metrics",
                        lambda *a: (rows := orig(*a)) + rows[:1])
    r = sync(engine, connector, tenant_a, "run-1")
    assert r.error_code == "DATA_VALIDATION"
    assert counts(engine, tenant_a)[0] == 0


def test_idempotency_key_cannot_be_reused_for_a_different_window(engine, connector, tenant_a):
    sync(engine, connector, tenant_a, "run-1")
    with pytest.raises(DataValidationError):
        sync(engine, connector, tenant_a, "run-1", f=date(2026, 11, 2))


def test_wrong_manager_context_fails_cleanly(engine, connector, tenant_a):
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE ad_accounts SET manager_customer_id = '5555555555'"))
    r = sync(engine, connector, tenant_a, "run-1")
    assert (r.status, r.error_code) == ("failed", "CONNECTOR_ERROR")


def test_sync_success_and_failure_are_audited(engine, connector, tenant_a):
    from ads_monitor.audit import verify_chain
    connector.fail_next(RateLimitedError("429"))
    sync(engine, connector, tenant_a, "run-1")
    sync(engine, connector, tenant_a, "run-1")
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        types = c.execute(text("SELECT event_type FROM audit_events ORDER BY seq")).scalars().all()
        assert types == ["sync.failed", "sync.succeeded"]
        assert verify_chain(c, tenant_a["id"])


def test_campaign_daily_row_has_no_float_cost():
    row = CampaignDailyRow("1234567890", "1", D1, 1, 1, 1, Decimal(0), Decimal(0), "KRW")
    assert isinstance(row.cost_micros, int)
