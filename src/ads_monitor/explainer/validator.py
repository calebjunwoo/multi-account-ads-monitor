"""Deterministic validator for model output. The model never gets the last word:

1. SCHEMA_INVALID          — not one JSON object matching `Explanation` (extra keys, unknown action...)
2. ID_MISMATCH / SIGNAL_MISMATCH / WINDOW_MISMATCH — must echo the anomaly it was given
3. UNKNOWN_METRIC / FACT_VALUE_MISMATCH — each fact names a path in evidence.values and
                             repeats exactly the value stored there
4. UNKNOWN_ROW_ID          — cited row ids must belong to the part of the evidence the metric
                             comes from (current / baseline)
5. NUMBER_NOT_IN_EVIDENCE  — numbers in a fact statement must derive from THAT fact's value;
                             numbers in limitations must derive from the evidence
   NUMBER_IN_HYPOTHESIS    — hypotheses carry no numbers at all
   NUMBER_WORD             — spelled-out quantities ("twice", "half", or the Korean equivalents) are not allowed
6. DATE_NOT_IN_EVIDENCE    — every ISO date in free text must appear in the evidence
7. CAUSAL_OVERCLAIM / HYPOTHESIS_NOT_HEDGED — causes are never stated as facts, anywhere
8. CONFIDENCE_MISMATCH     — confidence is graded by the application, the model must echo it
9. ACTION_INCONSISTENT     — fire -> a CHECK_*/REVIEW action, no_fire -> NO_ACTION,
                             hold -> WAIT_FOR_DATA and the hold reason in limitations
Accepted facts are re-rendered by the server (`render_fact`) from metric + value, so the
model's own wording is never what a reviewer relies on.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from ads_monitor.explainer.schema import Action, Explanation

_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUM = re.compile(r"(?<![\d.])-?\d[\d,]*(?:\.\d+)?")
_PATH_PART = re.compile(r"^([a-z_]+)(?:\[(\d+)\])?$")
# Korean and English forms: explanations may be generated in either language.
_NUMBER_WORDS = re.compile(r"(두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*배|절반|반토막|\b(twice|double|doubled|triple|"
                           r"tripled|half|halved|quadruple)\b", re.IGNORECASE)
_CAUSAL = ("확실", "때문이다", "때문임", "원인은", "확정", "틀림없", "분명히", "입증",
           "certainly", "definitely", "caused by", "proves", "is due to", "because of")
_HEDGE = ("가능성", "추정", "보임", "수 있", "may ", "might", "could", "possibly", "likely")
_MICROS = Decimal(1_000_000)


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    explanation: Explanation | None = None


def required_confidence(evidence: dict[str, Any]) -> str:
    """Confidence is a rule/evidence grade, not a model probability (plan §5)."""
    if evidence["decision"] != "fire":
        return "low"
    if evidence.get("severity") == "high" and not evidence.get("limitations"):
        return "high"
    return "medium"


def _walk(obj: Any, key: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, k)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, key)
    else:
        yield key, obj


def _allowed(evidence: dict[str, Any]) -> tuple[set[Decimal], set[str]]:
    nums: set[Decimal] = set()
    dates: set[str] = set()
    for key, v in _walk(evidence):
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, str) and _DATE.fullmatch(v):
            dates.add(v)
            continue
        try:
            d = Decimal(str(v))
        except InvalidOperation:
            continue
        if not d.is_finite():
            continue
        nums.add(d)
        if "micros" in key:
            nums.add(d / _MICROS)                     # currency units
        if key in ("ratio", "clicks_ratio", "utilization"):
            nums.update({d * 100, (d - 1) * 100, (1 - d) * 100})  # %, % change
    for span in ("window", "baseline"):
        w = evidence.get(span)
        if w:
            n = (date.fromisoformat(w["to"]) - date.fromisoformat(w["from"])).days + 1
            nums.add(Decimal(n))
    return nums, dates


def _matches(n: Decimal, allowed: set[Decimal]) -> bool:
    exp = n.as_tuple().exponent
    places = -exp if isinstance(exp, int) and exp < 0 else 0
    q = Decimal(1).scaleb(-places)
    return any(a.quantize(q) == n for a in allowed if abs(a) < Decimal(10) ** 24)


def resolve(values: Any, path: str) -> tuple[bool, Any]:
    cur = values
    for part in path.split("."):
        m = _PATH_PART.match(part)
        if not m or not isinstance(cur, dict) or m.group(1) not in cur:
            return False, None
        cur = cur[m.group(1)]
        if m.group(2) is not None:
            i = int(m.group(2))
            if not isinstance(cur, list) or i >= len(cur):
                return False, None
            cur = cur[i]
    return True, cur


def _same_number(text_value: str, v: Any) -> bool:
    try:
        return Decimal(text_value.replace(",", "")) == Decimal(str(v))
    except InvalidOperation:
        return False


def _derived(path: str, v: Any) -> set[Decimal]:
    d = Decimal(str(v))
    out = {d}
    leaf = path.split(".")[-1].split("[")[0]
    if "micros" in leaf:
        out.add(d / _MICROS)
    if leaf in ("ratio", "clicks_ratio", "utilization"):
        out |= {d * 100, (d - 1) * 100, (1 - d) * 100}
    return out


def _span_days(evidence: dict[str, Any]) -> set[Decimal]:
    out = set()
    for span in ("window", "baseline"):
        w = evidence.get(span)
        if w:
            out.add(Decimal((date.fromisoformat(w["to"]) - date.fromisoformat(w["from"])).days + 1))
    return out


def _scan(text_: str, allowed: set[Decimal], dates: set[str]) -> set[str]:
    errs = set()
    for m in _DATE.finditer(text_):
        if m.group(0) not in dates:
            errs.add("DATE_NOT_IN_EVIDENCE")
    for m in _NUM.finditer(_DATE.sub(" ", text_)):
        try:
            n = Decimal(m.group(0).replace(",", ""))
        except InvalidOperation:
            errs.add("NUMBER_NOT_IN_EVIDENCE")
            continue
        if not _matches(n, allowed):
            errs.add("NUMBER_NOT_IN_EVIDENCE")
    if _NUMBER_WORDS.search(text_):
        errs.add("NUMBER_WORD")
    return errs


_LABELS = {"cost_micros": "cost (micros)", "conversions": "conversions", "clicks": "clicks", "ratio": "ratio",
           "clicks_ratio": "clicks ratio", "utilization": "budget utilization", "cpa_micros": "CPA (micros)",
           "avg_daily_cost_micros": "avg daily cost (micros)", "expected_conversions_in_window": "expected conversions",
           "daily_budget_micros": "daily budget (micros)", "days_at_or_above_warn": "days at or above threshold"}


def render_fact(metric: str, value: str, currency: str) -> str:
    """Server-side wording for an accepted fact (the model's statement is not reused)."""
    parts = metric.split(".")
    scope = {"current": "current", "baseline": "baseline", "days": "daily"}.get(parts[0].split("[")[0], "")
    leaf = parts[-1].split("[")[0]
    unit = f" {currency}" if "micros" in leaf else ""
    return f"{scope + ' ' if scope else ''}{_LABELS.get(leaf, leaf)} = {value}{unit}"


def validate(raw: str, *, anomaly_id: str, account_id: str, evidence: dict[str, Any]) -> ValidationResult:
    try:
        data = json.loads(raw)
        exp = Explanation.model_validate(data)
    except (json.JSONDecodeError, ValidationError, TypeError):
        return ValidationResult(False, ["SCHEMA_INVALID"], None)

    errors: list[str] = []
    if exp.anomaly_id != anomaly_id or exp.account_id != account_id:
        errors.append("ID_MISMATCH")
    if exp.signal != evidence["rule_id"]:
        errors.append("SIGNAL_MISMATCH")
    if (exp.window.from_, exp.window.to) != (evidence["window"]["from"], evidence["window"]["to"]):
        errors.append("WINDOW_MISMATCH")

    rows = evidence.get("source_row_ids") or {}
    values = evidence.get("values") or {}
    nums, dates = _allowed(evidence)
    spans = _span_days(evidence)
    errs: set[str] = set()

    for f in exp.facts:
        found, v = resolve(values, f.metric)
        if not found or isinstance(v, (dict, list)) or v is None:
            errs.add("UNKNOWN_METRIC")
            continue
        if not _same_number(f.value, v):
            errs.add("FACT_VALUE_MISMATCH")
        part = f.metric.split(".")[0].split("[")[0]
        scope = set(rows.get(part, [])) if part in ("current", "baseline") else \
            {r for p in rows.values() for r in p}
        if part == "days":
            scope = set(rows.get("current", []))
        if any(r not in scope for r in f.source_row_ids):
            errs.add("UNKNOWN_ROW_ID")
        own = _derived(f.metric, v) | spans
        errs |= _scan(f.statement, own, dates)

    for h in exp.hypotheses:
        if _NUM.search(_DATE.sub(" ", h)) or _DATE.search(h):
            errs.add("NUMBER_IN_HYPOTHESIS")
        if _NUMBER_WORDS.search(h):
            errs.add("NUMBER_WORD")
    for t in exp.limitations:
        errs |= _scan(t, nums, dates)

    free = [f.statement for f in exp.facts] + list(exp.hypotheses) + list(exp.limitations)
    low = [t.lower() for t in free]
    if any(c in t for t in low for c in _CAUSAL):
        errs.add("CAUSAL_OVERCLAIM")
    elif any(not any(k in h.lower() for k in _HEDGE) for h in exp.hypotheses):
        errs.add("HYPOTHESIS_NOT_HEDGED")
    # keep a stable order for reports
    errors.extend(sorted(errs))

    if exp.confidence.value != required_confidence(evidence):
        errors.append("CONFIDENCE_MISMATCH")

    decision = evidence["decision"]
    act = exp.recommended_action
    if decision == "fire" and act in (Action.WAIT_FOR_DATA, Action.NO_ACTION):
        errors.append("ACTION_INCONSISTENT")
    elif decision == "no_fire" and (act != Action.NO_ACTION or exp.hypotheses):
        errors.append("ACTION_INCONSISTENT")
    elif decision == "hold" and (act != Action.WAIT_FOR_DATA
                                 or not any(evidence.get("hold_reason", "") in x for x in exp.limitations)):
        errors.append("ACTION_INCONSISTENT")

    return ValidationResult(not errors, errors, exp if not errors else None)
