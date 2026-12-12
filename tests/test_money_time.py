from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ads_monitor.money import cpa_micros, format_money, micros_to_decimal
from ads_monitor.timeutil import account_today, default_sync_window, validate_timezone


def test_cpa_is_null_not_zero_when_no_conversions():
    assert cpa_micros(31_500_000_000, Decimal("0")) is None
    assert cpa_micros(31_500_000_000, 0) is None
    assert cpa_micros(0, 0) is None
    assert cpa_micros(1_000_000, None) is None


def test_cpa_integer_micros_and_fractional_conversions():
    assert cpa_micros(52_000_000_000, Decimal("12")) == 4_333_333_333
    assert cpa_micros(84_250_000, Decimal("3")) == 28_083_333
    assert cpa_micros(10_000_000, Decimal("2.5")) == 4_000_000
    assert cpa_micros(0, Decimal("3")) == 0  # real zero cost is a real 0


def test_money_display_only_converts_at_the_edge():
    assert format_money(52_000_000_000, "KRW") == "52,000 KRW"
    assert format_money(84_250_000, "USD") == "84.25 USD"
    assert format_money(None, "USD") is None
    assert micros_to_decimal(1_500_000) == Decimal("1.5")
    with pytest.raises(TypeError):
        micros_to_decimal(1.5)  # floats never enter money math


def test_account_local_dates_differ_by_timezone():
    instant = datetime(2026, 11, 20, 18, 0, tzinfo=UTC)  # Seoul: 11-21 03:00, LA: 11-20 10:00
    assert account_today("Asia/Seoul", instant) == date(2026, 11, 21)
    assert account_today("America/Los_Angeles", instant) == date(2026, 11, 20)
    assert default_sync_window("Asia/Seoul", 14, instant) == (date(2026, 11, 7), date(2026, 11, 20))
    assert default_sync_window("America/Los_Angeles", 14, instant) == (date(2026, 11, 6), date(2026, 11, 19))


def test_timezone_validation():
    assert validate_timezone("Asia/Seoul") == "Asia/Seoul"
    with pytest.raises(ValueError):
        validate_timezone("KST+9")
    with pytest.raises(ValueError):
        account_today("Asia/Seoul", datetime(2026, 11, 20))  # naive datetime rejected
