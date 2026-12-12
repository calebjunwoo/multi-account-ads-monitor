"""W5 review flow: analysis -> draft proposal -> submit -> approve/reject/expire, with
role checks, tenant isolation and approval-bypass attempts (API, service and raw SQL)."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from ads_monitor import review
from ads_monitor.api.main import create_app
from ads_monitor.db import tenant_tx
from ads_monitor.detection.service import run_detection
from ads_monitor.explainer.provider import FakeDeterministicModel
from ads_monitor.explainer.service import analyze_anomaly
from test_detection import NOW, hist  # noqa: F401  (fixture)

ROLE = "ads_monitor_app"


@pytest.fixture
def anomalies(engine, tenant_a, hist):  # noqa: F811
    run_detection(engine, tenant_id=tenant_a["id"], account_id=tenant_a["accounts"]["kr"],
                  app_role=ROLE, now_utc=NOW)
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        return c.execute(text("SELECT id, rule_id, severity FROM anomalies ORDER BY rule_id")).mappings().all()


@pytest.fixture
def draft(engine, tenant_a, anomalies):
    out = analyze_anomaly(engine, FakeDeterministicModel(), tenant_id=tenant_a["id"],
                          anomaly_id=anomalies[0]["id"], app_role=ROLE, user_id=tenant_a["users"]["operator"])
    assert out.status == "validated" and out.proposal_id
    return out.proposal_id


def _submit(engine, t, pid, who="operator", **kw):
    return review.submit(engine, tenant_id=t["id"], proposal_id=pid, user_id=t["users"][who], role=who,
                         app_role=ROLE, **kw)


def _decide(engine, t, pid, who="reviewer", verdict="approve", reason="checked", **kw):
    return review.decide(engine, tenant_id=t["id"], proposal_id=pid, user_id=t["users"][who], role=who,
                         verdict=verdict, reason=reason, app_role=ROLE, **kw)


def _status(engine, t, pid):
    with tenant_tx(engine, t["id"], ROLE) as c:
        return c.execute(text("SELECT status FROM proposals WHERE id = :p"), {"p": pid}).scalar()


# ---------------------------------------------------------------- happy path
def test_full_flow_draft_submit_approve_is_audited(engine, tenant_a, draft):
    assert _status(engine, tenant_a, draft) == "draft"
    _submit(engine, tenant_a, draft)
    p = _decide(engine, tenant_a, draft)
    assert p["status"] == "approved" and p["decided_at"] is not None
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        events = c.execute(text("""SELECT event_type, before_hash IS NOT NULL AND after_hash IS NOT NULL
                                   FROM audit_events WHERE resource_type IN ('proposal','anomaly')
                                   ORDER BY seq""")).all()
        from ads_monitor.audit import verify_chain
        assert verify_chain(c, tenant_a["id"])
    assert [e[0] for e in events] == ["analysis.validated", "proposal.submitted", "proposal.approved"]
    assert all(e[1] for e in events[1:])


def test_reject_path(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    assert _decide(engine, tenant_a, draft, who="owner", verdict="reject", reason="false alarm")["status"] == "rejected"


def test_proposal_is_a_checklist_not_a_command(engine, tenant_a, draft):
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        diff = c.execute(text("SELECT diff_json FROM proposals WHERE id = :p"), {"p": draft}).scalar()
    assert diff["account_changes"] is False and diff["type"] == "review_checklist"


def test_rejected_analysis_creates_no_proposal(engine, tenant_a, anomalies):
    out = analyze_anomaly(engine, FakeDeterministicModel("invent_number"), tenant_id=tenant_a["id"],
                          anomaly_id=anomalies[0]["id"], app_role=ROLE, user_id=tenant_a["users"]["operator"])
    assert out.status == "rejected" and "NUMBER_NOT_IN_EVIDENCE" in out.errors and out.proposal_id is None
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert c.execute(text("SELECT count(*) FROM proposals")).scalar() == 0
        row = c.execute(text("SELECT status, output_json, output_text FROM analyses")).one()
    assert row.status == "rejected" and row.output_json is None and row.output_text


# ---------------------------------------------------------------- wrong roles
@pytest.mark.parametrize("who", ["viewer", "reviewer"])
def test_wrong_role_cannot_submit(engine, tenant_a, draft, who):
    with pytest.raises(review.ReviewError) as e:
        _submit(engine, tenant_a, draft, who=who)
    assert e.value.code == "FORBIDDEN_ROLE"


@pytest.mark.parametrize("who", ["viewer", "operator"])
def test_wrong_role_cannot_decide(engine, tenant_a, draft, who):
    _submit(engine, tenant_a, draft, who="owner")
    with pytest.raises(review.ReviewError) as e:
        _decide(engine, tenant_a, draft, who=who)
    assert e.value.code == "FORBIDDEN_ROLE"


def test_submitter_cannot_approve_own_proposal(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft, who="owner")
    with pytest.raises(review.ReviewError) as e:
        _decide(engine, tenant_a, draft, who="owner")
    assert e.value.code == "SELF_APPROVAL"


# ---------------------------------------------------------------- illegal transitions / bypass
def test_cannot_decide_a_draft(engine, tenant_a, draft):
    with pytest.raises(review.ReviewError) as e:
        _decide(engine, tenant_a, draft)
    assert e.value.code == "ILLEGAL_TRANSITION"


def test_final_states_are_final(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    _decide(engine, tenant_a, draft, verdict="reject", reason="no")
    with pytest.raises(review.ReviewError):
        _decide(engine, tenant_a, draft, who="owner")
    with pytest.raises(review.ReviewError):
        _submit(engine, tenant_a, draft)


@pytest.mark.parametrize("sql", [
    "UPDATE proposals SET status = 'approved'",                                    # draft -> approved
    "UPDATE proposals SET status = 'pending_review'",                              # no submitter
])
def test_db_trigger_blocks_bypass_from_draft(engine, tenant_a, draft, sql):
    with pytest.raises(DBAPIError):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text(sql))
    assert _status(engine, tenant_a, draft) == "draft"


def test_db_trigger_requires_matching_approval_row(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    with pytest.raises(DBAPIError, match="matching approvals row"):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("UPDATE proposals SET status = 'approved'"))
    # an approval written by the submitter does not count either
    with pytest.raises(DBAPIError, match="matching approvals row"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["operator"]) as c:
            c.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason)
                              VALUES (:t, :p, :u, 'approve', 'self')"""),
                      {"t": tenant_a["id"], "p": draft, "u": tenant_a["users"]["operator"]})
            c.execute(text("UPDATE proposals SET status = 'approved'"))
    # nor does one by a viewer
    with pytest.raises(DBAPIError, match="matching approvals row"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["viewer"]) as c:
            c.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason)
                              VALUES (:t, :p, :u, 'approve', 'viewer')"""),
                      {"t": tenant_a["id"], "p": draft, "u": tenant_a["users"]["viewer"]})
            c.execute(text("UPDATE proposals SET status = 'approved'"))
    assert _status(engine, tenant_a, draft) == "pending_review"


def test_approval_must_be_recorded_under_the_calling_user(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    # operator (calling user) tries to write an approval in the reviewer's name
    with pytest.raises(DBAPIError, match="calling user"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["operator"]) as c:
            c.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason)
                              VALUES (:t, :p, :u, 'approve', 'forged')"""),
                      {"t": tenant_a["id"], "p": draft, "u": tenant_a["users"]["reviewer"]})
    assert _status(engine, tenant_a, draft) == "pending_review"


