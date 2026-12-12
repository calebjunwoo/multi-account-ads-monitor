"""Money and KPI arithmetic. Costs are integer micros (1 unit = 1_000_000 micros)."""
from __future__ import annotations

from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

MICROS_PER_UNIT = 1_000_000

# ISO 4217 minor units for display only. Storage is always micros.
_ZERO_DECIMAL = {"KRW", "JPY", "VND", "CLP", "ISK", "HUF", "TWD", "IDR"}


def minor_digits(currency_code: str) -> int:
    return 0 if currency_code.upper() in _ZERO_DECIMAL else 2


def micros_to_decimal(micros: int) -> Decimal:
    if not isinstance(micros, int) or isinstance(micros, bool):
        raise TypeError("micros must be int")
    return Decimal(micros) / MICROS_PER_UNIT


def format_money(micros: int | None, currency_code: str) -> str | None:
    """Display helper. None stays None (never rendered as 0)."""
    if micros is None:
        return None
    digits = minor_digits(currency_code)
    q = Decimal(1).scaleb(-digits)
    amount = micros_to_decimal(micros).quantize(q, rounding=ROUND_HALF_EVEN)
    return f"{amount:,} {currency_code.upper()}"


def cpa_micros(cost_micros: int, conversions: Decimal | float | int | None) -> int | None:
    """Cost per conversion in micros. Zero / missing conversions -> None, never 0.

    Rounds half-up to match PostgreSQL round(numeric) in the campaign_daily_kpis view.
    """
    if conversions is None:
        return None
    conv = Decimal(str(conversions))
    if conv <= 0:
        return None
    return int((Decimal(cost_micros) / conv).to_integral_value(rounding=ROUND_HALF_UP))
