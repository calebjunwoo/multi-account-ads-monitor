"""Engine + tenant-scoped transactions.

`tenant_tx` is the only way application code should touch tenant data:
it switches to the non-owner app role (so RLS applies) and sets the
transaction-local `app.tenant_id` that every RLS policy reads.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine, text

from ads_monitor.config import Settings

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def make_engine(settings: Settings) -> Engine:
    if not _IDENT.match(settings.db_schema):
        raise ValueError("unsafe schema name")
    return create_engine(
        settings.database_url,
        connect_args={"options": f"-csearch_path={settings.db_schema}"},
        pool_pre_ping=True,
    )


@contextmanager
def tenant_tx(engine: Engine, tenant_id: uuid.UUID | str, app_role: str | None,
              user_id: uuid.UUID | str | None = None) -> Iterator[Connection]:
    """`user_id` (the authenticated caller) is exposed to triggers as `app.user_id`, so the
    database can check that approvals/submissions are recorded under the caller's identity."""
    tid = str(uuid.UUID(str(tenant_id)))  # validates format
    uid = str(uuid.UUID(str(user_id))) if user_id is not None else ""
    with engine.begin() as conn:
        if app_role:
            if not _IDENT.match(app_role):
                raise ValueError("unsafe role name")
            conn.execute(text(f'SET LOCAL ROLE "{app_role}"'))
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)"),
                     {"t": tid, "u": uid})
        yield conn


def assert_rls_effective(engine: Engine, app_role: str | None) -> None:
    """Refuse to serve if queries would run as a role that bypasses RLS."""
    with tenant_tx(engine, uuid.UUID(int=0), app_role) as conn:
        row = conn.execute(text(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")).one()
    if row.rolsuper or row.rolbypassrls:
        raise RuntimeError(
            "effective DB role bypasses row-level security; set ADS_MONITOR_DB_APP_ROLE to a "
            "NOSUPERUSER NOBYPASSRLS role or connect as one"
        )


@contextmanager
def provisioning_tx(engine: Engine, tenant_id: uuid.UUID | str) -> Iterator[Connection]:
    """Owner-level transaction for creating tenants/users (not exposed via API)."""
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)})
        yield conn
