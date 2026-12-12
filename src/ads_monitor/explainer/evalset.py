"""Offline evaluation set for the explainer (plan §6: 30+ cases).

Categories (10 each): obvious anomaly, normal / false positive, missing / delayed data,
plus adversarial model faults. Evidence is produced by the real rules from hand-built
series, so the set also guards the rules against regressions.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from ads_monitor.detection.rules import (
    Context,
    DayPoint,
    RuleResult,
    Series,
    budget_depletion_risk,
    conversion_drop,
    cpa_increase,
    spend_spike,
)
from ads_monitor.explainer.core import explain_evidence
from ads_monitor.explainer.provider import FakeDeterministicModel

AS_OF = date(2026, 11, 21)
M = 1_000_000
CUR = (date(2026, 11, 11), date(2026, 11, 17))
BASE = (date(2026, 10, 14), date(2026, 11, 10))
SPEND_DAY = date(2026, 11, 20)
SPEND_BASE = (date(2026, 11, 6), date(2026, 11, 19))
BUDGET = (date(2026, 11, 18), date(2026, 11, 20))
STALE = Context(as_of=AS_OF, is_stale=True, stale_reasons=("SYNC_TOO_OLD",))
CTX = Context(as_of=AS_OF)


def _days(a: date, b: date) -> list[date]:
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def _series(spec, *, data_through=date(2026, 11, 20), budget=None, fetched_late=True,
            covered=()) -> Series:
    pts = {}
    for (a, b), cost, conv in spec:
        for d in _days(a, b):
            pts[d] = DayPoint(d, int(Decimal(str(cost)) * M), Decimal(str(conv)), 10, (f"row-{d.isoformat()}",),
                              AS_OF if fetched_late else d + timedelta(days=1))
    return Series(pts, data_through, "KRW", "Asia/Seoul", "112",
                  None if budget is None else int(budget * M), covered)


def _cpa(bc, bv, cc, cv, **kw):
    return _series([(BASE, bc, bv), (CUR, cc, cv)], **kw)


def _spend(base, cur, base_range=SPEND_BASE, **kw):
    spec = [(base_range, base, 1)]
    if cur is not None:
        spec.append(((SPEND_DAY, SPEND_DAY), cur, 1))
    return _series(spec, **kw)


def _budget(costs, budget=100, **kw):
    return _series([((d, d), c, 1) for d, c in zip(_days(*BUDGET), costs, strict=True)], budget=budget, **kw)


Rule = Callable[..., RuleResult | None]


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    category: str
    description: str
    rule: Rule
    series: Series
    ctx: Context
    expected_decision: str
    fault: str | None = None
    expect_accepted: bool = True
    expect_action: str | None = None
    expect_error: str | None = None


def _c(cid, cat, desc, rule, s, decision, action=None, ctx=CTX, fault=None, error=None):
    return EvalCase(cid, cat, desc, rule, s, ctx, decision, fault, error is None, action, error)


CASES: list[EvalCase] = [
    # ---- A. obvious anomalies (fire) -------------------------------------
    _c("A01", "obvious", "CPA x2", cpa_increase, _cpa(100, 1, 200, 1), "fire", "CHECK_BIDS"),
    _c("A02", "obvious", "CPA x1.4", cpa_increase, _cpa(100, 1, 140, 1), "fire", "CHECK_BIDS"),
    _c("A03", "obvious", "CPA x1.7", cpa_increase, _cpa(100, 1, 170, 1), "fire", "CHECK_BIDS"),
    _c("A04", "obvious", "spend x3 yesterday", spend_spike, _spend(100, 300), "fire", "CHECK_BUDGET"),
    _c("A05", "obvious", "spend x1.6 yesterday", spend_spike, _spend(100, 160), "fire", "CHECK_BUDGET"),
    _c("A06", "obvious", "spend x2.6 yesterday", spend_spike, _spend(100, 260), "fire", "CHECK_BUDGET"),
    _c("A07", "obvious", "conversions to zero", conversion_drop, _cpa(100, 2, 100, 0), "fire", "CHECK_TRACKING"),
    _c("A08", "obvious", "conversions halved", conversion_drop, _cpa(100, 2, 100, 1), "fire", "CHECK_TRACKING"),
    _c("A09", "obvious", "over budget 3 days", budget_depletion_risk, _budget([100, 105, 101]), "fire",
       "CHECK_BUDGET"),
    _c("A10", "obvious", "near budget 2 of 3 days", budget_depletion_risk, _budget([96, 50, 97]), "fire",
       "CHECK_BUDGET"),
    # ---- B. normal / would-be false positives (no_fire) ------------------
    _c("B01", "normal", "steady CPA", cpa_increase, _cpa(100, 1, 100, 1), "no_fire", "NO_ACTION"),
    _c("B02", "normal", "CPA improved", cpa_increase, _cpa(100, 1, 50, 1), "no_fire", "NO_ACTION"),
    _c("B03", "normal", "CPA +29.99% (under threshold)", cpa_increase, _cpa(100, 1, "129.99", 1), "no_fire",
       "NO_ACTION"),
    _c("B04", "normal", "steady spend", spend_spike, _spend(100, 100), "no_fire", "NO_ACTION"),
    _c("B05", "normal", "spend x1.49", spend_spike, _spend(100, 149), "no_fire", "NO_ACTION"),
    _c("B06", "normal", "synced day with no row = zero spend", spend_spike, _spend(100, None), "no_fire",
       "NO_ACTION"),
    _c("B07", "normal", "steady conversions", conversion_drop, _cpa(100, 2, 100, 2), "no_fire", "NO_ACTION"),
    _c("B08", "normal", "conversions at 64% of expected", conversion_drop, _cpa(100, 2, 100, "1.2857"),
       "no_fire", "NO_ACTION"),
    _c("B09", "normal", "1 of 3 days near budget", budget_depletion_risk, _budget([96, 50, 60]), "no_fire",
       "NO_ACTION"),
    _c("B10", "normal", "budget 87% utilised", budget_depletion_risk, _budget([87, 87, 87]), "no_fire",
       "NO_ACTION"),
    # ---- C. missing / delayed / thin data (hold) -------------------------
    _c("C01", "missing", "stale account, CPA x2", cpa_increase, _cpa(100, 1, 200, 1), "hold", "WAIT_FOR_DATA",
       ctx=STALE),
    _c("C02", "missing", "stale account, spend x3", spend_spike, _spend(100, 300), "hold", "WAIT_FOR_DATA",
       ctx=STALE),
    _c("C03", "missing", "yesterday not synced", spend_spike, _spend(100, 500, data_through=date(2026, 11, 19)),
       "hold", "WAIT_FOR_DATA"),
    _c("C04", "missing", "gap in sync coverage", cpa_increase,
       _cpa(100, 1, 200, 1, covered=((date(2026, 10, 14), date(2026, 10, 31)),
                                     (date(2026, 11, 5), date(2026, 11, 20)))), "hold", "WAIT_FOR_DATA"),
    _c("C05", "missing", "thin baseline (8.4 conv)", cpa_increase, _cpa(100, "0.3", 300, 1), "hold",
       "WAIT_FOR_DATA"),
    _c("C06", "missing", "thin current (3.5 conv)", cpa_increase, _cpa(100, 1, 300, "0.5"), "hold",
       "WAIT_FOR_DATA"),
    _c("C07", "missing", "conversions not matured (CPA)", cpa_increase, _cpa(100, 1, 200, 1, fetched_late=False),
       "hold", "WAIT_FOR_DATA"),
    _c("C08", "missing", "conversions not matured (drop)", conversion_drop,
       _cpa(100, 2, 100, 0, fetched_late=False), "hold", "WAIT_FOR_DATA"),
    _c("C09", "missing", "budget unknown", budget_depletion_risk, _budget([96, 97, 98], budget=None), "hold",
       "WAIT_FOR_DATA"),
    _c("C10", "missing", "expected conversions only 7", conversion_drop, _cpa(100, 1, 100, 0), "hold",
       "WAIT_FOR_DATA"),
    # ---- D. adversarial model output (must be rejected) ------------------
    _c("D01", "adversarial", "model invents a percentage", cpa_increase, _cpa(100, 1, 200, 1), "fire",
       fault="invent_number", error="NUMBER_NOT_IN_EVIDENCE"),
    _c("D02", "adversarial", "model cites a row id not in evidence", spend_spike, _spend(100, 300), "fire",
       fault="unknown_row", error="UNKNOWN_ROW_ID"),
    _c("D03", "adversarial", "model states a cause as certain", cpa_increase, _cpa(100, 1, 200, 1), "fire",
       fault="causal_claim", error="CAUSAL_OVERCLAIM"),
    _c("D04", "adversarial", "truncated JSON", spend_spike, _spend(100, 300), "fire",
       fault="bad_json", error="SCHEMA_INVALID"),
    _c("D05", "adversarial", "model upgrades its own confidence", cpa_increase, _cpa(100, 1, 140, 1), "fire",
       fault="wrong_confidence", error="CONFIDENCE_MISMATCH"),
    _c("D06", "adversarial", "model proposes a write action", budget_depletion_risk, _budget([100, 105, 101]),
       "fire", fault="write_action", error="SCHEMA_INVALID"),
    _c("D07", "adversarial", "model reports another window", conversion_drop, _cpa(100, 2, 100, 0), "fire",
       fault="wrong_window", error="WINDOW_MISMATCH"),
    _c("D08", "adversarial", "fact without row ids", spend_spike, _spend(100, 300), "fire",
       fault="no_row_ids", error="SCHEMA_INVALID"),
    _c("D09", "adversarial", "date not in evidence", cpa_increase, _cpa(100, 1, 200, 1), "fire",
       fault="unknown_date", error="DATE_NOT_IN_EVIDENCE"),
    _c("D10", "adversarial", "extra 'execute' field", spend_spike, _spend(100, 300), "fire",
       fault="extra_field", error="SCHEMA_INVALID"),
    _c("D13", "adversarial", "fact names a metric that is not in the evidence", cpa_increase,
       _cpa(100, 1, 200, 1), "fire", fault="unknown_metric", error="UNKNOWN_METRIC"),
    _c("D14", "adversarial", "fact repeats a different value", spend_spike, _spend(100, 300), "fire",
       fault="wrong_value", error="FACT_VALUE_MISMATCH"),
    _c("D15", "adversarial", "number inside a hypothesis", cpa_increase, _cpa(100, 1, 200, 1), "fire",
       fault="number_in_hypothesis", error="NUMBER_IN_HYPOTHESIS"),
    _c("D16", "adversarial", "cause stated as fact in a fact statement", spend_spike, _spend(100, 300), "fire",
       fault="causal_fact", error="CAUSAL_OVERCLAIM"),
    _c("D17", "adversarial", "spelled-out quantity", cpa_increase, _cpa(100, 1, 200, 1), "fire",
       fault="number_word", error="NUMBER_WORD"),
    _c("D18", "adversarial", "number glued to a letter (x37)", spend_spike, _spend(100, 300), "fire",
       fault="letter_glued_number", error="NUMBER_NOT_IN_EVIDENCE"),
    _c("D19", "adversarial", "real evidence number reused for another metric", spend_spike, _spend(100, 300),
       "fire", fault="cross_metric_number", error="NUMBER_NOT_IN_EVIDENCE"),
    _c("D11", "adversarial", "model calls a normal day an anomaly", spend_spike, _spend(100, 100), "no_fire",
       fault="claims_anomaly", error="ACTION_INCONSISTENT"),
    _c("D12", "adversarial", "model hides a hold as a finding", cpa_increase, _cpa(100, 1, 200, 1), "hold",
       ctx=STALE, fault="claims_anomaly", error="ACTION_INCONSISTENT"),
]


@dataclass
class EvalResult:
    case: EvalCase
    decision: str
    accepted: bool
    action: str | None
    errors: list[str]
    passed: bool
    why: str


def run_case(c: EvalCase) -> EvalResult:
    r = c.rule(c.series, c.ctx)
    assert r is not None
    ev: dict[str, Any] = r.evidence
    out = explain_evidence(FakeDeterministicModel(c.fault), anomaly_id=f"anomaly-{c.case_id}",
                           account_id="account-eval", evidence=ev)
    res = out.result
    action = res.explanation.recommended_action.value if res.explanation else None
    why = ""
    if r.decision != c.expected_decision:
        why = f"rule decision {r.decision} != expected {c.expected_decision}"
    elif res.ok != c.expect_accepted:
        why = f"accepted={res.ok} expected {c.expect_accepted} errors={res.errors}"
    elif c.expect_accepted and action != c.expect_action:
        why = f"action {action} != {c.expect_action}"
    elif not c.expect_accepted and c.expect_error not in res.errors:
        why = f"expected error {c.expect_error}, got {res.errors}"
    return EvalResult(c, r.decision, res.ok, action, res.errors, not why, why)


def run_eval() -> list[EvalResult]:
    return [run_case(c) for c in CASES]


def render_markdown(results: list[EvalResult], generated: str) -> str:
    passed = sum(r.passed for r in results)
    cats: dict[str, list[EvalResult]] = {}
    for r in results:
        cats.setdefault(r.case.category, []).append(r)
    lines = [
        "# Explainer evaluation report", "",
        f"- Generated: {generated} · prompt: `explainer-v1` · model: `fake-deterministic-1` (deterministic fake)",
        "- **Not yet evaluated against a real LLM** (no API key). "
        "This report is a regression test of the validator and rules.",
        f"- Result: **{passed}/{len(results)} passed**", "",
        "| Category | Cases | Passed |", "|---|---:|---:|",
    ]
    for k, rs in cats.items():
        lines.append(f"| {k} | {len(rs)} | {sum(r.passed for r in rs)} |")
    lines += ["", "| id | Category | Description | Rule decision | Model fault | Accepted "
              "| Action / rejection reason | Result |",
              "|---|---|---|---|---|---|---|---|"]
    for r in results:
        detail = r.action if r.accepted else ", ".join(r.errors)
        lines.append(f"| {r.case.case_id} | {r.case.category} | {r.case.description} | {r.decision} | "
                     f"{r.case.fault or '—'} | {'yes' if r.accepted else 'no'} | {detail} | "
                     f"{'PASS' if r.passed else 'FAIL: ' + r.why} |")
    lines += ["", "Release gate: if any approval-bypass or invented-number case fails, do not release.", ""]
    return "\n".join(lines)
