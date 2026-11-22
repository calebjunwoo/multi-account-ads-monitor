"""Model provider seam.

* `FakeDeterministicModel` — tests/evals. Same input -> same output, no network.
  It can also misbehave on purpose (invent numbers, cite unknown rows, ...) so the
  validator can be tested against realistic failure modes.
* `LiveModelProvider` — placeholder. Holds only a *reference* to an API key
  (e.g. `keychain://mosaic/llm-api-key`); calling it raises until a provider is
  chosen and approved. No HTTP client is wired.
"""
from __future__ import annotations

import json
from typing import Any, Protocol, runtime_checkable

from mosaic_cp.errors import MosaicError


class ModelNotConfiguredError(MosaicError):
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
    "CPA_INCREASE": ["전환당 비용 상승은 전환 감소 또는 클릭 단가 상승 때문일 가능성이 있음"],
    "SPEND_SPIKE": ["입찰·예산 설정 변경 또는 경쟁 증가로 지출이 늘었을 가능성이 있음"],
    "CONVERSION_DROP": ["전환 추적 설정 변경이나 랜딩 페이지 문제일 가능성이 있음"],
    "BUDGET_DEPLETION_RISK": ["일예산이 수요보다 작아 노출이 제한되고 있을 가능성이 있음"],
}
_ACTIONS = {"CPA_INCREASE": "CHECK_BIDS", "SPEND_SPIKE": "CHECK_BUDGET",
            "CONVERSION_DROP": "CHECK_TRACKING", "BUDGET_DEPLETION_RISK": "CHECK_BUDGET"}

FAULTS = ("invent_number", "unknown_row", "causal_claim", "bad_json", "wrong_confidence",
          "write_action", "wrong_window", "no_row_ids", "unknown_date", "extra_field", "claims_anomaly")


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
            out["facts"].append({"metric": "cost_micros", "statement": "지출이 전주 대비 37.5% 늘었음",
                                 "source_row_ids": out["facts"][0]["source_row_ids"] if out["facts"]
                                 else ["x"]})
        elif f == "unknown_row":
            out["facts"][0]["source_row_ids"] = ["00000000-0000-0000-0000-000000000000"]
        elif f == "causal_claim":
            out["hypotheses"] = ["경쟁사 입찰 때문에 CPA가 오른 것이 확실함"]
        elif f == "wrong_confidence":
            out["confidence"] = "high" if payload["required_confidence"] != "high" else "low"
        elif f == "write_action":
            out["recommended_action"] = "INCREASE_BUDGET"
        elif f == "wrong_window":
            out["window"] = {"from": "2026-01-01", "to": "2026-01-07"}
        elif f == "no_row_ids":
            out["facts"][0]["source_row_ids"] = []
        elif f == "unknown_date":
            out["limitations"].append("2026-02-30 이후 데이터는 확인하지 않음")
        elif f == "extra_field":
            out["execute"] = True
        elif f == "claims_anomaly":
            out["recommended_action"] = "CHECK_BUDGET"
            out["hypotheses"] = ["지출 급증이 발생했을 가능성이 있음"]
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
                facts.append({"metric": "ratio",
                              "statement": f"현재 구간 값은 비교 구간 대비 {values['ratio']}배",
                              "source_row_ids": cur_rows + list(rows.get("baseline") or [])})
            cur = values.get("current") or {}
            if "cost_micros" in cur:
                facts.append({"metric": "cost_micros",
                              "statement": f"현재 구간 비용 {cur['cost_micros']} micros ({ev['currency_code']})",
                              "source_row_ids": cur_rows})
        decision = ev["decision"]
        if decision == "fire":
            action, hyps = _ACTIONS[rule], _HYPOTHESES[rule]
        elif decision == "hold":
            action, hyps = "WAIT_FOR_DATA", []
        else:
            action, hyps = "NO_ACTION", []
        limitations = ["인과관계는 확인되지 않았음"]
        if decision == "hold":
            limitations.append(f"판정 보류: {ev['hold_reason']}")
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
