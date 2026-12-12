
import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from conftest import SCHEMA, alembic_cfg, drop_schema

TENANT_TABLES = ["tenants", "memberships", "ad_accounts", "connections", "sync_runs", "campaigns",
                 "campaign_daily_metrics", "anomalies", "proposals", "approvals",
                 "execution_requests", "audit_events"]


def test_every_tenant_table_has_forced_rls_and_not_null_tenant_id(engine):
    with engine.connect() as c:
        rows = {r.relname: r for r in c.execute(text(
            """SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class
               WHERE relnamespace = CAST(:s AS regnamespace) AND relkind = 'r'"""), {"s": SCHEMA})}
        for t in TENANT_TABLES:
            assert rows[t].relrowsecurity and rows[t].relforcerowsecurity, t
            if t != "tenants":
                nullable = c.execute(text(
                    """SELECT is_nullable FROM information_schema.columns
                       WHERE table_schema = :s AND table_name = :t AND column_name = 'tenant_id'"""),
                    {"s": SCHEMA, "t": t}).scalar()
                assert nullable == "NO", t


def test_money_columns_are_integer_micros(engine):
    with engine.connect() as c:
        typ = c.execute(text(
            """SELECT data_type FROM information_schema.columns
               WHERE table_schema = :s AND table_name = 'campaign_daily_metrics'
                 AND column_name = 'cost_micros'"""), {"s": SCHEMA}).scalar()
    assert typ == "bigint"


@pytest.mark.parametrize("cid,cur,tz", [
    ("123-456-7890", "KRW", "Asia/Seoul"),   # dashes must be normalized before storage
    ("1234567890", "krw", "Asia/Seoul"),     # currency must be upper ISO code
    ("1234567890", "KRW", "Asia/Seoul; x"),  # timezone shape
])
def test_account_constraints(engine, tenant_a, cid, cur, tz):
    with pytest.raises(IntegrityError):
        with engine.begin() as c:
            c.execute(text("""INSERT INTO ad_accounts (tenant_id, provider_customer_id, currency_code, timezone)
                              VALUES (:t, :cid, :cur, :tz)"""),
                      {"t": tenant_a["id"], "cid": cid, "cur": cur, "tz": tz})


@pytest.mark.parametrize("ref,ok", [
    ("gcp-sm://projects/p/secrets/google-ads-refresh", True),
    ("env://ADS_MONITOR_GOOGLE_ADS_REFRESH_TOKEN", True),
    ("1//0gAbCdEf-raw-refresh-token", False),   # raw token body
    ("ya29.a0AfH6SMB-access-token", False),
])
def test_connections_store_only_secret_references(engine, tenant_a, ref, ok):
    stmt = text("INSERT INTO connections (tenant_id, secret_ref) VALUES (:t, :r)")
    if ok:
        with engine.begin() as c:
            c.execute(stmt, {"t": tenant_a["id"], "r": ref})
    else:
        with pytest.raises(IntegrityError):
            with engine.begin() as c:
                c.execute(stmt, {"t": tenant_a["id"], "r": ref})


def test_kpi_view_cpa_is_null_for_zero_conversions(engine, connector, tenant_a):
    from datetime import date

    from ads_monitor.sync import run_sync
    run_sync(engine, connector, tenant_id=tenant_a["id"], account_id=tenant_a["accounts"]["kr"],
             date_from=date(2026, 11, 1), date_to=date(2026, 11, 7), idempotency_key="k",
             app_role="ads_monitor_app")
    with engine.connect() as c:
        rows = c.execute(text("""SELECT conversions, cpa_micros FROM campaign_daily_kpis""")).all()
    zero = [r for r in rows if r.conversions == 0]
    assert len(zero) == 1 and zero[0].cpa_micros is None
    assert all(r.cpa_micros is not None and r.cpa_micros > 0 for r in rows if r.conversions > 0)


def test_audit_events_are_append_only(engine, tenant_a):
    from ads_monitor.audit import append_event
    from ads_monitor.db import tenant_tx
    with tenant_tx(engine, tenant_a["id"], "ads_monitor_app") as c:
        append_event(c, tenant_id=tenant_a["id"], actor_type="user", actor_id="u",
                     event_type="test", resource_type="x")
    for stmt in ("UPDATE audit_events SET actor_id = 'evil'", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as c:  # owner: blocked by trigger
                c.execute(text(stmt))
    with pytest.raises(DBAPIError, match="permission denied"):
        with tenant_tx(engine, tenant_a["id"], "ads_monitor_app") as c:  # app role: no grant
            c.execute(text("UPDATE audit_events SET actor_id = 'evil'"))


def test_audit_chain_detects_tampering(engine, tenant_a):
    from ads_monitor.audit import append_event, verify_chain
    from ads_monitor.db import tenant_tx
    with tenant_tx(engine, tenant_a["id"], "ads_monitor_app") as c:
        for i in range(3):
            append_event(c, tenant_id=tenant_a["id"], actor_type="system", actor_id="t",
                         event_type=f"e{i}", resource_type="x", payload={"i": i})
        assert verify_chain(c, tenant_a["id"])
    with engine.begin() as c:  # simulate tampering by someone who disabled the trigger
        c.execute(text("ALTER TABLE audit_events DISABLE TRIGGER audit_events_append_only"))
        c.execute(text("UPDATE audit_events SET payload = '{\"i\": 99}' WHERE event_type = 'e1'"))
        c.execute(text("ALTER TABLE audit_events ENABLE TRIGGER audit_events_append_only"))
    with tenant_tx(engine, tenant_a["id"], "ads_monitor_app") as c:
        assert not verify_chain(c, tenant_a["id"])


def test_migration_downgrade_and_upgrade_roundtrip():
    schema = "mcp_test_roundtrip"
    drop_schema(schema)
    try:
        cfg = alembic_cfg(schema)
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    finally:
        drop_schema(schema)
