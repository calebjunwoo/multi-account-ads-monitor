"""Stale-data indicator. Shown next to every metric so nobody reads old numbers as current."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text

from mosaic_cp.timeutil import account_today


def freshness(conn: Connection, tenant_id, account_id, now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(UTC)
    a = conn.execute(
        text("""SELECT a.timezone, a.stale_after_hours, a.sync_health, a.last_success_at,
                       a.last_error_code, a.last_error_at,
                       (SELECT max(date_local) FROM campaign_daily_metrics m
                         WHERE m.tenant_id = a.tenant_id AND m.account_id = a.id) AS data_through
                FROM ad_accounts a WHERE a.tenant_id = :t AND a.id = :a"""),
        {"t": tenant_id, "a": account_id},
    ).mappings().one()
    expected_through: date = account_today(a["timezone"], now_utc) - timedelta(days=1)
    reasons = []
    if a["last_success_at"] is None:
        reasons.append("NEVER_SYNCED")
    elif now_utc - a["last_success_at"] > timedelta(hours=a["stale_after_hours"]):
        reasons.append("SYNC_TOO_OLD")
    if a["data_through"] is None or a["data_through"] < expected_through:
        reasons.append("DATA_BEHIND")
    if a["sync_health"] in ("auth_expired", "failing"):
        reasons.append(a["sync_health"].upper())
    return {
        "is_stale": bool(reasons),
        "stale_reasons": reasons,
        "last_success_at": a["last_success_at"],
        "data_through": a["data_through"],
        "expected_through": expected_through,
        "sync_health": a["sync_health"],
        "last_error_code": a["last_error_code"],
        "last_error_at": a["last_error_at"],
    }
