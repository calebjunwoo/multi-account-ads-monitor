"""Deterministic validator for model output. The model never gets the last word:

1. SCHEMA_INVALID          — not one JSON object matching `Explanation` (extra keys, unknown action...)
2. ID_MISMATCH / SIGNAL_MISMATCH / WINDOW_MISMATCH — must echo the anomaly it was given
3. UNKNOWN_ROW_ID          — every cited row id must be in the evidence
4. NUMBER_NOT_IN_EVIDENCE  — every number in free text must be derivable from the evidence
5. DATE_NOT_IN_EVIDENCE    — every ISO date in free text must appear in the evidence
6. CAUSAL_OVERCLAIM / HYPOTHESIS_NOT_HEDGED — hypotheses are possibilities, never certainties
7. CONFIDENCE_MISMATCH     — confidence is graded by the application, the model must echo it
8. ACTION_INCONSISTENT     — fire -> a CHECK_*/REVIEW action, no_fire -> NO_ACTION,
                             hold -> WAIT_FOR_DATA and the hold reason in limitations
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from mosaic_cp.explainer.schema import Action, Explanation

_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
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


def _texts(e: Explanation) -> list[str]:
    return ([f.statement for f in e.facts] + [f.metric for f in e.facts]
            + list(e.hypotheses) + list(e.limitations))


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
    known = {r for part in rows.values() for r in part}
    if any(r not in known for f in exp.facts for r in f.source_row_ids):
        errors.append("UNKNOWN_ROW_ID")

    nums, dates = _allowed(evidence)
    bad_num = bad_date = False
    for t in _texts(exp):
        for m in _DATE.finditer(t):
            if m.group(0) not in dates:
                bad_date = True
        stripped = _DATE.sub(" ", t)
        for m in _NUM.finditer(stripped):
            try:
                n = Decimal(m.group(0).replace(",", ""))
            except InvalidOperation:
                bad_num = True
                continue
            if not _matches(n, nums):
                bad_num = True
    if bad_num:
        errors.append("NUMBER_NOT_IN_EVIDENCE")
    if bad_date:
        errors.append("DATE_NOT_IN_EVIDENCE")

    low = [h.lower() for h in exp.hypotheses]
    if any(c in h for h in low for c in _CAUSAL):
        errors.append("CAUSAL_OVERCLAIM")
    elif any(not any(k in h for k in _HEDGE) for h in low):
        errors.append("HYPOTHESIS_NOT_HEDGED")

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
