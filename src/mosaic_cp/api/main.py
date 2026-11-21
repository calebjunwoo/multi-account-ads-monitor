"""Internal API (W1/W2 subset of the plan's §5 contract).

Auth is a **dev-only placeholder**: X-Tenant-Id + X-User-Id headers, checked
against memberships. Real authentication (session/OIDC) is W5 work.
"""

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from mosaic_cp import repository
from mosaic_cp.config import Settings, get_settings
from mosaic_cp.connectors.base import ReadOnlyAdsConnector
from mosaic_cp.db import assert_rls_effective, make_engine, tenant_tx
from mosaic_cp.errors import DataValidationError, TenantScopeError
from mosaic_cp.sync import run_sync

SYNC_ROLES = {"owner", "operator"}


class Principal(BaseModel):
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    role: str


class SyncRequest(BaseModel):
    account_id: uuid.UUID
    date_from: date = Field(alias="from")
    date_to: date = Field(alias="to")
    idempotency_key: str = Field(min_length=1, max_length=200)


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    connector: ReadOnlyAdsConnector | None = None,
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
            return repository.list_accounts(conn, p.tenant_id)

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
        for r in rows:  # JSON-safe: int64 micros stay ints, ratios as strings
            r["conversions"] = str(r["conversions"])
            r["conversion_value"] = str(r["conversion_value"])
        return {
            "account_id": str(account_id),
            "currency_code": acct["currency_code"],
            "timezone": acct["timezone"],
            "date_basis": "account_local_date",
            "cost_unit": "micros",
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
            raise HTTPException(404, "account not found")
        except DataValidationError as exc:
            raise HTTPException(422, str(exc))
        return {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in res.__dict__.items()}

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
