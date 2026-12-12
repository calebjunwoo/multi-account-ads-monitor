"""Stale-data indicator. Shown next to every metric so nobody reads old numbers as current."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text

from ads_monitor.timeutil import account_today


def covered_ranges(conn: Connection, tenant_id, account_id) -> list[tuple[date, date]]:
    """Date ranges fetched by *succeeded* syncs, merged. Inside them a missing row means
    zero activity; outside them the data is unknown."""
    runs = conn.execute(
        text("""SELECT date_from, date_to FROM sync_runs
                WHERE tenant_id = :t AND account_id = :a AND status = 'succeeded'
                ORDER BY date_from, date_to"""),
        {"t": tenant_id, "a": account_id},
    ).all()
    merged: list[tuple[date, date]] = []
    for f, to in runs:
        if merged and f <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], to))
        else:
            merged.append((f, to))
    return merged


def freshness(conn: Connection, tenant_id, account_id, now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(UTC)
    a = conn.execute(
        text("""SELECT a.timezone, a.stale_after_hours, a.sync_health, a.last_success_at,
                       a.last_error_code, a.last_error_at
                FROM ad_accounts a WHERE a.tenant_id = :t AND a.id = :a"""),
        {"t": tenant_id, "a": account_id},
    ).mappings().one()
    ranges = covered_ranges(conn, tenant_id, account_id)
    # data_through = last date fetched by a successful sync (rows may be absent = zero activity)
    data_through = max((to for _, to in ranges), default=None)
    expected_through: date = account_today(a["timezone"], now_utc) - timedelta(days=1)
    reasons = []
    if a["last_success_at"] is None:
        reasons.append("NEVER_SYNCED")
    elif now_utc - a["last_success_at"] > timedelta(hours=a["stale_after_hours"]):
        reasons.append("SYNC_TOO_OLD")
    if data_through is None or data_through < expected_through:
        reasons.append("DATA_BEHIND")
    if a["sync_health"] in ("auth_expired", "failing"):
        reasons.append(a["sync_health"].upper())
    return {
        "is_stale": bool(reasons),
        "stale_reasons": reasons,
        "last_success_at": a["last_success_at"],
        "data_through": data_through,
        "covered_ranges": ranges,
        "expected_through": expected_through,
        "sync_health": a["sync_health"],
        "last_error_code": a["last_error_code"],
        "last_error_at": a["last_error_at"],
    }
