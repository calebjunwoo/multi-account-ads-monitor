from datetime import date

import pytest
from fastapi.testclient import TestClient

from mosaic_cp.api.main import create_app


@pytest.fixture
def client(settings, engine, connector):
    return TestClient(create_app(settings=settings, engine=engine, connector=connector))


def h(tenant, role):
    return {"X-Tenant-Id": str(tenant["id"]), "X-User-Id": str(tenant["users"][role])}


def start_sync(client, tenant, role="operator", key="api-1"):
    return client.post("/api/v1/sync-runs", headers=h(tenant, role), json={
        "account_id": str(tenant["accounts"]["kr"]), "from": "2026-11-01", "to": "2026-11-07",
        "idempotency_key": key})


def test_healthz_reports_writes_disabled(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["write_enabled"] is False


def test_operator_can_sync_and_retry_is_idempotent(client, tenant_a):
    r1 = start_sync(client, tenant_a)
    assert r1.status_code == 200 and r1.json()["rows_inserted"] == 14
    r2 = start_sync(client, tenant_a)
    assert r2.json()["reused"] is True and r2.json()["run_id"] == r1.json()["run_id"]


def test_viewer_cannot_start_sync(client, tenant_a):
    assert start_sync(client, tenant_a, role="viewer").status_code == 403


def test_metrics_report_units_and_null_cpa(client, tenant_a):
    start_sync(client, tenant_a)
    r = client.get(f"/api/v1/accounts/{tenant_a['accounts']['kr']}/metrics",
                   params={"from": "2026-11-01", "to": "2026-11-07"}, headers=h(tenant_a, "viewer"))
    body = r.json()
    assert body["currency_code"] == "KRW" and body["timezone"] == "Asia/Seoul"
    assert body["cost_unit"] == "micros" and body["date_basis"] == "account_local_date"
    assert len(body["rows"]) == 14
    zero = [x for x in body["rows"] if x["date_local"] == "2026-11-03" and x["provider_campaign_id"] == "112"][0]
    assert zero["cpa_micros"] is None and zero["conversions"] == "0.000000"
    assert '"cpa_micros":null' in r.text.replace(" ", "")
    assert all(isinstance(x["cost_micros"], int) for x in body["rows"])


def test_accounts_list_is_tenant_scoped(client, tenant_a, tenant_b):
    a = client.get("/api/v1/accounts", headers=h(tenant_a, "viewer")).json()
    b = client.get("/api/v1/accounts", headers=h(tenant_b, "owner")).json()
    assert [x["provider_customer_id"] for x in a] == ["1234567890"]
    assert [x["provider_customer_id"] for x in b] == ["9876543210"]


def test_cross_tenant_access_is_denied(client, tenant_a, tenant_b):
    # B's user claiming tenant A -> no membership
    spoof = {"X-Tenant-Id": str(tenant_a["id"]), "X-User-Id": str(tenant_b["users"]["owner"])}
    assert client.get("/api/v1/accounts", headers=spoof).status_code == 403
    # B asking for A's account id under its own tenant -> not found
    r = client.get(f"/api/v1/accounts/{tenant_a['accounts']['kr']}/metrics",
                   params={"from": "2026-11-01", "to": "2026-11-07"}, headers=h(tenant_b, "owner"))
    assert r.status_code == 404
    r = client.post("/api/v1/sync-runs", headers=h(tenant_b, "operator"), json={
        "account_id": str(tenant_a["accounts"]["kr"]), "from": "2026-11-01", "to": "2026-11-07",
        "idempotency_key": "x"})
    assert r.status_code == 404


def test_missing_auth_headers_rejected(client):
    assert client.get("/api/v1/accounts").status_code == 422


def test_execution_endpoint_is_disabled(client, tenant_a):
    r = client.post("/api/v1/execution-requests", headers=h(tenant_a, "owner"), json={})
    assert r.status_code == 403 and "disabled" in r.json()["detail"]


def test_audit_events_visible_to_tenant_only(client, tenant_a, tenant_b):
    start_sync(client, tenant_a)
    a = client.get("/api/v1/audit-events", headers=h(tenant_a, "viewer")).json()
    b = client.get("/api/v1/audit-events", headers=h(tenant_b, "owner")).json()
    assert [e["event_type"] for e in a] == ["sync.succeeded"] and b == []
