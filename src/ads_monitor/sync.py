"""Idempotent, re-runnable campaign-daily sync.

Guarantees:
* Same (tenant, account, idempotency_key) succeeded before -> no refetch, no writes.
* Re-fetching the same window never creates duplicate rows (unique key + per-row decision
  under row locks).
* Unchanged rows keep their values/revision (payload_hash guard); restated rows bump `revision`.
* A batch fetched *earlier* than what is stored never overwrites it (fetched_at ordering),
  so two overlapping syncs finishing out of order cannot regress data.
* Concurrent first claims of the same key are safe (INSERT .. ON CONFLICT DO NOTHING).
* A run stuck in `running` longer than the lease is reclaimable.
* A batch is written atomically: validation failure => nothing written.
* Connector failures are recorded on sync_runs with error_code/retryable and can be retried
  with the same idempotency key.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Engine, text

from ads_monitor import audit
from ads_monitor.connectors.base import CampaignDailyRow, ReadOnlyAdsConnector, RequestContext
from ads_monitor.db import tenant_tx
from ads_monitor.errors import ConnectorError, DataValidationError, TenantScopeError

Q6 = Decimal("0.000001")

# error_code -> ad_accounts.sync_health
_HEALTH = {"RATE_LIMITED": "rate_limited", "AUTH_EXPIRED": "auth_expired"}
RUN_LEASE_SQL = "interval '30 minutes'"


def norm6(v: Decimal | float | int) -> Decimal:
    """Same rounding as PostgreSQL numeric(20,6); used for BOTH the hash and the bind value."""
    return Decimal(str(v)).quantize(Q6, rounding=ROUND_HALF_UP)


@dataclass
class SyncResult:
    run_id: uuid.UUID
    status: str
    attempt: int
    rows_fetched: int = 0
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_unchanged: int = 0
    rows_stale: int = 0
    error_code: str | None = None
    reused: bool = False


def payload_hash(r: CampaignDailyRow) -> str:
    parts = [
        str(r.cost_micros), str(r.impressions), str(r.clicks),
        str(norm6(r.conversions)), str(norm6(r.conversions_value)), r.currency_code,
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def validate_rows(rows: list[CampaignDailyRow], *, customer_id: str, currency_code: str,
                  date_from: date, date_to: date) -> None:
    seen: set[tuple[str, date]] = set()
    for r in rows:
        if r.customer_id != customer_id:
            raise DataValidationError(f"row for customer {r.customer_id} in sync of {customer_id}")
        if r.currency_code != currency_code:
            raise DataValidationError(f"currency {r.currency_code} != account currency {currency_code}")
        if not (date_from <= r.date <= date_to):
            raise DataValidationError(f"row date {r.date} outside window {date_from}..{date_to}")
        for name in ("cost_micros", "impressions", "clicks"):
            v = getattr(r, name)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise DataValidationError(f"{name} must be a non-negative int, got {v!r}")
        if r.conversions < 0 or r.conversions_value < 0:
            raise DataValidationError("negative conversions")
        key = (r.campaign_id, r.date)
        if key in seen:
            raise DataValidationError(f"duplicate row in batch for campaign {r.campaign_id} on {r.date}")
        seen.add(key)


def _start_run(conn, tenant_id, account_id, key, date_from, date_to, connector
               ) -> tuple[SyncResult | None, uuid.UUID, int]:
    # Claim atomically: concurrent first calls with the same key cannot both insert.
    run_id = conn.execute(
        text("""INSERT INTO sync_runs (tenant_id, account_id, idempotency_key, date_from, date_to,
                    status, source, source_version)
                VALUES (:t, :a, :k, :f, :to, 'running', :s, :v)
                ON CONFLICT (tenant_id, account_id, idempotency_key) DO NOTHING
                RETURNING id"""),
        {"t": tenant_id, "a": account_id, "k": key, "f": date_from, "to": date_to,
         "s": connector.source_name, "v": connector.source_version},
    ).scalar()
    if run_id is not None:
        return None, run_id, 1

    existing = conn.execute(
        text(f"""SELECT id, status, attempt, date_from, date_to, rows_fetched, rows_inserted,
                        rows_updated, rows_unchanged, rows_stale, error_code,
                        (status = 'running' AND started_at < now() - {RUN_LEASE_SQL}) AS lease_expired
                 FROM sync_runs WHERE tenant_id = :t AND account_id = :a AND idempotency_key = :k
                 FOR UPDATE"""),
        {"t": tenant_id, "a": account_id, "k": key},
    ).mappings().one()
    if (existing["date_from"], existing["date_to"]) != (date_from, date_to):
        raise DataValidationError("idempotency_key reused with a different date window")
    if existing["status"] == "succeeded" or (
        existing["status"] == "running" and not existing["lease_expired"]
    ):
        return SyncResult(existing["id"], existing["status"], existing["attempt"],
                          existing["rows_fetched"], existing["rows_inserted"],
                          existing["rows_updated"], existing["rows_unchanged"],
                          existing["rows_stale"], existing["error_code"],
                          reused=True), existing["id"], existing["attempt"]
    # failed, or running with an expired lease (crashed worker) -> take it over
    attempt = existing["attempt"] + 1
    conn.execute(
        text("""UPDATE sync_runs SET status = 'running', attempt = :n, started_at = now(),
                    ended_at = NULL, error_code = NULL, error_detail = NULL, retryable = NULL
                WHERE tenant_id = :t AND id = :id"""),
        {"n": attempt, "t": tenant_id, "id": existing["id"]},
    )
    return None, existing["id"], attempt


class _Superseded(Exception):
    pass


def _fail(engine, app_role, tenant_id, run_id, attempt, code, detail, retryable) -> SyncResult:
    with tenant_tx(engine, tenant_id, app_role) as conn:
        # Only the attempt that owns the run may close it.
        owned = conn.execute(
            text("""UPDATE sync_runs SET status = 'failed', ended_at = now(), error_code = :c,
                        error_detail = :d, retryable = :r
                    WHERE tenant_id = :t AND id = :id AND attempt = :n AND status = 'running'"""),
            {"c": code, "d": detail[:1000], "r": retryable, "t": tenant_id, "id": run_id,
             "n": attempt},
        ).rowcount
        if not owned:  # another attempt took the run over; leave its state alone
            return SyncResult(run_id, "superseded", attempt, error_code=code)
        health = _HEALTH.get(code, "retrying" if retryable else "failing")
        conn.execute(
            text("""UPDATE ad_accounts SET sync_health = :h, last_error_code = :c,
                        last_error_at = now()
                    WHERE tenant_id = :t AND id = (SELECT account_id FROM sync_runs
                                                   WHERE tenant_id = :t AND id = :id)"""),
            {"h": health, "c": code, "t": tenant_id, "id": run_id},
        )
        audit.append_event(conn, tenant_id=tenant_id, actor_type="system", actor_id="sync",
                           event_type="sync.failed", resource_type="sync_run",
                           resource_id=str(run_id),
                           payload={"error_code": code, "retryable": retryable, "attempt": attempt})
    return SyncResult(run_id, "failed", attempt, error_code=code)


_INSERT_METRIC = text("""
    INSERT INTO campaign_daily_metrics (tenant_id, account_id, campaign_id, date_local,
        currency_code, cost_micros, impressions, clicks, conversions, conversion_value,
        source, source_version, payload_hash, first_sync_run_id, last_sync_run_id, fetched_at)
    VALUES (:t, :a, :c, :d, :cur, :cost, :imp, :clk, :conv, :val, :src, :ver, :h,
        :run, :run, :fetched)""")

_TOUCH_METRIC = text("""
    UPDATE campaign_daily_metrics SET fetched_at = :fetched, last_sync_run_id = :run
     WHERE tenant_id = :t AND account_id = :a AND campaign_id = :c AND date_local = :d""")

_UPDATE_METRIC = text("""
    UPDATE campaign_daily_metrics
       SET cost_micros = :cost, impressions = :imp, clicks = :clk, conversions = :conv,
           conversion_value = :val, currency_code = :cur, source = :src, source_version = :ver,
           payload_hash = :h, last_sync_run_id = :run, fetched_at = :fetched,
           revision = revision + 1, updated_at = now()
     WHERE tenant_id = :t AND account_id = :a AND campaign_id = :c AND date_local = :d""")


def run_sync(
    engine: Engine,
    connector: ReadOnlyAdsConnector,
    *,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    date_from: date,
    date_to: date,
    idempotency_key: str,
    app_role: str | None,
    actor_id: str = "system",
) -> SyncResult:
    if date_from > date_to:
        raise DataValidationError("date_from must be <= date_to")

    # 1. claim the run
    with tenant_tx(engine, tenant_id, app_role) as conn:
        acct = conn.execute(
            text("SELECT * FROM ad_accounts WHERE tenant_id = :t AND id = :a"),
            {"t": tenant_id, "a": account_id},
        ).mappings().first()
        if acct is None:
            raise TenantScopeError("account not found in this tenant")
        reused, run_id, attempt = _start_run(conn, tenant_id, account_id, idempotency_key,
                                             date_from, date_to, connector)
        if reused:
            return reused

    ctx = RequestContext(customer_id=acct["provider_customer_id"],
                         login_customer_id=acct["manager_customer_id"])

    # 2. read from the platform (no DB transaction held open during network I/O).
    # Observation time is taken BEFORE the request: a batch requested earlier must never
    # overwrite one requested later, even if it finishes writing last.
    fetched_at = datetime.now(UTC)
    try:
        campaigns = connector.list_campaigns(ctx)
        rows = connector.fetch_campaign_daily_metrics(ctx, date_from, date_to)
        validate_rows(rows, customer_id=acct["provider_customer_id"],
                      currency_code=acct["currency_code"].strip(), date_from=date_from, date_to=date_to)
    except ConnectorError as exc:
        return _fail(engine, app_role, tenant_id, run_id, attempt, exc.code, str(exc), exc.retryable)
    except DataValidationError as exc:
        return _fail(engine, app_role, tenant_id, run_id, attempt, exc.code, str(exc), False)
    except Exception as exc:  # parser bugs, unexpected payloads: never leave the run 'running'
        return _fail(engine, app_role, tenant_id, run_id, attempt, "CONNECTOR_UNEXPECTED",
                     type(exc).__name__, True)

    names = {c.campaign_id: c for c in campaigns}
    campaign_ids = sorted({r.campaign_id for r in rows} | set(names))

    # 3. write atomically
    try:
        with tenant_tx(engine, tenant_id, app_role) as conn:
            id_map: dict[str, uuid.UUID] = {}
            for cid in campaign_ids:
                c = names.get(cid)
                id_map[cid] = conn.execute(
                    text("""INSERT INTO campaigns (tenant_id, account_id, provider_campaign_id,
                                name, status, channel_type, daily_budget_micros)
                            VALUES (:t, :a, :p, :n, :s, :ch, :b)
                            ON CONFLICT (tenant_id, account_id, provider_campaign_id) DO UPDATE
                              SET name = COALESCE(EXCLUDED.name, campaigns.name),
                                  status = COALESCE(EXCLUDED.status, campaigns.status),
                                  channel_type = COALESCE(EXCLUDED.channel_type, campaigns.channel_type),
                                  daily_budget_micros = COALESCE(EXCLUDED.daily_budget_micros,
                                                                 campaigns.daily_budget_micros),
                                  last_seen_at = now()
                            RETURNING id"""),
                    {"t": tenant_id, "a": account_id, "p": cid,
                     "n": c.name if c else None, "s": c.status if c else None,
                     "ch": c.channel_type if c else None,
                     "b": c.daily_budget_micros if c else None},
                ).scalar_one()

            # Lock what is already stored for this window, then decide per row.
            stored = {
                (r.campaign_id, r.date_local): (r.payload_hash, r.fetched_at)
                for r in conn.execute(
                    text("""SELECT campaign_id, date_local, payload_hash, fetched_at
                            FROM campaign_daily_metrics
                            WHERE tenant_id = :t AND account_id = :a
                              AND date_local BETWEEN :f AND :to
                            FOR UPDATE"""),
                    {"t": tenant_id, "a": account_id, "f": date_from, "to": date_to},
                )
            }
            inserted = updated = unchanged = stale = 0
            for r in rows:
                cuuid = id_map[r.campaign_id]
                h = payload_hash(r)
                params = {"t": tenant_id, "a": account_id, "c": cuuid, "d": r.date,
                          "cur": r.currency_code, "cost": r.cost_micros, "imp": r.impressions,
                          "clk": r.clicks, "conv": norm6(r.conversions),
                          "val": norm6(r.conversions_value), "src": connector.source_name,
                          "ver": connector.source_version, "h": h, "run": run_id,
                          "fetched": fetched_at}
                prev = stored.get((cuuid, r.date))
                if prev is None:
                    # A concurrent sync inserting the same key makes this raise a unique
                    # violation -> whole batch rolls back -> run marked failed, retryable.
                    conn.execute(_INSERT_METRIC, params)
                    inserted += 1
                elif prev[1] >= fetched_at:
                    stale += 1          # a newer observation is already stored
                elif prev[0] == h:
                    conn.execute(_TOUCH_METRIC, params)
                    unchanged += 1      # observed again, identical values
                else:
                    conn.execute(_UPDATE_METRIC, params)
                    updated += 1

            finished = conn.execute(
                text("""UPDATE sync_runs SET status = 'succeeded', ended_at = now(),
                            rows_fetched = :f, rows_inserted = :i, rows_updated = :u,
                            rows_unchanged = :n, rows_stale = :st,
                            cursor = CAST(:cursor AS jsonb)
                        WHERE tenant_id = :t AND id = :id AND attempt = :att AND status = 'running'"""),
                {"f": len(rows), "i": inserted, "u": updated, "n": unchanged, "st": stale,
                 "t": tenant_id, "id": run_id, "att": attempt,
                 "cursor": audit.canonical({"last_date": date_to.isoformat()})},
            ).rowcount
            if not finished:
                raise _Superseded()
            conn.execute(
                text("""UPDATE ad_accounts SET sync_health = 'ok', last_success_at = now()
                        WHERE tenant_id = :t AND id = :a"""),
                {"t": tenant_id, "a": account_id},
            )
            audit.append_event(conn, tenant_id=tenant_id, actor_type="system", actor_id=actor_id,
                               event_type="sync.succeeded", resource_type="sync_run",
                               resource_id=str(run_id),
                               payload={"fetched": len(rows), "inserted": inserted,
                                        "updated": updated, "unchanged": unchanged,
                                        "stale": stale, "attempt": attempt})
    except _Superseded:  # rolled back: a newer attempt owns this run
        return SyncResult(run_id, "superseded", attempt)
    except Exception as exc:  # DB error -> nothing from this batch was written
        return _fail(engine, app_role, tenant_id, run_id, attempt, "DB_WRITE_FAILED",
                     f"{type(exc).__name__}: {exc}"[:500], True)

    return SyncResult(run_id, "succeeded", attempt, len(rows), inserted, updated, unchanged, stale)