def test_submit_must_be_recorded_under_the_calling_user(engine, tenant_a, draft):
    with pytest.raises(DBAPIError, match="calling user"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["viewer"]) as c:
            c.execute(text("UPDATE proposals SET status = 'pending_review', submitted_by = :u"),
                      {"u": tenant_a["users"]["operator"]})


def test_app_role_cannot_promote_members(engine, tenant_a):
    with pytest.raises(DBAPIError, match="permission denied"):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("UPDATE memberships SET role = 'reviewer' WHERE user_id = :u"),
                      {"u": tenant_a["users"]["viewer"]})


@pytest.mark.parametrize("change", ["submitted_by = :rev", "expires_at = now() + interval '1 year'",
                                    "rationale = 'swapped'", "risk_level = 'low'"])
def test_deciding_update_cannot_change_what_was_reviewed(engine, tenant_a, draft, change):
    _submit(engine, tenant_a, draft)
    with pytest.raises(DBAPIError, match="cannot be edited"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["reviewer"]) as c:
            c.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason)
                              VALUES (:t, :p, :u, 'approve', 'ok')"""),
                      {"t": tenant_a["id"], "p": draft, "u": tenant_a["users"]["reviewer"]})
            c.execute(text(f"UPDATE proposals SET status = 'approved', {change}"),
                      {"rev": tenant_a["users"]["reviewer"]} if ":rev" in change else {})


def test_pending_proposal_content_is_frozen(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    with pytest.raises(DBAPIError, match="cannot be edited"):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("UPDATE proposals SET diff_json = CAST(:d AS jsonb)"),
                      {"d": '{"type": "execute", "budget": 999}'})


def test_proposals_cannot_be_inserted_pre_approved(engine, tenant_a, anomalies):
    with pytest.raises(DBAPIError, match="must start as draft"):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("""INSERT INTO proposals (tenant_id, anomaly_id, action_type, diff_json, rationale,
                                  risk_level, status, expires_at)
                              VALUES (:t, :a, 'CHECK_BUDGET', '{}', 'x', 'low', 'approved',
                                      now() + interval '1 day')"""),
                      {"t": tenant_a["id"], "a": anomalies[0]["id"]})


def test_approvals_are_append_only(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    _decide(engine, tenant_a, draft)
    with pytest.raises(DBAPIError):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("UPDATE approvals SET verdict = 'reject'"))


def test_approval_does_not_enable_execution(engine, tenant_a, draft, settings, connector):
    _submit(engine, tenant_a, draft)
    _decide(engine, tenant_a, draft)
    with pytest.raises(DBAPIError, match="disabled in the MVP"):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            ap = c.execute(text("SELECT id FROM approvals")).scalar()
            c.execute(text("""INSERT INTO execution_requests (tenant_id, proposal_id, approval_id, approval_snapshot,
                                  mode, idempotency_key, status)
                              VALUES (:t, :p, :a, '{}', 'dry_run', 'k', 'queued')"""),
                      {"t": tenant_a["id"], "p": draft, "a": ap})
    client = TestClient(create_app(settings=settings, engine=engine, connector=connector))
    r = client.post("/api/v1/execution-requests", json={"proposal_id": str(draft)},
                    headers={"X-Tenant-Id": str(tenant_a["id"]), "X-User-Id": str(tenant_a["users"]["owner"])})
    assert r.status_code == 403


# ---------------------------------------------------------------- expiry
def test_expired_proposal_cannot_be_decided(engine, tenant_a, draft):
    _submit(engine, tenant_a, draft)
    later = datetime.now(UTC) + timedelta(days=8)
    with pytest.raises(review.ReviewError) as e:
        _decide(engine, tenant_a, draft, now_utc=later)
    assert e.value.code == "ILLEGAL_TRANSITION"
    assert _status(engine, tenant_a, draft) == "expired"
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        assert "proposal.expired" in c.execute(text("SELECT event_type FROM audit_events")).scalars().all()


def test_trigger_refuses_decision_past_expiry_even_without_service(engine, tenant_a, draft):
    import time
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:  # drafts may still be edited
        c.execute(text("UPDATE proposals SET expires_at = now() + interval '1 second'"))
    _submit(engine, tenant_a, draft)
    time.sleep(1.2)
    with pytest.raises(DBAPIError, match="proposal expired"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["reviewer"]) as c:
            c.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason)
                              VALUES (:t, :p, :u, 'approve', 'late')"""),
                      {"t": tenant_a["id"], "p": draft, "u": tenant_a["users"]["reviewer"]})
            c.execute(text("UPDATE proposals SET status = 'approved'"))


