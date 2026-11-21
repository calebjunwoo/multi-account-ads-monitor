"""Tenant/account isolation: enforced by RLS *and* by explicit filters."""
import uuid
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from mosaic_cp import repository
from mosaic_cp.db import tenant_tx
from mosaic_cp.errors import TenantScopeError
from mosaic_cp.sync import run_sync

ROLE = "mosaic_app"
TABLES = ["ad_accounts", "campaigns", "campaign_daily_metrics", "sync_runs", "memberships",
          "audit_events", "tenants"]


def _sync(engine, connector, tenant, acct, key="k1"):
    return run_sync(engine, connector, tenant_id=tenant["id"], account_id=tenant["accounts"][acct],
                    date_from=date(2026, 11, 1), date_to=date(2026, 11, 7),
                    idempotency_key=key, app_role=ROLE)


@pytest.fixture
def synced(engine, connector, tenant_a, tenant_b):
    assert _sync(engine, connector, tenant_a, "kr").status == "succeeded"
    assert _sync(engine, connector, tenant_b, "us").status == "succeeded"
    return tenant_a, tenant_b


@pytest.mark.parametrize("table", TABLES)
def test_rls_hides_other_tenants_rows_even_without_where_clause(engine, synced, table):
    a, b = synced
    col = "id" if table == "tenants" else "tenant_id"
    for me, other in ((a, b), (b, a)):
        with tenant_tx(engine, me["id"], ROLE) as c:
            seen = set(c.execute(text(f"SELECT DISTINCT {col} FROM {table}")).scalars())
        assert seen == {me["id"]}, table


@pytest.mark.parametrize("table", TABLES)
def test_no_tenant_context_means_no_rows(engine, synced, table):
    with engine.begin() as c:
        c.execute(text(f'SET LOCAL ROLE "{ROLE}"'))
        assert c.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0


def test_cannot_insert_rows_for_another_tenant(engine, synced):
    a, b = synced
    with pytest.raises(ProgrammingError, match="row-level security"):
        with tenant_tx(engine, a["id"], ROLE) as c:
            c.execute(text("""INSERT INTO ad_accounts (tenant_id, provider_customer_id, currency_code, timezone)
                              VALUES (:t, '5555555555', 'KRW', 'Asia/Seoul')"""), {"t": b["id"]})


def test_cannot_update_other_tenants_rows(engine, synced):
    a, b = synced
    with tenant_tx(engine, a["id"], ROLE) as c:
        n = c.execute(text("UPDATE campaign_daily_metrics SET cost_micros = 0 WHERE tenant_id = :t"),
                      {"t": b["id"]}).rowcount
    assert n == 0
    with tenant_tx(engine, b["id"], ROLE) as c:
        assert c.execute(text("SELECT min(cost_micros) FROM campaign_daily_metrics")).scalar() > 0


def test_composite_fk_blocks_cross_tenant_campaign_reference(engine, synced):
    """Even the owner (RLS bypass) cannot attach tenant A metrics to tenant B's campaign."""
    a, b = synced
    with engine.connect() as c:
        b_campaign = c.execute(text("SELECT id FROM campaigns WHERE tenant_id = :t LIMIT 1"),
                               {"t": b["id"]}).scalar()
        a_run = c.execute(text("SELECT id FROM sync_runs WHERE tenant_id = :t"), {"t": a["id"]}).scalar()
    with pytest.raises(IntegrityError, match="foreign key"):
        with engine.begin() as c:
            c.execute(text(
                """INSERT INTO campaign_daily_metrics (tenant_id, account_id, campaign_id, date_local,
                       currency_code, cost_micros, impressions, clicks, conversions, conversion_value,
                       source, source_version, payload_hash, first_sync_run_id, last_sync_run_id, fetched_at)
                   VALUES (:t, :acct, :camp, '2026-11-01', 'KRW', 1, 1, 1, 0, 0, 'x', 'x', 'h', :run, :run, now())"""),
                {"t": a["id"], "acct": a["accounts"]["kr"], "camp": b_campaign, "run": a_run})


def test_sync_refuses_account_of_another_tenant(engine, connector, tenant_a, tenant_b):
    with pytest.raises(TenantScopeError):
        run_sync(engine, connector, tenant_id=tenant_b["id"], account_id=tenant_a["accounts"]["kr"],
                 date_from=date(2026, 11, 1), date_to=date(2026, 11, 7),
                 idempotency_key="x", app_role=ROLE)
    assert connector.read_calls == []  # refused before any API call


def test_same_google_customer_in_two_tenants_stays_separate(engine, connector, tenant_a, tenant_b):
    with tenant_tx(engine, tenant_b["id"], ROLE) as c:
        dup = repository.create_account(c, tenant_b["id"], customer_id="1234567890",
                                        manager_customer_id="1112223333",
                                        currency_code="KRW", timezone="Asia/Seoul")
    tenant_b["accounts"]["kr"] = dup
    _sync(engine, connector, tenant_a, "kr")
    _sync(engine, connector, tenant_b, "kr")
    connector.restate("1234567890", "111", date(2026, 11, 1), cost_micros=1)
    _sync(engine, connector, tenant_b, "kr", key="k2")  # only B re-syncs
    for t, expected in ((tenant_a, 52_000_000_000), (tenant_b, 1)):
        with tenant_tx(engine, t["id"], ROLE) as c:
            v = c.execute(text("""SELECT m.cost_micros FROM campaign_daily_metrics m
                                  JOIN campaigns cp ON cp.id = m.campaign_id
                                  WHERE cp.provider_campaign_id = '111' AND m.date_local = '2026-11-01'
                                    AND m.account_id = :a"""), {"a": t["accounts"]["kr"]}).scalar()
        assert v == expected


def test_repository_returns_nothing_for_foreign_account_id(engine, synced):
    a, b = synced
    with tenant_tx(engine, a["id"], ROLE) as c:
        assert repository.get_account(c, a["id"], b["accounts"]["us"]) is None
        assert repository.get_metrics(c, a["id"], b["accounts"]["us"],
                                      date(2026, 11, 1), date(2026, 11, 7)) == []


def test_tenant_id_must_be_a_uuid(engine):
    with pytest.raises(ValueError):
        with tenant_tx(engine, "' OR 1=1 --", ROLE):
            pass
