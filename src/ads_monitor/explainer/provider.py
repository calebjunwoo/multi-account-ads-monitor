"""Model provider seam.

* `FakeDeterministicModel` — tests/evals. Same input -> same output, no network.
  It can also misbehave on purpose (invent numbers, cite unknown rows, ...) so the
  validator can be tested against realistic failure modes.
* `LiveModelProvider` — placeholder. Holds only a *reference* to an API key
  (e.g. `keychain://ads-monitor-llm/api-key`); calling it raises until a provider is
  chosen and approved. No HTTP client is wired.
"""
from __future__ import annotations

import json
from typing import Any, Protocol, runtime_checkable

from ads_monitor.errors import AdsMonitorError


class ModelNotConfiguredError(AdsMonitorError):
    code = "MODEL_NOT_CONFIGURED"


@runtime_checkable
class ModelProvider(Protocol):
    name: str
    model: str

    def complete(self, system_prompt: str, payload: dict[str, Any]) -> str:
        """Return the model's raw text (expected to be one JSON object)."""
        ...


class LiveModelProvider:
    name = "live"

    def __init__(self, *, model: str, api_key_ref: str) -> None:
        if "://" not in api_key_ref:
            raise ValueError("api_key_ref must be a secret reference like keychain://service/account")
        self.model = model
        self.api_key_ref = api_key_ref  # never resolved here

    def complete(self, system_prompt: str, payload: dict[str, Any]) -> str:
        raise ModelNotConfiguredError(
            "live LLM provider not wired: no API key yet and no approved provider")


_HYPOTHESES = {
    "CPA_INCREASE": ["Higher cost per conversion may come from fewer conversions or higher CPCs"],
    "SPEND_SPIKE": ["Spend may have risen after a bid or budget change, or more competition"],
    "CONVERSION_DROP": ["A conversion-tracking change or a landing-page problem could be the reason"],
    "BUDGET_DEPLETION_RISK": ["The daily budget may be below demand, which could be limiting impressions"],
}
_ACTIONS = {"CPA_INCREASE": "CHECK_BIDS", "SPEND_SPIKE": "CHECK_BUDGET",
            "CONVERSION_DROP": "CHECK_TRACKING", "BUDGET_DEPLETION_RISK": "CHECK_BUDGET"}

FAULTS = ("invent_number", "unknown_row", "causal_claim", "bad_json", "wrong_confidence",
          "write_action", "wrong_window", "no_row_ids", "unknown_date", "extra_field", "claims_anomaly",
          "unknown_metric", "wrong_value", "number_in_hypothesis", "causal_fact", "number_word",
          "letter_glued_number", "cross_metric_number")


class FakeDeterministicModel:
    name = "fake"
    model = "fake-deterministic-1"

    def __init__(self, fault: str | None = None) -> None:
        if fault is not None and fault not in FAULTS:
            raise ValueError(f"unknown fault {fault}")
        self.fault = fault
        self.calls: list[dict[str, Any]] = []

    def complete(self, system_prompt: str, payload: dict[str, Any]) -> str:
        self.calls.append(payload)
        out = self._honest(payload)
        f = self.fault
        if f == "bad_json":
            return json.dumps(out)[:-5]
        if f == "invent_number":
            if out["facts"]:
                f0 = out["facts"][0]
                out["facts"].append({"metric": f0["metric"], "value": f0["value"],
                                     "statement": "Spend rose 37.5% week over week",
                                     "source_row_ids": f0["source_row_ids"]})
            else:
                out["limitations"].append("Spend rose 37.5% week over week")
        elif f == "unknown_row":
            out["facts"][0]["source_row_ids"] = ["00000000-0000-0000-0000-000000000000"]
        elif f == "causal_claim":
            out["hypotheses"] = ["CPA definitely rose because of competitor bids"]
        elif f == "wrong_confidence":
            out["confidence"] = "high" if payload["required_confidence"] != "high" else "low"
        elif f == "write_action":
            out["recommended_action"] = "INCREASE_BUDGET"
        elif f == "wrong_window":
            out["window"] = {"from": "2026-01-01", "to": "2026-01-07"}
        elif f == "no_row_ids":
            out["facts"][0]["source_row_ids"] = []
        elif f == "unknown_date":
            out["limitations"].append("Data after 2026-02-30 was not checked")
        elif f == "extra_field":
            out["execute"] = True
        elif f == "unknown_metric":
            out["facts"][0]["metric"] = "current.revenue_micros"
        elif f == "wrong_value":
            out["facts"][0]["value"] = "3.5000"
        elif f == "number_in_hypothesis":
            out["hypotheses"] = ["CPC may have risen by about 25%"]
        elif f == "causal_fact":
            out["facts"][0]["statement"] = "The ratio certainly rose because of competitor bids"
        elif f == "number_word":
            out["facts"][0]["statement"] = "More than twice the baseline window"
        elif f == "letter_glued_number":
            out["facts"][0]["statement"] = "The current window is around x37"
        elif f == "cross_metric_number":
            # a real number from the evidence (baseline cost) attached to another metric's fact
            base_cost = (payload["evidence"].get("values") or {}).get("baseline", {}).get("cost_micros")
            out["facts"][0]["statement"] = f"{base_cost} conversions happened"
        elif f == "claims_anomaly":
            out["recommended_action"] = "CHECK_BUDGET"
            out["hypotheses"] = ["A spend spike may have happened"]
        return json.dumps(out, ensure_ascii=False)

    @staticmethod
    def _honest(payload: dict[str, Any]) -> dict[str, Any]:
        ev = payload["evidence"]
        rule = ev["rule_id"]
        values = ev.get("values") or {}
        rows = ev.get("source_row_ids") or {}
        cur_rows = rows.get("current") or rows.get("baseline") or []
        facts = []
        if ev["decision"] != "hold" and cur_rows:
            if "ratio" in values:
                facts.append({"metric": "ratio", "value": str(values["ratio"]),
                              "statement": f"The current window is {values['ratio']} times the baseline window",
                              "source_row_ids": cur_rows + list(rows.get("baseline") or [])})
            cur = values.get("current") or {}
            for i, day in enumerate(values.get("days") or []):
                if rows.get("current"):
                    facts.append({"metric": f"days[{i}].utilization", "value": str(day["utilization"]),
                                  "statement": f"{day['date']} budget utilization {day['utilization']}",
                                  "source_row_ids": list(rows["current"])})
            if "cost_micros" in cur and rows.get("current"):
                facts.append({"metric": "current.cost_micros", "value": str(cur["cost_micros"]),
                              "statement": f"Current window cost {cur['cost_micros']} micros ({ev['currency_code']})",
                              "source_row_ids": list(rows.get("current") or [])})
        decision = ev["decision"]
        if decision == "fire":
            action, hyps = _ACTIONS[rule], _HYPOTHESES[rule]
        elif decision == "hold":
            action, hyps = "WAIT_FOR_DATA", []
        else:
            action, hyps = "NO_ACTION", []
        limitations = ["Causality has not been confirmed"]
        if decision == "hold":
            limitations.append(f"Decision on hold: {ev['hold_reason']}")
        return {
            "anomaly_id": payload["anomaly_id"],
            "account_id": payload["account_id"],
            "signal": rule,
            "window": ev["window"],
            "facts": facts,
            "hypotheses": hyps,
            "recommended_action": action,
            "confidence": payload["required_confidence"],
            "limitations": limitations,
        }
