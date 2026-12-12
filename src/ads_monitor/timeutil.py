from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def validate_timezone(tz: str) -> str:
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown IANA timezone: {tz!r}") from exc
    return tz


def account_today(tz: str, now_utc: datetime | None = None) -> date:
    now_utc = now_utc or datetime.now(UTC)
    if now_utc.tzinfo is None:
        raise ValueError("now_utc must be timezone-aware")
    return now_utc.astimezone(ZoneInfo(tz)).date()


def default_sync_window(tz: str, lookback_days: int, now_utc: datetime | None = None) -> tuple[date, date]:
    """[today-lookback, yesterday] in the *account's* local calendar.

    Today is excluded because it is still accumulating. The lookback re-fetches
    days whose conversions may have been restated.
    """
    today = account_today(tz, now_utc)
    end = today - timedelta(days=1)
    start = today - timedelta(days=lookback_days)
    return start, end