def test_expired_draft_cannot_be_submitted(engine, tenant_a, draft):
    with tenant_tx(engine, tenant_a["id"], ROLE) as c:
        c.execute(text("UPDATE proposals SET expires_at = now() - interval '1 minute'"))
    with pytest.raises(DBAPIError, match="proposal expired"):
        with tenant_tx(engine, tenant_a["id"], ROLE, tenant_a["users"]["operator"]) as c:
            c.execute(text("UPDATE proposals SET status = 'pending_review', submitted_by = :u"),
                      {"u": tenant_a["users"]["operator"]})


# ---------------------------------------------------------------- tenant isolation
def test_other_tenant_cannot_see_or_decide(engine, tenant_a, tenant_b, draft):
    _submit(engine, tenant_a, draft)
    with pytest.raises(review.ReviewError) as e:
        review.decide(engine, tenant_id=tenant_b["id"], proposal_id=draft, user_id=tenant_b["users"]["owner"],
                      role="owner", verdict="approve", reason="x", app_role=ROLE)
    assert e.value.code == "NOT_FOUND"
    assert review.list_proposals(engine, tenant_id=tenant_b["id"], app_role=ROLE, status=None) == []
    # a tenant-B member cannot be recorded as reviewer of a tenant-A proposal (composite FK)
    with pytest.raises(DBAPIError):
        with tenant_tx(engine, tenant_a["id"], ROLE) as c:
            c.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason)
                              VALUES (:t, :p, :u, 'approve', 'x')"""),
                      {"t": tenant_a["id"], "p": draft, "u": tenant_b["users"]["owner"]})


def test_analyze_other_tenants_anomaly_is_not_found(engine, tenant_a, tenant_b, anomalies):
    from ads_monitor.errors import TenantScopeError
    with pytest.raises(TenantScopeError):
        analyze_anomaly(engine, FakeDeterministicModel(), tenant_id=tenant_b["id"], anomaly_id=anomalies[0]["id"],
                        app_role=ROLE, user_id=tenant_b["users"]["operator"])


# ---------------------------------------------------------------- API
@pytest.fixture
def client(settings, engine, hist, anomalies):  # noqa: F811
    return TestClient(create_app(settings=settings, engine=engine, connector=hist))


def h(t, role):
    return {"X-Tenant-Id": str(t["id"]), "X-User-Id": str(t["users"][role])}


def test_api_end_to_end(client, tenant_a, anomalies):
    aid = anomalies[0]["id"]
    r = client.post(f"/api/v1/anomalies/{aid}/analyze", headers=h(tenant_a, "operator"))
    body = r.json()
    assert r.status_code == 200 and body["status"] == "validated" and body["model"].startswith("fake:")
    pid = body["proposal_id"]
    assert client.post(f"/api/v1/anomalies/{aid}/analyze", headers=h(tenant_a, "viewer")).status_code == 403
    assert client.get("/api/v1/proposals?status=draft", headers=h(tenant_a, "viewer")).json()[0]["id"] == pid
    assert client.post(f"/api/v1/proposals/{pid}/submit", headers=h(tenant_a, "viewer")).status_code == 403
    assert client.post(f"/api/v1/proposals/{pid}/submit", headers=h(tenant_a, "operator")).status_code == 200
    r = client.post(f"/api/v1/proposals/{pid}/decision", json={"verdict": "approve", "reason": "ok"},
                    headers=h(tenant_a, "operator"))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "FORBIDDEN_ROLE"
    r = client.post(f"/api/v1/proposals/{pid}/decision", json={"verdict": "approve", "reason": "ok"},
                    headers=h(tenant_a, "reviewer"))
    assert r.status_code == 200 and r.json()["status"] == "approved"
    detail = client.get(f"/api/v1/proposals/{pid}", headers=h(tenant_a, "viewer")).json()
    assert detail["approvals"][0]["verdict"] == "approve"
    analyses = client.get(f"/api/v1/anomalies/{aid}/analyses", headers=h(tenant_a, "viewer")).json()
    assert analyses[0]["status"] == "validated"


def test_api_cross_tenant(client, tenant_a, tenant_b, anomalies):
    aid = anomalies[0]["id"]
    pid = client.post(f"/api/v1/anomalies/{aid}/analyze", headers=h(tenant_a, "operator")).json()["proposal_id"]
    assert client.post(f"/api/v1/anomalies/{aid}/analyze", headers=h(tenant_b, "operator")).status_code == 404
    assert client.get(f"/api/v1/proposals/{pid}", headers=h(tenant_b, "owner")).status_code == 404
    r = client.post(f"/api/v1/proposals/{pid}/submit", headers=h(tenant_b, "operator"))
    assert r.status_code == 404


def test_api_live_provider_without_key_returns_503(settings, engine, hist, tenant_a, anomalies):  # noqa: F811
    app = create_app(settings=settings.model_copy(update={"explainer_provider": "live"}), engine=engine,
                     connector=hist)
    r = TestClient(app).post(f"/api/v1/anomalies/{anomalies[0]['id']}/analyze", headers=h(tenant_a, "operator"))
    assert r.status_code == 503


def test_api_fake_model_refused_on_live_data(settings, engine, tenant_a, anomalies):
    class LiveLike:
        source_name = "google_ads"
        source_version = "v26"

    app = create_app(settings=settings, engine=engine, connector=LiveLike())  # type: ignore[arg-type]
    r = TestClient(app).post(f"/api/v1/anomalies/{anomalies[0]['id']}/analyze", headers=h(tenant_a, "operator"))
    assert r.status_code == 503 and "fake" in r.json()["detail"]


def test_unknown_proposal_is_404(client, tenant_a):
    assert client.get(f"/api/v1/proposals/{uuid.uuid4()}", headers=h(tenant_a, "viewer")).status_code == 404
