"""Work-table scheduler: 1–4 lookback syncs per account-local day (default 06:00, 18:00).

Run `run_scheduler_once()` from cron / a loop every few minutes. It is safe to run
concurrently: job creation is ON CONFLICT DO NOTHING and claiming uses SKIP LOCKED.

Retry policy
* RATE_LIMITED (429): exponential backoff from 15 min, up to max_attempts, then `dead`.
* other retryable (5xx, DB, unexpected): backoff from 5 min.
* AUTH_EXPIRED / DATA_VALIDATION: no automatic retry (`failed`). AUTH_EXPIRED also stops
  planning new jobs for the account until someone reconnects it (sync_health reset).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from mosaic_cp import audit
from mosaic_cp.connectors.base import ReadOnlyAdsConnector
from mosaic_cp.db import tenant_tx
from mosaic_cp.errors import MosaicError
from mosaic_cp.sync import SyncResult, run_sync
from mosaic_cp.timeutil import default_sync_window

BACKOFF_BASE = {"RATE_LIMITED": timedelta(minutes=15)}
DEFAULT_BACKOFF = timedelta(minutes=5)
MAX_BACKOFF = timedelta(hours=6)
NO_RETRY = {"AUTH_EXPIRED", "DATA_VALIDATION", "CONNECTOR_ERROR", "TENANT_SCOPE"}


@dataclass
class SchedulerReport:
    planned: int = 0
    claimed: int = 0
    succeeded: int = 0
    retry_scheduled: int = 0
    failed: int = 0
    dead: int = 0
    outcomes: list[dict] = field(default_factory=list)


def latest_due_slot(tz: str, hours: list[int], now_utc: datetime) -> tuple[str, datetime] | None:
    """Most recent slot (local date@hour) that is already due, or None before the first slot today."""
    local = now_utc.astimezone(ZoneInfo(tz))
    due = [h for h in sorted(hours) if local.time() >= time(h)]
    if not due:
        return None
    h = due[-1]
    at = datetime.combine(local.date(), time(h), ZoneInfo(tz)).astimezone(UTC)
    return f"{local.date().isoformat()}@{h:02d}", at


def backoff(code: str | None, attempts: int) -> timedelta:
    base = BACKOFF_BASE.get(code or "", DEFAULT_BACKOFF)
    return min(base * (2 ** max(attempts - 1, 0)), MAX_BACKOFF)


def plan_jobs(engine: Engine, tenant_id: uuid.UUID, *, app_role: str | None,
              lookback_days: int, now_utc: datetime) -> int:
    created = 0
    with tenant_tx(engine, tenant_id, app_role) as conn:
        accounts = conn.execute(
            text("""SELECT id, timezone, sync_hours_local FROM ad_accounts
                    WHERE tenant_id = :t AND status = 'active' AND sync_health <> 'auth_expired'"""),
            {"t": tenant_id},
        ).mappings().all()
        for a in accounts:
            slot = latest_due_slot(a["timezone"], list(a["sync_hours_local"]), now_utc)
            if slot is None:
                continue
            key, at = slot
            f, to = default_sync_window(a["timezone"], lookback_days, now_utc)
            created += conn.execute(
                text("""INSERT INTO sync_jobs (tenant_id, account_id, slot_key, date_from, date_to,
                            next_attempt_at)
                        VALUES (:t, :a, :k, :f, :to, :at)
                        ON CONFLICT (tenant_id, account_id, slot_key) DO NOTHING"""),
                {"t": tenant_id, "a": a["id"], "k": key, "f": f, "to": to, "at": at},
            ).rowcount
    return created


def run_due_jobs(engine: Engine, connector: ReadOnlyAdsConnector, tenant_id: uuid.UUID, *,
                 app_role: str | None, now_utc: datetime, worker_id: str = "worker",
                 limit: int = 20, report: SchedulerReport | None = None) -> SchedulerReport:
    report = report or SchedulerReport()
    for _ in range(limit):
        with tenant_tx(engine, tenant_id, app_role) as conn:
            job = conn.execute(
                text("""SELECT id, account_id, slot_key, date_from, date_to, attempts, max_attempts
                        FROM sync_jobs
                        WHERE tenant_id = :t
                          AND ((status = 'pending' AND next_attempt_at <= :now)
                               OR (status = 'running' AND locked_at < :now - interval '1 hour'))
                        ORDER BY next_attempt_at LIMIT 1
                        FOR UPDATE SKIP LOCKED"""),
                {"t": tenant_id, "now": now_utc},
            ).mappings().first()
            if job is None:
                break
            conn.execute(
                text("""UPDATE sync_jobs SET status = 'running', attempts = attempts + 1,
                            locked_by = :w, locked_at = :now, updated_at = now()
                        WHERE tenant_id = :t AND id = :id"""),
                {"w": worker_id, "now": now_utc, "t": tenant_id, "id": job["id"]},
            )
        report.claimed += 1
        attempts = job["attempts"] + 1
        try:
            res = run_sync(engine, connector, tenant_id=tenant_id, account_id=job["account_id"],
                           date_from=job["date_from"], date_to=job["date_to"],
                           idempotency_key=f"sched:{job['slot_key']}", app_role=app_role,
                           actor_id=f"scheduler:{worker_id}")
        except MosaicError as exc:  # e.g. account removed, key/window mismatch
            res = SyncResult(run_id=None, status="failed", attempt=attempts,  # type: ignore[arg-type]
                             error_code=exc.code)
        if res.status == "succeeded":
            status, next_at = "succeeded", now_utc
            report.succeeded += 1
        elif res.error_code in NO_RETRY:
            status, next_at = "failed", now_utc
            report.failed += 1
        elif attempts >= job["max_attempts"]:
            status, next_at = "dead", now_utc
            report.dead += 1
        else:
            status, next_at = "pending", now_utc + backoff(res.error_code, attempts)
            report.retry_scheduled += 1
        with tenant_tx(engine, tenant_id, app_role) as conn:
            conn.execute(
                text("""UPDATE sync_jobs SET status = :s, next_attempt_at = :n, sync_run_id = :r,
                            last_error_code = :e, locked_by = NULL, locked_at = NULL,
                            updated_at = now()
                        WHERE tenant_id = :t AND id = :id"""),
                {"s": status, "n": next_at, "r": res.run_id, "e": res.error_code,
                 "t": tenant_id, "id": job["id"]},
            )
            if status in ("failed", "dead"):
                audit.append_event(conn, tenant_id=tenant_id, actor_type="system",
                                   actor_id=f"scheduler:{worker_id}", event_type=f"sync_job.{status}",
                                   resource_type="sync_job", resource_id=str(job["id"]),
                                   payload={"error_code": res.error_code, "attempts": attempts})
        report.outcomes.append({"job_id": str(job["id"]), "slot": job["slot_key"], "status": status,
                                "error_code": res.error_code, "attempts": attempts})
    return report


def due_tenants(engine: Engine, app_role: str | None) -> list[uuid.UUID]:
    with tenant_tx(engine, uuid.UUID(int=0), app_role) as conn:
        return list(conn.execute(text("SELECT mosaic_due_tenants()")).scalars())


def run_scheduler_once(engine: Engine, connector: ReadOnlyAdsConnector, *, app_role: str | None,
                       lookback_days: int, now_utc: datetime | None = None,
                       worker_id: str = "worker") -> SchedulerReport:
    now_utc = now_utc or datetime.now(UTC)
    report = SchedulerReport()
    for tid in due_tenants(engine, app_role):
        report.planned += plan_jobs(engine, tid, app_role=app_role, lookback_days=lookback_days,
                                    now_utc=now_utc)
        run_due_jobs(engine, connector, tid, app_role=app_role, now_utc=now_utc,
                     worker_id=worker_id, report=report)
    return report
