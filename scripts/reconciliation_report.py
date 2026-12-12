"""Generate a reconciliation report for the demo tenant against the MOCK reference.

    .venv/bin/python scripts/reconciliation_report.py [out.md]

Real-data reconciliation needs an approved real account (MCP-002); this script is the
format + code path only.
"""
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import text

from ads_monitor.config import get_settings
from ads_monitor.connectors.base import RequestContext
from ads_monitor.connectors.mock_google_ads import sample_connector
from ads_monitor.db import make_engine, tenant_tx
from ads_monitor.reconcile import build_report, render_markdown
from ads_monitor.sync import run_sync

DEMO_TENANT = "00000000-0000-4000-8000-000000000001"
D1, D7 = date(2026, 11, 1), date(2026, 11, 7)


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/reports/reconciliation-mock-sample.md")
    s = get_settings()
    engine = make_engine(s)
    role = s.db_app_role or None
    conn_mock = sample_connector()
    with tenant_tx(engine, DEMO_TENANT, role) as c:
        acct = c.execute(text("SELECT id, provider_customer_id, manager_customer_id FROM ad_accounts")).one()
    run_sync(engine, conn_mock, tenant_id=DEMO_TENANT, account_id=acct.id, date_from=D1, date_to=D7,
             idempotency_key="reconcile-demo", app_role=role)
    # Simulate what a later report export typically shows: one day's conversions restated.
    conn_mock.restate("1234567890", "112", date(2026, 11, 5), conversions=conn_mock.accounts[
        "1234567890"].rows[("112", date(2026, 11, 5))].conversions + 1)
    ref = conn_mock.fetch_campaign_daily_metrics(
        RequestContext(acct.provider_customer_id, acct.manager_customer_id), D1, D7)
    with tenant_tx(engine, DEMO_TENANT, role) as c:
        rep = build_report(c, DEMO_TENANT, acct.id, ref, date_from=D1, date_to=D7,
                           reference_source="mock_google_ads (sample_connector, 1 restated day)")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(rep), encoding="utf-8")
    print(f"wrote {out}: {rep.counts()}")


if __name__ == "__main__":
    main()
