"""Internal API (W1/W2 subset of the plan's §5 contract).

Auth is a **dev-only placeholder**: X-Tenant-Id + X-User-Id headers, checked
against memberships. Real authentication (session/OIDC) is W5 work.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from mosaic_cp import repository, review
from mosaic_cp.config import Settings, get_settings
from mosaic_cp.connectors.base import ReadOnlyAdsConnector
from mosaic_cp.db import assert_rls_effective, make_engine, tenant_tx
from mosaic_cp.detection.service import run_detection
from mosaic_cp.errors import DataValidationError, TenantScopeError
from mosaic_cp.explainer.provider import (
    FakeDeterministicModel,
    LiveModelProvider,
    ModelNotConfiguredError,
    ModelProvider,
)
from mosaic_cp.explainer.service import analyze_anomaly
from mosaic_cp.freshness import freshness
from mosaic_cp.sync import run_sync

SYNC_ROLES = {"owner", "operator"}
ANOMALY_STATUSES = {"open", "acknowledged", "dismissed", "resolved"}


class Principal(BaseModel):
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    role: str


class SubmitRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class DecisionRequest(BaseModel):
    verdict: str
    reason: str = Field(min_length=1, max_length=2000)


class DetectRequest(BaseModel):
    as_of: date | None = None  # account-local date; default = today in the account timezone


class SyncRequest(BaseModel):
    account_id: uuid.UUID
    date_from: date = Field(alias="from")
    date_to: date = Field(alias="to")
    idempotency_key: str = Field(min_length=1, max_length=200)


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    connector: ReadOnlyAdsConnector | None = None,
    clock: Callable[[], datetime] | None = None,
    model_provider: ModelProvider | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if settings.write_enabled:  # belt and braces; Settings already rejects it
        raise RuntimeError("write paths must be disabled in the MVP")
    if connector is None:
        if settings.ads_connector != "mock":
            raise RuntimeError("only the mock connector is wired in W1")
        from mosaic_cp.connectors.mock_google_ads import sample_connector
        connector = sample_connector()

    app = FastAPI(title="Mosaic Control Plane", version="0.1.0")
    app.state.settings = settings
    app.state.engine = engine or make_engine(settings)
    app.state.connector = connector
    if model_provider is None:
        if settings.explainer_provider == "fake":
            model_provider = FakeDeterministicModel()
        else:
            model_provider = LiveModelProvider(model=settings.llm_model or "unset",
                                               api_key_ref=settings.llm_api_key_ref)
    app.state.model_provider = model_provider
    fake_on_live = model_provider.name == "fake" and getattr(connector, "source_name", "") != "mock_google_ads"
    now = clock or (lambda: datetime.now(UTC))
    role = settings.db_app_role or None
    assert_rls_effective(app.state.engine, role)

    def principal(
        request: Request,
        x_tenant_id: Annotated[uuid.UUID, Header()],
        x_user_id: Annotated[uuid.UUID, Header()],
    ) -> Principal:
        if not settings.dev_header_auth:
            raise HTTPException(401, "authentication not configured (dev header auth is off)")
        with tenant_tx(request.app.state.engine, x_tenant_id, role) as conn:
            r = repository.get_role(conn, x_tenant_id, x_user_id)
        if r is None:
            # Same response whether the tenant exists or not.
            raise HTTPException(403, "no membership in tenant")
        return Principal(tenant_id=x_tenant_id, user_id=x_user_id, role=r)

    P = Annotated[Principal, Depends(principal)]

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        with app.state.engine.connect() as c:
            c.execute(text("SELECT 1"))
        return {"status": "ok", "write_enabled": False, "connector": connector.source_name}

    @app.get("/api/v1/accounts")
    def list_accounts(p: P) -> list[dict[str, Any]]:
        with tenant_tx(app.state.engine, p.tenant_id, role) as conn:
            accounts = repository.list_accounts(conn, p.tenant_id)
            for a in accounts:
                a["freshness"] = freshness(conn, p.tenant_id, a["id"], now())
            return accounts

    @app.get("/api/v1/accounts/{account_id}/metrics")
    def metrics(
        p: P,
        account_id: uuid.UUID,
        date_from: Annotated[date, Query(alias="from")],
        date_to: Annotated[date, Query(alias="to")],
    ) -> dict[str, Any]:
        if date_from > date_to:
            raise HTTPException(422, "from must be <= to")
        with tenant_tx(app.state.engine, p.tenant_id, role) as conn:
            acct = repository.get_account(conn, p.tenant_id, account_id)
            if acct is None:
                raise HTTPException(404, "account not found")
            rows = repository.get_metrics(conn, p.tenant_id, account_id, date_from, date_to)
            fresh = freshness(conn, p.tenant_id, account_id, now())
        for r in rows:  # JSON-safe: int64 micros stay ints, ratios as strings
            r["conversions"] = str(r["conversions"])
            r["conversion_value"] = str(r["conversion_value"])
        return {
            "account_id": str(account_id),
            "currency_code": acct["currency_code"],
            "timezone": acct["timezone"],
            "date_basis": "account_local_date",
            "cost_unit": "micros",
            "freshness": fresh,
            "rows": rows,
        }

    @app.post("/api/v1/sync-runs")
    def create_sync_run(p: P, body: SyncRequest) -> dict[str, Any]:
        if p.role not in SYNC_ROLES:
            raise HTTPException(403, "only owner/operator may start a sync")
        try:
            res = run_sync(app.state.engine, app.state.connector, tenant_id=p.tenant_id,
                           account_id=body.account_id, date_from=body.date_from,
                           date_to=body.date_to, idempotency_key=body.idempotency_key,
                           app_role=role, actor_id=str(p.user_id))
        except TenantScopeError:
            raise HTTPException(404, "account not found") from None
        except DataValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in res.__dict__.items()}

    @app.post("/api/v1/accounts/{account_id}/detect")
    def detect(p: P, account_id: uuid.UUID, body: DetectRequest | None = None) -> dict[str, Any]:
        if p.role not in SYNC_ROLES:
            raise HTTPException(403, "only owner/operator may run detection")
        try:
            out = run_detection(app.state.engine, tenant_id=p.tenant_id, account_id=account_id,
                                app_role=role, now_utc=now(), as_of=body.as_of if body else None,
                                actor_id=str(p.user_id))
        except TenantScopeError:
            raise HTTPException(404, "account not found") from None
        return {"detection_run_id": str(out.detection_run_id), "as_of": out.as_of.isoformat(),
                "new_anomaly_ids": [str(i) for i in out.new_anomaly_ids], "results": out.results}

    def _anomaly_row(r: Any) -> dict[str, Any]:
        d = dict(r)
        d["evidence"] = d.pop("evidence_json")
        return d

    _ANOMALY_SQL = """SELECT a.id, a.account_id, a.campaign_id, c.provider_campaign_id, a.rule_id,
                             a.rule_version, a.window_from, a.window_to, a.baseline_from,
                             a.baseline_to, a.severity, a.status, a.detected_at, a.evidence_json
                      FROM anomalies a
                      LEFT JOIN campaigns c ON c.tenant_id = a.tenant_id AND c.id = a.campaign_id
                      WHERE a.tenant_id = :t"""

    @app.get("/api/v1/anomalies")
    def list_anomalies(
        p: P,
        status: Annotated[str | None, Query()] = "open",
        account_id: Annotated[uuid.UUID | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[dict[str, Any]]:
        if status is not None and status not in ANOMALY_STATUSES:
            raise HTTPException(422, f"status must be one of {sorted(ANOMALY_STATUSES)}")
        sql = _ANOMALY_SQL
        params: dict[str, Any] = {"t": p.tenant_id, "l": limit}
        if status:
            sql += " AND a.status = :s"
            params["s"] = status
        if account_id:
            sql += " AND a.account_id = :a"
            params["a"] = account_id
        sql += """ ORDER BY CASE a.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1
                   WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, a.detected_at DESC LIMIT :l"""
        with tenant_tx(app.state.engine, p.tenant_id, role) as conn:
            return [_anomaly_row(r) for r in conn.execute(text(sql), params).mappings()]

    @app.get("/api/v1/anomalies/{anomaly_id}")
    def get_anomaly(p: P, anomaly_id: uuid.UUID) -> dict[str, Any]:
        with tenant_tx(app.state.engine, p.tenant_id, role) as conn:
            r = conn.execute(text(_ANOMALY_SQL + " AND a.id = :id"),
                             {"t": p.tenant_id, "id": anomaly_id}).mappings().first()
        if r is None:
            raise HTTPException(404, "anomaly not found")
        return _anomaly_row(r)

    @app.post("/api/v1/anomalies/{anomaly_id}/analyze")
    def analyze(p: P, anomaly_id: uuid.UUID) -> dict[str, Any]:
        if p.role not in SYNC_ROLES:
            raise HTTPException(403, "only owner/operator may request an analysis")
        if fake_on_live:
            raise HTTPException(503, "fake explainer model is not allowed on live account data")
        try:
            out = analyze_anomaly(app.state.engine, app.state.model_provider, tenant_id=p.tenant_id,
                                  anomaly_id=anomaly_id, app_role=role, user_id=p.user_id, now_utc=now())
        except TenantScopeError:
            raise HTTPException(404, "anomaly not found") from None
        except ModelNotConfiguredError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"analysis_id": str(out.analysis_id), "status": out.status, "errors": out.errors,
                "explanation": out.explanation,
                "proposal_id": str(out.proposal_id) if out.proposal_id else None,
                "model": f"{app.state.model_provider.name}:{app.state.model_provider.model}"}

    @app.get("/api/v1/anomalies/{anomaly_id}/analyses")
    def list_analyses(p: P, anomaly_id: uuid.UUID) -> list[dict[str, Any]]:
        with tenant_tx(app.state.engine, p.tenant_id, role) as conn:
            return [dict(r) for r in conn.execute(
                text("""SELECT id, provider, model, prompt_version, status, errors, output_json,
                               required_confidence, created_at
                        FROM analyses WHERE tenant_id = :t AND anomaly_id = :a ORDER BY created_at DESC"""),
                {"t": p.tenant_id, "a": anomaly_id}).mappings()]

    def _review_call(fn, **kw):
        try:
            return fn(app.state.engine, tenant_id=kw.pop("tenant_id"), app_role=role, now_utc=now(), **kw)
        except review.ReviewError as exc:
            raise HTTPException(exc.http_status, {"code": exc.code, "message": str(exc)}) from exc

    @app.get("/api/v1/proposals")
    def list_proposals(p: P, status: Annotated[str | None, Query()] = None,
                       limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[dict[str, Any]]:
        return _review_call(review.list_proposals, tenant_id=p.tenant_id, status=status, limit=limit)

    @app.get("/api/v1/proposals/{proposal_id}")
    def get_proposal(p: P, proposal_id: uuid.UUID) -> dict[str, Any]:
        return _review_call(review.get_proposal, tenant_id=p.tenant_id, proposal_id=proposal_id)

    @app.post("/api/v1/proposals/{proposal_id}/submit")
    def submit_proposal(p: P, proposal_id: uuid.UUID, body: SubmitRequest | None = None) -> dict[str, Any]:
        return _review_call(review.submit, tenant_id=p.tenant_id, proposal_id=proposal_id, user_id=p.user_id,
                            role=p.role, note=body.note if body else None)

    @app.post("/api/v1/proposals/{proposal_id}/decision")
    def decide_proposal(p: P, proposal_id: uuid.UUID, body: DecisionRequest) -> dict[str, Any]:
        return _review_call(review.decide, tenant_id=p.tenant_id, proposal_id=proposal_id, user_id=p.user_id,
                            role=p.role, verdict=body.verdict, reason=body.reason)

    @app.get("/api/v1/audit-events")
    def audit_events(p: P, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[dict[str, Any]]:
        with tenant_tx(app.state.engine, p.tenant_id, role) as conn:
            rows = conn.execute(
                text("""SELECT seq, actor_type, actor_id, event_type, resource_type, resource_id,
                               payload, event_hash, happened_at
                        FROM audit_events WHERE tenant_id = :t ORDER BY seq DESC LIMIT :l"""),
                {"t": p.tenant_id, "l": limit},
            ).mappings()
            return [dict(r) for r in rows]

    @app.post("/api/v1/execution-requests", status_code=403)
    def execution_requests(p: P) -> dict[str, str]:
        # Exists only so the disabled write path is explicit and testable.
        raise HTTPException(403, "execution is disabled in the MVP (P1 gate not approved)")

    return app


def app_factory() -> FastAPI:  # uvicorn --factory mosaic_cp.api.main:app_factory
    return create_app()
