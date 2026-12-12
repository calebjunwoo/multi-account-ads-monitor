"""Hand-built expected verdicts for the W3 rules (no DB).

as_of = 2026-11-21 (account-local today), conversion lag 3 days:
  CPA / conversion window : 11-11 .. 11-17   baseline 10-14 .. 11-10 (28 d)
  spend spike day         : 11-20            baseline 11-06 .. 11-19 (14 d)
  budget window           : 11-18 .. 11-20
Money below is written in currency units and converted to micros by the helper.
"""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from ads_monitor.detection.rules import (
    Context,
    DayPoint,
    Series,
    budget_depletion_risk,
    conversion_drop,
    cpa_increase,
    evaluate,
    spend_spike,
)

AS_OF = date(2026, 11, 21)
CTX = Context(as_of=AS_OF)
M = 1_000_000
CPA_WIN = (date(2026, 11, 11), date(2026, 11, 17))
CPA_BASE = (date(2026, 10, 14), date(2026, 11, 10))
SPEND_DAY = date(2026, 11, 20)
SPEND_BASE = (date(2026, 11, 6), date(2026, 11, 19))
BUDGET_WIN = (date(2026, 11, 18), date(2026, 11, 20))


def days(a, b):
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def series(spec, *, data_through=date(2026, 11, 20), budget=None, campaign="111", fetched_late=True):
    """spec: list of ((from, to), cost_units_per_day, conversions_per_day)."""
    pts = {}
    for (a, b), cost, conv in spec:
        for d in days(a, b):
            pts[d] = DayPoint(d, int(Decimal(str(cost)) * M), Decimal(str(conv)), 10,
                              (f"row-{d.isoformat()}",),
                              # default: rows were (re)fetched on as_of, i.e. after maturing
                              AS_OF if fetched_late else d + timedelta(days=1))
    return Series(pts, data_through, "KRW", "Asia/Seoul", campaign,
                  None if budget is None else int(budget * M))


def cpa_case(base_cost, base_conv, cur_cost, cur_conv, **kw):
    return series([(CPA_BASE, base_cost, base_conv), (CPA_WIN, cur_cost, cur_conv)], **kw)


# ---------------------------------------------------------------- CPA_INCREASE
@pytest.mark.parametrize("name,s,decision,severity,hold", [
    ("1 steady CPA", cpa_case(100, 1, 100, 1), "no_fire", None, None),
    ("2 CPA +40%", cpa_case(100, 1, 140, 1), "fire", "medium", None),
    ("3 CPA x2", cpa_case(100, 1, 200, 1), "fire", "high", None),
    ("4 thin baseline (8.4 conv)", cpa_case(100, "0.3", 300, 1), "hold", None, "INSUFFICIENT_SAMPLE"),
    ("5 thin current (3.5 conv)", cpa_case(100, 1, 300, "0.5"), "hold", None, "INSUFFICIENT_SAMPLE"),
    ("6 CPA improved", cpa_case(100, 1, 50, 1), "no_fire", None, None),
    ("7 exactly +30% fires", cpa_case(100, 1, 130, 1), "fire", "medium", None),
    ("8 just under +30%", cpa_case(100, 1, "129.99", 1), "no_fire", None, None),
    ("9 conversions fetched before maturing", cpa_case(100, 1, 200, 1, fetched_late=False),
     "hold", None, "CONVERSION_LAG"),
])
def test_cpa_increase(name, s, decision, severity, hold):
    r = cpa_increase(s, CTX)
    assert (r.decision, r.severity, r.hold_reason) == (decision, severity, hold), name
    assert r.window == CPA_WIN and r.baseline == CPA_BASE


def test_10_stale_data_holds_every_rule():
    s = cpa_case(100, 1, 200, 1, budget=100)
    ctx = Context(as_of=AS_OF, is_stale=True, stale_reasons=("SYNC_TOO_OLD",))
    results = [r for _, r in evaluate([s], ctx)]
    assert len(results) == 4
    assert {(r.decision, r.hold_reason) for r in results} == {("hold", "STALE_DATA")}
    assert results[0].evidence["stale_reasons"] == ["SYNC_TOO_OLD"]


# ---------------------------------------------------------------- SPEND_SPIKE
def spend_case(base, cur, *, base_range=SPEND_BASE, **kw):
    spec = [(base_range, base, 1)]
    if cur is not None:
        spec.append(((SPEND_DAY, SPEND_DAY), cur, 1))
    return series(spec, **kw)


