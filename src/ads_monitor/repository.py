"""Tenant-scoped data access. Every query filters by tenant_id explicitly *and*
runs under RLS (defense in depth)."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import Connection, text

from ads_monitor.connectors.google_ads import normalize_customer_id
from ads_monitor.timeutil import validate_timezone


def create_tenant(conn: Connection, tenant_id: uuid.UUID, name: str) -> uuid.UUID:
    conn.execute(text("INSERT INTO tenants (id, name) VALUES (:id, :n)"), {"id": tenant_id, "n": name})
    return tenant_id


def create_user(conn: Connection, email: str, display_name: str | None = None) -> uuid.UUID:
    return conn.execute(
        text("INSERT INTO users (email, display_name) VALUES (:e, :d) RETURNING id"),
        {"e": email.lower(), "d": display_name},
    ).scalar_one()


def add_membership(conn: Connection, tenant_id: uuid.UUID, user_id: uuid.UUID, role: str) -> None:
    conn.execute(
        text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r)"),
        {"t": tenant_id, "u": user_id, "r": role},
    )


def get_role(conn: Connection, tenant_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    return conn.execute(
        text("SELECT role FROM memberships WHERE tenant_id = :t AND user_id = :u"),
        {"t": tenant_id, "u": user_id},
    ).scalar()


def create_account(
    conn: Connection,
    tenant_id: uuid.UUID,
    *,
    customer_id: str,
    currency_code: str,
    timezone: str,
    manager_customer_id: str | None = None,
    descriptive_name: str | None = None,
) -> uuid.UUID:
    return conn.execute(
        text(
            """INSERT INTO ad_accounts (tenant_id, provider_customer_id, manager_customer_id,
                   descriptive_name, currency_code, timezone)
               VALUES (:t, :cid, :mid, :name, :cur, :tz) RETURNING id"""
        ),
        {
            "t": tenant_id,
            "cid": normalize_customer_id(customer_id),
            "mid": normalize_customer_id(manager_customer_id) if manager_customer_id else None,
            "name": descriptive_name,
            "cur": currency_code.upper(),
            "tz": validate_timezone(timezone),
        },
    ).scalar_one()


def get_account(conn: Connection, tenant_id: uuid.UUID, account_id: uuid.UUID) -> dict[str, Any] | None:
    row = conn.execute(
        text("SELECT * FROM ad_accounts WHERE tenant_id = :t AND id = :a"),
        {"t": tenant_id, "a": account_id},
    ).mappings().first()
    return dict(row) if row else None


def list_accounts(conn: Connection, tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            """SELECT a.*, (SELECT max(ended_at) FROM sync_runs s
                            WHERE s.tenant_id = a.tenant_id AND s.account_id = a.id
                              AND s.status = 'succeeded') AS last_synced_at
               FROM ad_accounts a WHERE a.tenant_id = :t ORDER BY a.created_at"""
        ),
        {"t": tenant_id},
    ).mappings()
    return [dict(r) for r in rows]


def get_metrics(
    conn: Connection, tenant_id: uuid.UUID, account_id: uuid.UUID, date_from: date, date_to: date
) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            """SELECT k.id AS row_id, k.date_local, c.provider_campaign_id, c.name AS campaign_name,
                      k.currency_code, k.cost_micros, k.impressions, k.clicks, k.conversions,
                      k.conversion_value, k.cpa_micros, k.revision, k.source, k.source_version,
                      k.fetched_at
               FROM campaign_daily_kpis k
               JOIN campaigns c ON c.tenant_id = k.tenant_id AND c.account_id = k.account_id
                               AND c.id = k.campaign_id
               WHERE k.tenant_id = :t AND k.account_id = :a
                 AND k.date_local BETWEEN :f AND :to
               ORDER BY k.date_local, c.provider_campaign_id"""
        ),
        {"t": tenant_id, "a": account_id, "f": date_from, "to": date_to},
    ).mappings()
    out = []
    for r in rows:
        d = dict(r)
        # view keeps NUMERIC (no bigint overflow); micros are whole numbers -> Python int
        d["cpa_micros"] = None if d["cpa_micros"] is None else int(d["cpa_micros"])
        out.append(d)
    return out
