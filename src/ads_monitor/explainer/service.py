"""Explain a stored anomaly, persist the analysis, and draft a proposal when valid.

A proposal is a *review checklist item*, never an executable command: diff_json says
which area to check and carries `"account_changes": false`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, text

from ads_monitor import audit
from ads_monitor.db import tenant_tx
from ads_monitor.errors import TenantScopeError
from ads_monitor.explainer.core import explain_evidence
from ads_monitor.explainer.provider import ModelProvider
from ads_monitor.explainer.schema import PROMPT_VERSION
from ads_monitor.explainer.validator import render_fact

PROPOSAL_TTL = timedelta(days=7)
_RISK = {"high": "high", "critical": "high", "medium": "medium"}


@dataclass
class AnalysisOutcome:
    analysis_id: uuid.UUID
    status: str
    errors: list[str]
    explanation: dict[str, Any] | None
    proposal_id: uuid.UUID | None


def analyze_anomaly(engine: Engine, provider: ModelProvider, *, tenant_id: uuid.UUID, anomaly_id: uuid.UUID,
                    app_role: str | None, user_id: uuid.UUID, now_utc: datetime | None = None) -> AnalysisOutcome:
    now_utc = now_utc or datetime.now(UTC)
    with tenant_tx(engine, tenant_id, app_role) as conn:
        a = conn.execute(text("""SELECT id, account_id, severity, evidence_json FROM anomalies
                                 WHERE tenant_id = :t AND id = :id"""),
                         {"t": tenant_id, "id": anomaly_id}).mappings().first()
    if a is None:
        raise TenantScopeError("anomaly not found in this tenant")

    # model call outside any DB transaction
    out = explain_evidence(provider, anomaly_id=str(a["id"]), account_id=str(a["account_id"]),
                           evidence=a["evidence_json"])
    res = out.result
    exp = res.explanation.model_dump(mode="json", by_alias=True) if res.explanation else None

    with tenant_tx(engine, tenant_id, app_role) as conn:
        analysis_id = conn.execute(
            text("""INSERT INTO analyses (tenant_id, anomaly_id, provider, model, prompt_version, input_hash,
                        output_text, output_json, status, errors, required_confidence, created_by)
                    VALUES (:t, :an, :p, :m, :pv, :h, :raw, CAST(:out AS jsonb), :s, CAST(:e AS jsonb),
                        :rc, :by) RETURNING id"""),
            {"t": tenant_id, "an": anomaly_id, "p": provider.name, "m": provider.model, "pv": PROMPT_VERSION,
             "h": out.input_hash, "raw": out.raw[:20000],
             "out": audit.canonical(exp) if exp else None,
             "s": "validated" if res.ok else "rejected", "e": audit.canonical(res.errors),
             "rc": out.payload["required_confidence"], "by": str(user_id)},
        ).scalar_one()
        proposal_id = None
        if res.ok and exp and a["evidence_json"]["decision"] == "fire":
            # server-rendered facts; the model's own wording is not reused in the proposal
            cur = a["evidence_json"].get("currency_code", "")
            facts = "; ".join(render_fact(f["metric"], f["value"], cur) for f in exp["facts"])
            rationale = " / ".join(filter(None, [facts, *exp["hypotheses"]])) or exp["recommended_action"]
            proposal_id = conn.execute(
                text("""INSERT INTO proposals (tenant_id, anomaly_id, analysis_id, action_type, diff_json,
                            rationale, risk_level, status, expires_at, created_by)
                        VALUES (:t, :an, :ana, :act, CAST(:diff AS jsonb), :why, :risk, 'draft', :exp, :by)
                        RETURNING id"""),
                {"t": tenant_id, "an": anomaly_id, "ana": analysis_id, "act": exp["recommended_action"],
                 "diff": audit.canonical({"type": "review_checklist", "check": exp["recommended_action"],
                                          "account_changes": False}),
                 "why": rationale[:2000], "risk": _RISK.get(a["severity"], "low"),
                 "exp": now_utc + PROPOSAL_TTL, "by": user_id},
            ).scalar_one()
        audit.append_event(conn, tenant_id=tenant_id, actor_type="ai", actor_id=f"{provider.name}:{provider.model}",
                           event_type=f"analysis.{'validated' if res.ok else 'rejected'}",
                           resource_type="anomaly", resource_id=str(anomaly_id),
                           payload={"analysis_id": str(analysis_id), "errors": res.errors,
                                    "proposal_id": str(proposal_id) if proposal_id else None,
                                    "requested_by": str(user_id)})
    return AnalysisOutcome(analysis_id, "validated" if res.ok else "rejected", res.errors, exp, proposal_id)
