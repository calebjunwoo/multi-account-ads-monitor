"""Test harness.

Uses ONLY the `ads_monitor` database, inside a dedicated schema
(`mcp_test`) that is created by the Alembic migration and dropped afterwards.
Queries run as the NOLOGIN, non-superuser role `ads_monitor_app` so RLS is real.
"""
from __future__ import annotations

import argparse
import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from ads_monitor import repository
from ads_monitor.config import Settings
from ads_monitor.connectors.mock_google_ads import sample_connector
from ads_monitor.db import make_engine, provisioning_tx, tenant_tx

ROOT = Path(__file__).resolve().parents[1]
DB_URL = os.environ.get("ADS_MONITOR_TEST_DATABASE_URL", "postgresql+psycopg:///ads_monitor")
SCHEMA = "mcp_test"
APP_ROLE = "ads_monitor_app"

ALL_TABLES = ("analyses, sync_jobs, detection_runs, execution_requests, approvals, proposals, anomalies, "
              "campaign_daily_metrics, "
              "campaigns, sync_runs, connections, ad_accounts, audit_events, memberships, "
              "users, tenants")


def alembic_cfg(schema: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.cmd_opts = argparse.Namespace(x=[f"schema={schema}", f"url={DB_URL}"])
    return cfg


def drop_schema(schema: str) -> None:
    assert schema.startswith("mcp_test"), "tests may only drop their own schemas"
    eng = create_engine(DB_URL)
    with eng.begin() as c:
        c.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    eng.dispose()


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(database_url=DB_URL, db_schema=SCHEMA, db_app_role=APP_ROLE, dev_header_auth=True)


@pytest.fixture(scope="session")
def engine(settings):
    eng = create_engine(DB_URL)
    with eng.begin() as c:
        c.execute(text((ROOT / "scripts" / "bootstrap_local_roles.sql").read_text()))
    eng.dispose()
    drop_schema(SCHEMA)
    command.upgrade(alembic_cfg(SCHEMA), "head")
    e = make_engine(settings)
    yield e
    e.dispose()
    drop_schema(SCHEMA)


@pytest.fixture(autouse=True)
def clean(engine):
    yield
    with engine.begin() as c:  # owner-level; TRUNCATE skips row triggers by design
        c.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))


@pytest.fixture
def connector():
    return sample_connector()


def _tenant(engine, name, users_roles, accounts):
    tid = uuid.uuid4()
    with provisioning_tx(engine, tid) as c:
        repository.create_tenant(c, tid, name)
        users = {}
        for role in users_roles:
            uid = repository.create_user(c, f"{role}-{tid.hex[:8]}@example.test")
            repository.add_membership(c, tid, uid, role)
            users[role] = uid
    accts = {}
    with tenant_tx(engine, tid, APP_ROLE) as c:
        for key, kw in accounts.items():
            accts[key] = repository.create_account(c, tid, **kw)
    return {"id": tid, "users": users, "accounts": accts}


@pytest.fixture
def tenant_a(engine):
    return _tenant(engine, "Tenant A", ["owner", "operator", "reviewer", "viewer"], {
        "kr": dict(customer_id="123-456-7890", manager_customer_id="111-222-3333",
                   currency_code="KRW", timezone="Asia/Seoul", descriptive_name="Demo KR Store"),
    })


@pytest.fixture
def tenant_b(engine):
    return _tenant(engine, "Tenant B", ["owner", "operator"], {
        "us": dict(customer_id="9876543210", currency_code="USD",
                   timezone="America/Los_Angeles", descriptive_name="Demo US Shop"),
    })