@pytest.mark.parametrize("name,s,decision,severity,hold", [
    ("11 steady spend", spend_case(100, 100), "no_fire", None, None),
    ("12 spend x1.6", spend_case(100, 160), "fire", "medium", None),
    ("13 spend x3", spend_case(100, 300), "fire", "high", None),
    ("14 only 5 active baseline days", spend_case(100, 500, base_range=(date(2026, 11, 15), date(2026, 11, 19))),
     "hold", None, "INSUFFICIENT_SAMPLE"),
    ("15 latest day not synced yet", spend_case(100, 500, data_through=date(2026, 11, 19)),
     "hold", None, "MISSING_DATA"),
    ("16 synced day with no row = zero spend", spend_case(100, None), "no_fire", None, None),
])
def test_spend_spike(name, s, decision, severity, hold):
    r = spend_spike(s, CTX)
    assert (r.decision, r.severity, r.hold_reason) == (decision, severity, hold), name


# ---------------------------------------------------------------- CONVERSION_DROP
def conv_case(base_conv, cur_conv, **kw):
    return series([(CPA_BASE, 100, base_conv), (CPA_WIN, 100, cur_conv)], **kw)


@pytest.mark.parametrize("name,s,decision,severity,hold", [
    ("17 steady conversions", conv_case(2, 2), "no_fire", None, None),
    ("18 conversions halved", conv_case(2, 1), "fire", "medium", None),
    ("19 conversions to zero", conv_case(2, 0), "fire", "high", None),
    ("20 expected only 7", conv_case(1, 0), "hold", None, "INSUFFICIENT_SAMPLE"),
    ("21 ratio 0.64 stays quiet", conv_case(2, "1.2857"), "no_fire", None, None),
    ("22 lag: fetched next day", conv_case(2, 0, fetched_late=False), "hold", None, "CONVERSION_LAG"),
])
def test_conversion_drop(name, s, decision, severity, hold):
    r = conversion_drop(s, CTX)
    assert (r.decision, r.severity, r.hold_reason) == (decision, severity, hold), name


def test_19b_zero_conversions_cpa_is_null_and_cpa_rule_holds():
    s = conv_case(2, 0)
    cpa = cpa_increase(s, CTX)
    assert cpa.decision == "hold" and cpa.hold_reason == "INSUFFICIENT_SAMPLE"
    assert cpa.evidence["values"]["current"]["cpa_micros"] is None  # never 0


# ---------------------------------------------------------------- BUDGET_DEPLETION_RISK
def budget_case(costs, budget=100, **kw):
    spec = [((d, d), c, 1) for d, c in zip(days(*BUDGET_WIN), costs, strict=True)]
    return series(spec, budget=budget, **kw)


@pytest.mark.parametrize("name,s,decision,severity,hold", [
    ("23 3 days at 96-98%", budget_case([96, 97, 98]), "fire", "medium", None),
    ("24 every day at/over budget", budget_case([100, 105, 101]), "fire", "high", None),
    ("25 2 of 3 days near cap", budget_case([96, 50, 97]), "fire", "medium", None),
    ("26 1 of 3 days near cap", budget_case([96, 50, 60]), "no_fire", None, None),
    ("27 unknown budget", budget_case([96, 97, 98], budget=None), "hold", None, "NO_BUDGET"),
])
def test_budget_depletion(name, s, decision, severity, hold):
    r = budget_depletion_risk(s, CTX)
    assert (r.decision, r.severity, r.hold_reason) == (decision, severity, hold), name


def test_28_budget_rule_skips_account_level_scope():
    assert budget_depletion_risk(budget_case([100, 100, 100], campaign=None), CTX) is None


# ---------------------------------------------------------------- evidence contract
def test_29_evidence_cites_rows_windows_and_recomputable_numbers():
    s = cpa_case(100, 1, 200, 1)
    r = cpa_increase(s, CTX)
    ev = r.evidence
    json.dumps(ev)  # must be serializable as-is
    assert ev["rule_id"] == "CPA_INCREASE" and ev["rule_version"] == "1"
    assert ev["window"] == {"from": "2026-11-11", "to": "2026-11-17"}
    assert ev["baseline"] == {"from": "2026-10-14", "to": "2026-11-10"}
    assert ev["currency_code"] == "KRW" and ev["cost_unit"] == "micros"
    assert ev["timezone"] == "Asia/Seoul" and ev["conversion_definition"]
    assert len(ev["source_row_ids"]["current"]) == 7 and len(ev["source_row_ids"]["baseline"]) == 28
    # numbers are exactly what the rows say: 7 days * 200 units, 7 conversions
    assert ev["values"]["current"]["cost_micros"] == 7 * 200 * M
    assert ev["values"]["current"]["cpa_micros"] == "200000000.0000"
    assert ev["values"]["ratio"] == "2.0000"


def test_30_evaluate_runs_all_rules_per_scope():
    camp = cpa_case(100, 1, 100, 1, budget=1000)
    acct = cpa_case(100, 1, 100, 1, campaign=None)
    results = evaluate([camp, acct], CTX)
    assert [r.rule_id for _, r in results] == [
        "CPA_INCREASE", "SPEND_SPIKE", "CONVERSION_DROP", "BUDGET_DEPLETION_RISK",
        "CPA_INCREASE", "SPEND_SPIKE", "CONVERSION_DROP"]
