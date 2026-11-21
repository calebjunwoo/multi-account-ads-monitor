"""Rule-based anomaly detection (W3). Pure functions: no DB, no model, no randomness.

Every number in a result's evidence is computed here from the input rows, and every
input row id that contributed is listed, so an explanation layer (W4) can only cite
numbers that exist.

Decisions
* fire     — rule threshold crossed with enough data.
* no_fire  — enough data, threshold not crossed.
* hold     — not judged. Reasons: STALE_DATA, MISSING_DATA (window not synced yet),
             INSUFFICIENT_SAMPLE, CONVERSION_LAG (conversions fetched before they
             matured), NO_BUDGET.

Windows (account-local dates, `as_of` = account-local today, which is incomplete):
* conversion-based rules use a *mature* window ending `as_of - 1 - conversion_lag_days`.
* spend rules use the latest complete day(s) ending `as_of - 1`.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

RULE_VERSION = "1"
CONVERSION_DEFINITION = "metrics.conversions (account primary conversion actions; may be fractional)"
Q4 = Decimal("0.0001")


@dataclass(frozen=True)
class DayPoint:
    day: date
    cost_micros: int
    conversions: Decimal
    clicks: int
    row_ids: tuple[str, ...]
    fetched_on: date | None = None  # account-local date the row was last fetched


@dataclass(frozen=True)
class Series:
    """Daily points for one scope. A synced day with no row means zero activity
    (Google Ads omits zero rows); days after `data_through` are unknown."""

    points: dict[date, DayPoint]
    data_through: date | None
    currency_code: str
    timezone: str
    campaign_id: str | None = None          # provider id; None = whole account
    daily_budget_micros: int | None = None
    # date ranges fetched by successful syncs; empty = treat everything up to data_through as known
    covered: tuple[tuple[date, date], ...] = ()


@dataclass(frozen=True)
class Context:
    as_of: date
    is_stale: bool = False
    stale_reasons: tuple[str, ...] = ()
    conversion_lag_days: int = 3


@dataclass(frozen=True)
class Params:
    cpa_window_days: int = 7
    cpa_baseline_days: int = 28
    cpa_min_baseline_conversions: Decimal = Decimal(10)
    cpa_min_current_conversions: Decimal = Decimal(5)
    cpa_ratio_medium: Decimal = Decimal("1.30")
    cpa_ratio_high: Decimal = Decimal("1.60")
    spend_baseline_days: int = 14
    spend_min_baseline_active_days: int = 7
    spend_ratio_medium: Decimal = Decimal("1.50")
    spend_ratio_high: Decimal = Decimal("2.50")
    conv_window_days: int = 7
    conv_baseline_days: int = 28
    conv_min_expected: Decimal = Decimal(10)
    conv_ratio_medium: Decimal = Decimal("0.60")
    conv_ratio_high: Decimal = Decimal("0.30")
    budget_window_days: int = 3
    budget_util_warn: Decimal = Decimal("0.95")
    budget_util_full: Decimal = Decimal("1.00")
    budget_min_days_warn: int = 2


@dataclass
class RuleResult:
    rule_id: str
    decision: str
    window: tuple[date, date]
    baseline: tuple[date, date] | None
    severity: str | None = None
    hold_reason: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


def _d(x: Decimal | int) -> str:
    return str(Decimal(x).quantize(Q4, rounding=ROUND_HALF_UP))


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


@dataclass
class _Agg:
    cost_micros: int = 0
    conversions: Decimal = Decimal(0)
    clicks: int = 0
    active_days: int = 0
    row_ids: list[str] = field(default_factory=list)


def _agg(s: Series, start: date, end: date) -> _Agg:
    a = _Agg()
    for d in _days(start, end):
        p = s.points.get(d)
        if p is None:
            continue
        a.cost_micros += p.cost_micros
        a.conversions += p.conversions
        a.clicks += p.clicks
        a.active_days += 1 if p.cost_micros > 0 else 0
        a.row_ids.extend(p.row_ids)
    return a


def _base_evidence(rule_id: str, s: Series, ctx: Context, window, baseline, params: dict) -> dict:
    return {
        "rule_id": rule_id,
        "rule_version": RULE_VERSION,
        "scope": {"campaign_id": s.campaign_id, "level": "campaign" if s.campaign_id else "account"},
        "as_of": ctx.as_of.isoformat(),
        "window": {"from": window[0].isoformat(), "to": window[1].isoformat()},
        "baseline": None if baseline is None else {"from": baseline[0].isoformat(), "to": baseline[1].isoformat()},
        "currency_code": s.currency_code,
        "cost_unit": "micros",
        "timezone": s.timezone,
        "date_basis": "account_local_date",
        "conversion_definition": CONVERSION_DEFINITION,
        "params": {k: str(v) for k, v in params.items()},
        "data_through": None if s.data_through is None else s.data_through.isoformat(),
    }


def _is_covered(s: Series, start: date, end: date) -> bool:
    if s.data_through is None or end > s.data_through:
        return False
    if not s.covered:
        return True
    return all(any(f <= d <= t for f, t in s.covered) for d in _days(start, end))


def _common_hold(s: Series, ctx: Context, start: date, end: date) -> str | None:
    """start..end = every day the rule reads (baseline + window)."""
    if ctx.is_stale:
        return "STALE_DATA"
    if not _is_covered(s, start, end):
        return "MISSING_DATA"
    return None


def _lag_hold(s: Series, ctx: Context, start: date, end: date) -> list[str]:
    """Days whose stored conversions were fetched before the lag period passed."""
    bad = []
    for d in _days(start, end):
        p = s.points.get(d)
        if p is not None and p.fetched_on is not None and p.fetched_on < d + timedelta(days=ctx.conversion_lag_days):
            bad.append(d.isoformat())
    return bad


def _result(rule_id, decision, window, baseline, ev, severity=None, hold=None, **extra) -> RuleResult:
    ev = {**ev, **extra, "decision": decision, "severity": severity, "hold_reason": hold}
    return RuleResult(rule_id, decision, window, baseline, severity, hold, ev)


def cpa_increase(s: Series, ctx: Context, p: Params = Params()) -> RuleResult:
    end = ctx.as_of - timedelta(days=1 + ctx.conversion_lag_days)
    window = (end - timedelta(days=p.cpa_window_days - 1), end)
    baseline = (window[0] - timedelta(days=p.cpa_baseline_days), window[0] - timedelta(days=1))
    params = {"min_baseline_conversions": p.cpa_min_baseline_conversions,
              "min_current_conversions": p.cpa_min_current_conversions,
              "ratio_medium": p.cpa_ratio_medium, "ratio_high": p.cpa_ratio_high,
              "conversion_lag_days": ctx.conversion_lag_days}
    ev = _base_evidence("CPA_INCREASE", s, ctx, window, baseline, params)
    if hold := _common_hold(s, ctx, baseline[0], window[1]):
        return _result("CPA_INCREASE", "hold", window, baseline, ev, hold=hold,
                       stale_reasons=list(ctx.stale_reasons))
    if immature := _lag_hold(s, ctx, baseline[0], window[1]):
        return _result("CPA_INCREASE", "hold", window, baseline, ev, hold="CONVERSION_LAG",
                       immature_days=immature)
    cur, base = _agg(s, *window), _agg(s, *baseline)
    values: dict[str, Any] = {
        "current": {"cost_micros": cur.cost_micros, "conversions": _d(cur.conversions),
                    "cpa_micros": None if cur.conversions <= 0 else _d(cur.cost_micros / cur.conversions)},
        "baseline": {"cost_micros": base.cost_micros, "conversions": _d(base.conversions),
                     "cpa_micros": None if base.conversions <= 0 else _d(base.cost_micros / base.conversions)},
    }
    rows = {"current": cur.row_ids, "baseline": base.row_ids}
    if (base.conversions < p.cpa_min_baseline_conversions or cur.conversions < p.cpa_min_current_conversions
            or base.cost_micros <= 0):  # zero baseline CPA: ratio undefined
        return _result("CPA_INCREASE", "hold", window, baseline, ev, hold="INSUFFICIENT_SAMPLE",
                       values=values, source_row_ids=rows)
    ratio = (Decimal(cur.cost_micros) / cur.conversions) / (Decimal(base.cost_micros) / base.conversions)
    values["ratio"] = _d(ratio)
    sev = "high" if ratio >= p.cpa_ratio_high else "medium" if ratio >= p.cpa_ratio_medium else None
    return _result("CPA_INCREASE", "fire" if sev else "no_fire", window, baseline, ev, severity=sev,
                   values=values, source_row_ids=rows)


def spend_spike(s: Series, ctx: Context, p: Params = Params()) -> RuleResult:
    day = ctx.as_of - timedelta(days=1)
    window = (day, day)
    baseline = (day - timedelta(days=p.spend_baseline_days), day - timedelta(days=1))
    params = {"min_baseline_active_days": p.spend_min_baseline_active_days,
              "ratio_medium": p.spend_ratio_medium, "ratio_high": p.spend_ratio_high}
    ev = _base_evidence("SPEND_SPIKE", s, ctx, window, baseline, params)
    if hold := _common_hold(s, ctx, baseline[0], window[1]):
        return _result("SPEND_SPIKE", "hold", window, baseline, ev, hold=hold,
                       stale_reasons=list(ctx.stale_reasons))
    cur, base = _agg(s, *window), _agg(s, *baseline)
    avg = Decimal(base.cost_micros) / p.spend_baseline_days
    values: dict[str, Any] = {
        "current": {"cost_micros": cur.cost_micros},
        "baseline": {"cost_micros": base.cost_micros, "days": p.spend_baseline_days,
                     "active_days": base.active_days, "avg_daily_cost_micros": _d(avg)},
    }
    rows = {"current": cur.row_ids, "baseline": base.row_ids}
    if base.active_days < p.spend_min_baseline_active_days or avg <= 0:
        return _result("SPEND_SPIKE", "hold", window, baseline, ev, hold="INSUFFICIENT_SAMPLE",
                       values=values, source_row_ids=rows)
    ratio = Decimal(cur.cost_micros) / avg
    values["ratio"] = _d(ratio)
    sev = "high" if ratio >= p.spend_ratio_high else "medium" if ratio >= p.spend_ratio_medium else None
    return _result("SPEND_SPIKE", "fire" if sev else "no_fire", window, baseline, ev, severity=sev,
                   values=values, source_row_ids=rows)


def conversion_drop(s: Series, ctx: Context, p: Params = Params()) -> RuleResult:
    end = ctx.as_of - timedelta(days=1 + ctx.conversion_lag_days)
    window = (end - timedelta(days=p.conv_window_days - 1), end)
    baseline = (window[0] - timedelta(days=p.conv_baseline_days), window[0] - timedelta(days=1))
    params = {"min_expected_conversions": p.conv_min_expected, "ratio_medium": p.conv_ratio_medium,
              "ratio_high": p.conv_ratio_high, "conversion_lag_days": ctx.conversion_lag_days}
    ev = _base_evidence("CONVERSION_DROP", s, ctx, window, baseline, params)
    if hold := _common_hold(s, ctx, baseline[0], window[1]):
        return _result("CONVERSION_DROP", "hold", window, baseline, ev, hold=hold,
                       stale_reasons=list(ctx.stale_reasons))
    if immature := _lag_hold(s, ctx, baseline[0], window[1]):
        return _result("CONVERSION_DROP", "hold", window, baseline, ev, hold="CONVERSION_LAG",
                       immature_days=immature)
    cur, base = _agg(s, *window), _agg(s, *baseline)
    scale = Decimal(p.conv_window_days) / p.conv_baseline_days
    expected = base.conversions * scale
    expected_clicks = Decimal(base.clicks) * scale
    values: dict[str, Any] = {
        "current": {"conversions": _d(cur.conversions), "clicks": cur.clicks},
        "baseline": {"conversions": _d(base.conversions), "clicks": base.clicks,
                     "expected_conversions_in_window": _d(expected),
                     "expected_clicks_in_window": _d(expected_clicks)},
    }
    rows = {"current": cur.row_ids, "baseline": base.row_ids}
    if expected < p.conv_min_expected:
        return _result("CONVERSION_DROP", "hold", window, baseline, ev, hold="INSUFFICIENT_SAMPLE",
                       values=values, source_row_ids=rows)
    ratio = cur.conversions / expected
    values["ratio"] = _d(ratio)
    # context for the explainer: did traffic fall too, or only conversion rate?
    values["clicks_ratio"] = None if expected_clicks == 0 else _d(Decimal(cur.clicks) / expected_clicks)
    sev = "high" if ratio <= p.conv_ratio_high else "medium" if ratio <= p.conv_ratio_medium else None
    return _result("CONVERSION_DROP", "fire" if sev else "no_fire", window, baseline, ev, severity=sev,
                   values=values, source_row_ids=rows)


def budget_depletion_risk(s: Series, ctx: Context, p: Params = Params()) -> RuleResult | None:
    if s.campaign_id is None:
        return None  # budgets are per campaign (shared budgets: later)
    end = ctx.as_of - timedelta(days=1)
    window = (end - timedelta(days=p.budget_window_days - 1), end)
    params = {"util_warn": p.budget_util_warn, "util_full": p.budget_util_full,
              "min_days_warn": p.budget_min_days_warn}
    ev = _base_evidence("BUDGET_DEPLETION_RISK", s, ctx, window, None, params)
    ev["limitations"] = ["budget is the current snapshot, not the budget in effect on each day",
                         "Google Ads may spend above the daily budget on some days within monthly limits"]
    if hold := _common_hold(s, ctx, window[0], window[1]):
        return _result("BUDGET_DEPLETION_RISK", "hold", window, None, ev, hold=hold,
                       stale_reasons=list(ctx.stale_reasons))
    if not s.daily_budget_micros:
        return _result("BUDGET_DEPLETION_RISK", "hold", window, None, ev, hold="NO_BUDGET")
    per_day: list[dict[str, Any]] = []
    rows: list[str] = []
    utils: list[Decimal] = []  # exact values for comparison; rounded only for display
    for d in _days(*window):
        pt = s.points.get(d)
        cost = pt.cost_micros if pt else 0
        rows.extend(pt.row_ids if pt else ())
        u = Decimal(cost) / s.daily_budget_micros
        utils.append(u)
        per_day.append({"date": d.isoformat(), "cost_micros": cost, "utilization": _d(u)})
    warn = sum(u >= p.budget_util_warn for u in utils)
    full = all(u >= p.budget_util_full for u in utils)
    values = {"daily_budget_micros": s.daily_budget_micros, "days": per_day,
              "days_at_or_above_warn": warn}
    sev = "high" if full else "medium" if warn >= p.budget_min_days_warn else None
    return _result("BUDGET_DEPLETION_RISK", "fire" if sev else "no_fire", window, None, ev,
                   severity=sev, values=values, source_row_ids={"current": rows, "baseline": []})


ALL_RULES = (cpa_increase, spend_spike, conversion_drop, budget_depletion_risk)


def evaluate(series: Iterable[Series], ctx: Context, params: Params = Params()) -> list[tuple[Series, RuleResult]]:
    out = []
    for s in series:
        for rule in ALL_RULES:
            r = rule(s, ctx, params)
            if r is not None:
                out.append((s, r))
    return out
