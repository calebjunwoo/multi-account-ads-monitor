"""Append-only, per-tenant hash-chained audit log."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import Connection, text

from ads_monitor.errors import TenantScopeError


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def _hash(prev: str | None, body: dict) -> str:
    return hashlib.sha256(((prev or "") + "|" + canonical(body)).encode()).hexdigest()


def append_event(
    conn: Connection,
    *,
    tenant_id: uuid.UUID | str,
    actor_type: str,
    actor_id: str,
    event_type: str,
    resource_type: str,
    resource_id: str | None = None,
    payload: dict | None = None,
    before_hash: str | None = None,
    after_hash: str | None = None,
) -> str:
    tid = str(tenant_id)
    # Serialize appends per tenant so the chain is linear.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:t))"), {"t": "audit:" + tid})
    prev = conn.execute(
        text("SELECT event_hash FROM audit_events WHERE tenant_id = :t ORDER BY seq DESC LIMIT 1"),
        {"t": tid},
    ).scalar()
    body = {
        "tenant_id": tid, "actor_type": actor_type, "actor_id": actor_id,
        "event_type": event_type, "resource_type": resource_type, "resource_id": resource_id,
        "before_hash": before_hash, "after_hash": after_hash, "payload": payload or {},
    }
    h = _hash(prev, body)
    conn.execute(
        text(
            """INSERT INTO audit_events (tenant_id, actor_type, actor_id, event_type, resource_type,
                   resource_id, before_hash, after_hash, payload, prev_hash, event_hash)
               VALUES (:tenant_id, :actor_type, :actor_id, :event_type, :resource_type, :resource_id,
                   :before_hash, :after_hash, CAST(:payload AS jsonb), :prev, :h)"""
        ),
        {**body, "payload": canonical(body["payload"]), "prev": prev, "h": h},
    )
    return h


def verify_chain(conn: Connection, tenant_id: uuid.UUID | str) -> bool:
    # An empty result under the wrong RLS context must not read as "chain intact".
    ctx = conn.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar()
    if ctx != str(tenant_id):
        raise TenantScopeError("verify_chain must run inside tenant_tx for the same tenant")
    rows = conn.execute(
        text(
            """SELECT tenant_id, actor_type, actor_id, event_type, resource_type, resource_id,
                      before_hash, after_hash, payload, prev_hash, event_hash
               FROM audit_events WHERE tenant_id = :t ORDER BY seq"""
        ),
        {"t": str(tenant_id)},
    ).mappings()
    prev = None
    for r in rows:
        body = {k: r[k] for k in ("actor_type", "actor_id", "event_type", "resource_type",
                                  "resource_id", "before_hash", "after_hash", "payload")}
        body["tenant_id"] = str(r["tenant_id"])
        if r["prev_hash"] != prev or _hash(prev, body) != r["event_hash"]:
            return False
        prev = r["event_hash"]
    return True
