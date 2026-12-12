"""Proposal review state machine (W5).

    draft / needs_review --submit (owner|operator)--> pending_review
    pending_review --decide (owner|reviewer, not the submitter)--> approved | rejected
    any non-final --(expires_at passed)--> expired

The database trigger `proposals_state_machine` enforces the same rules, so this
module is the friendly path and the DB is the backstop. Approval is only a review
outcome: it never creates an execution request (still disabled in the MVP).
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, Engine, text

from ads_monitor import audit
from ads_monitor.db import tenant_tx
from ads_monitor.errors import AdsMonitorError

SUBMIT_ROLES = {"owner", "operator"}
DECIDE_ROLES = {"owner", "reviewer"}
FINAL = {"approved", "rejected", "expired"}


class ReviewError(AdsMonitorError):
    code = "REVIEW_ERROR"

    def __init__(self, code: str, message: str, http_status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def _hash(row: dict[str, Any] | None) -> str | None:
    if row is None:
        return None
    keep = {k: row[k] for k in ("status", "action_type", "diff_json", "rationale", "risk_level",
                                "submitted_by", "expires_at")}
    return hashlib.sha256(audit.canonical(keep).encode()).hexdigest()


def _load(conn: Connection, tenant_id, proposal_id, lock: bool = False) -> dict[str, Any]:
    row = conn.execute(text("SELECT * FROM proposals WHERE tenant_id = :t AND id = :id"
                            + (" FOR UPDATE" if lock else "")),
                       {"t": tenant_id, "id": proposal_id}).mappings().first()
    if row is None:
        raise ReviewError("NOT_FOUND", "proposal not found", 404)
    return dict(row)


def expire_due(conn: Connection, tenant_id, now_utc: datetime) -> int:
    rows = conn.execute(
        text("""UPDATE proposals SET status = 'expired'
                WHERE tenant_id = :t AND status IN ('draft','needs_review','pending_review')
                  AND expires_at <= :now RETURNING id"""),
        {"t": tenant_id, "now": now_utc}).scalars().all()
    for pid in rows:
        audit.append_event(conn, tenant_id=tenant_id, actor_type="system", actor_id="review",
                           event_type="proposal.expired", resource_type="proposal", resource_id=str(pid))
    return len(rows)


def _expire(engine: Engine, tenant_id, app_role: str | None, now_utc: datetime) -> None:
    """Expire in its own transaction so a refused action does not roll the expiry back."""
    with tenant_tx(engine, tenant_id, app_role) as conn:
        expire_due(conn, tenant_id, now_utc)


def submit(engine: Engine, *, tenant_id: uuid.UUID, proposal_id: uuid.UUID, user_id: uuid.UUID, role: str,
           app_role: str | None, note: str | None = None, now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(UTC)
    if role not in SUBMIT_ROLES:
        raise ReviewError("FORBIDDEN_ROLE", f"role {role} cannot submit proposals", 403)
    _expire(engine, tenant_id, app_role, now_utc)
    with tenant_tx(engine, tenant_id, app_role, user_id) as conn:
        p = _load(conn, tenant_id, proposal_id, lock=True)
        if p["status"] not in ("draft", "needs_review"):
            raise ReviewError("ILLEGAL_TRANSITION", f"cannot submit a {p['status']} proposal")
        if p["status"] == "needs_review" and not (note and note.strip()):
            raise ReviewError("NOTE_REQUIRED", "needs_review proposals need a human note before submit", 422)
        before = _hash(p)
        conn.execute(text("""UPDATE proposals SET status = 'pending_review', submitted_by = :u, submitted_at = :now
                             WHERE tenant_id = :t AND id = :id"""),
                     {"u": user_id, "now": now_utc, "t": tenant_id, "id": proposal_id})
        after_row = _load(conn, tenant_id, proposal_id)
        audit.append_event(conn, tenant_id=tenant_id, actor_type="user", actor_id=str(user_id),
                           event_type="proposal.submitted", resource_type="proposal", resource_id=str(proposal_id),
                           before_hash=before, after_hash=_hash(after_row), payload={"note": note})
        return after_row


def decide(engine: Engine, *, tenant_id: uuid.UUID, proposal_id: uuid.UUID, user_id: uuid.UUID, role: str,
           verdict: str, reason: str, app_role: str | None, now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(UTC)
    if verdict not in ("approve", "reject"):
        raise ReviewError("BAD_VERDICT", "verdict must be approve or reject", 422)
    if not reason or not reason.strip():
        raise ReviewError("REASON_REQUIRED", "a reason is required", 422)
    if role not in DECIDE_ROLES:
        raise ReviewError("FORBIDDEN_ROLE", f"role {role} cannot decide proposals", 403)
    _expire(engine, tenant_id, app_role, now_utc)
    with tenant_tx(engine, tenant_id, app_role, user_id) as conn:
        p = _load(conn, tenant_id, proposal_id, lock=True)
        if p["status"] != "pending_review":
            raise ReviewError("ILLEGAL_TRANSITION", f"cannot decide a {p['status']} proposal")
        if p["submitted_by"] == user_id:
            raise ReviewError("SELF_APPROVAL", "the submitter cannot decide their own proposal", 403)
        before = _hash(p)
        conn.execute(text("""INSERT INTO approvals (tenant_id, proposal_id, reviewer_id, verdict, reason, reviewed_at)
                             VALUES (:t, :p, :u, :v, :r, :now)"""),
                     {"t": tenant_id, "p": proposal_id, "u": user_id, "v": verdict, "r": reason.strip(),
                      "now": now_utc})
        new_status = "approved" if verdict == "approve" else "rejected"
        conn.execute(text("""UPDATE proposals SET status = :s, decided_at = :now
                             WHERE tenant_id = :t AND id = :id"""),
                     {"s": new_status, "now": now_utc, "t": tenant_id, "id": proposal_id})
        after_row = _load(conn, tenant_id, proposal_id)
        audit.append_event(conn, tenant_id=tenant_id, actor_type="user", actor_id=str(user_id),
                           event_type=f"proposal.{new_status}", resource_type="proposal",
                           resource_id=str(proposal_id), before_hash=before, after_hash=_hash(after_row),
                           payload={"reason": reason.strip(), "execution": "disabled_in_mvp"})
        return after_row


def list_proposals(engine: Engine, *, tenant_id: uuid.UUID, app_role: str | None, status: str | None,
                   now_utc: datetime | None = None, limit: int = 100) -> list[dict[str, Any]]:
    now_utc = now_utc or datetime.now(UTC)
    _expire(engine, tenant_id, app_role, now_utc)
    with tenant_tx(engine, tenant_id, app_role) as conn:
        sql = "SELECT * FROM proposals WHERE tenant_id = :t"
        params: dict[str, Any] = {"t": tenant_id, "l": limit}
        if status:
            sql += " AND status = :s"
            params["s"] = status
        sql += " ORDER BY created_at DESC LIMIT :l"
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def get_proposal(engine: Engine, *, tenant_id: uuid.UUID, proposal_id: uuid.UUID, app_role: str | None,
                 now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(UTC)
    _expire(engine, tenant_id, app_role, now_utc)
    with tenant_tx(engine, tenant_id, app_role) as conn:
        p = _load(conn, tenant_id, proposal_id)
        p["approvals"] = [dict(r) for r in conn.execute(
            text("""SELECT reviewer_id, verdict, reason, reviewed_at FROM approvals
                    WHERE tenant_id = :t AND proposal_id = :p"""), {"t": tenant_id, "p": proposal_id}).mappings()]
        return p
