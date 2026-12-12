"""Seed a demo tenant into the dev DB (mock data only). Prints the headers to use.

    .venv/bin/python scripts/seed_demo.py
"""
import uuid

from sqlalchemy import text

from ads_monitor import repository
from ads_monitor.config import get_settings
from ads_monitor.db import make_engine, provisioning_tx, tenant_tx

DEMO_TENANT = uuid.UUID("00000000-0000-4000-8000-000000000001")


def main() -> None:
    s = get_settings()
    engine = make_engine(s)
    with provisioning_tx(engine, DEMO_TENANT) as c:
        exists = c.execute(text("SELECT 1 FROM tenants WHERE id = :t"), {"t": DEMO_TENANT}).scalar()
        if not exists:
            repository.create_tenant(c, DEMO_TENANT, "Demo Tenant")
            uid = repository.create_user(c, "demo-operator@example.test", "Demo Operator")
            repository.add_membership(c, DEMO_TENANT, uid, "operator")
        uid = c.execute(text("SELECT user_id FROM memberships WHERE tenant_id = :t"),
                        {"t": DEMO_TENANT}).scalar_one()
    with tenant_tx(engine, DEMO_TENANT, s.db_app_role or None) as c:
        acct = c.execute(text("SELECT id FROM ad_accounts WHERE tenant_id = :t"), {"t": DEMO_TENANT}).scalar()
        if acct is None:
            acct = repository.create_account(c, DEMO_TENANT, customer_id="1234567890",
                                             manager_customer_id="1112223333", currency_code="KRW",
                                             timezone="Asia/Seoul", descriptive_name="Demo KR Store")
    print(f"X-Tenant-Id: {DEMO_TENANT}\nX-User-Id: {uid}\naccount_id: {acct}")


if __name__ == "__main__":
    main()
