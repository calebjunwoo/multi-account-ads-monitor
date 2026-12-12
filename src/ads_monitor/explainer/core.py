from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from ads_monitor.audit import canonical
from ads_monitor.explainer.prompt import SYSTEM_PROMPT, build_payload
from ads_monitor.explainer.provider import ModelProvider
from ads_monitor.explainer.validator import ValidationResult, validate


@dataclass
class ExplainOutcome:
    payload: dict[str, Any]
    input_hash: str
    raw: str
    result: ValidationResult


def explain_evidence(provider: ModelProvider, *, anomaly_id: str, account_id: str,
                     evidence: dict[str, Any]) -> ExplainOutcome:
    payload = build_payload(anomaly_id=anomaly_id, account_id=account_id, evidence=evidence)
    input_hash = hashlib.sha256((SYSTEM_PROMPT + canonical(payload)).encode()).hexdigest()
    raw = provider.complete(SYSTEM_PROMPT, payload)
    return ExplainOutcome(payload, input_hash, raw,
                          validate(raw, anomaly_id=anomaly_id, account_id=account_id, evidence=evidence))
