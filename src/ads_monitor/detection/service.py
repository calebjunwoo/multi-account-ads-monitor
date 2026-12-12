"""Run the rules for one account against stored data and persist the outcome.

* Every evaluation (fire/no_fire/hold) is stored in detection_runs.
* Only `fire` results become anomalies; re-running for the same window is a no-op
  (anomalies_dedupe unique constraint).
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from ads_monitor import audit
from ads_monitor.db import tenant_tx
from ads_monitor.detection.rules import Context, DayPoint, Params, Series, evaluate
from ads_monitor.errors import TenantScopeError
from ads_monitor.freshness import freshness
from ads_monitor.timeutil import account_today

HISTORY_DAYS = 60


@dataclass
class DetectionOutcome:
    detection_run_id: uuid.UUID
    as_of: date
    results: list[dict[str, Any]]
    new_anomaly_ids: list[uuid.UUID]


def run_detection(
    engine: Engine,
    *,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    app_role: str | None,
    now_utc: datetime | None = None,
    as_of: date | None = None,
    conversion_lag_days: int = 3,
    params: Params = Params(),
    actor_id: str = "system",
) -> DetectionOutcome:
    now_utc = now_utc or datetime.now(UTC)
    with tenant_tx(engine, tenant_id, app_role) as conn:
        acct = conn.execute(text("SELECT * FROM ad_accounts WHERE tenant_id = :t AND id = :a"),
                            {"t": tenant_id, "a": account_id}).mappings().first()
        if acct is None:
            raise TenantScopeError("account not found in this tenant")
        tz = acct["timezone"]
        as_of = as_of or account_today(tz, now_utc)
        fresh = freshness(conn, tenant_id, account_id, now_utc)
        rows = conn.execute(
            text("""SELECT m.id, m.campaign_id, c.provider_campaign_id, c.daily_budget_micros,
                           m.date_local, m.cost_micros, m.conversions, m.clicks, m.fetched_at
                    FROM campaign_daily_metrics m
                    JOIN campaigns c ON c.tenant_id = m.tenant_id AND c.account_id = m.account_id
                                    AND c.id = m.campaign_id
                    WHERE m.tenant_id = :t AND m.account_id = :a
                      AND m.date_local BETWEEN :f AND :to"""),
            {"t": tenant_id, "a": account_id, "f": as_of - timedelta(days=HISTORY_DAYS),
             "to": as_of - timedelta(days=1)},
        ).mappings().all()
        campaigns = conn.execute(
            text("""SELECT id, provider_campaign_id, daily_budget_micros FROM campaigns
                    WHERE tenant_id = :t AND account_id = :a"""),
            {"t": tenant_id, "a": account_id},
        ).mappings().all()

        zone = ZoneInfo(tz)
        currency = acct["currency_code"].strip()
        data_through = fresh["data_through"]
        covered = tuple(fresh["covered_ranges"])
        per_campaign: dict[uuid.UUID, dict[date, DayPoint]] = defaultdict(dict)
        acct_points: dict[date, list] = defaultdict(list)
        for r in rows:
            p = DayPoint(r["date_local"], r["cost_micros"], Decimal(r["conversions"]), r["clicks"],
                         (str(r["id"]),), r["fetched_at"].astimezone(zone).date())
            per_campaign[r["campaign_id"]][r["date_local"]] = p
            acct_points[r["date_local"]].append(p)
        series = [
            Series(per_campaign.get(c["id"], {}), data_through, currency, tz,
                   c["provider_campaign_id"], c["daily_budget_micros"], covered)
            for c in campaigns
        ]
        series.append(Series(
            {d: DayPoint(d, sum(p.cost_micros for p in ps), sum((p.conversions for p in ps), Decimal(0)),
                         sum(p.clicks for p in ps), tuple(i for p in ps for i in p.row_ids),
                         min((p.fetched_on for p in ps if p.fetched_on), default=None))
             for d, ps in acct_points.items()},
            data_through, currency, tz, None, None, covered))
        campaign_uuid = {c["provider_campaign_id"]: c["id"] for c in campaigns}

        ctx = Context(as_of=as_of, is_stale=fresh["is_stale"],
                      stale_reasons=tuple(fresh["stale_reasons"]),
                      conversion_lag_days=conversion_lag_days)
        evaluated = evaluate(series, ctx, params)

        new_ids: list[uuid.UUID] = []
        results = []
        for s, res in evaluated:
            results.append(res.evidence)
            if res.decision != "fire":
                continue
            aid = conn.execute(
                text("""INSERT INTO anomalies (tenant_id, account_id, campaign_id, rule_id, rule_version,
                            window_from, window_to, baseline_from, baseline_to, severity, evidence_json)
                        VALUES (:t, :a, :c, :rule, :ver, :wf, :wt, :bf, :bt, :sev,
                            CAST(:ev AS jsonb))
                        ON CONFLICT ON CONSTRAINT anomalies_dedupe DO NOTHING
                        RETURNING id"""),
                {"t": tenant_id, "a": account_id,
                 "c": campaign_uuid.get(s.campaign_id) if s.campaign_id else None,
                 "rule": res.rule_id, "ver": res.evidence["rule_version"],
                 "wf": res.window[0], "wt": res.window[1],
                 "bf": res.baseline[0] if res.baseline else None,
                 "bt": res.baseline[1] if res.baseline else None,
                 "sev": res.severity, "ev": audit.canonical(res.evidence)},
            ).scalar()
            if aid:
                new_ids.append(aid)
        fired = sum(r["decision"] == "fire" for r in results)
        held = sum(r["decision"] == "hold" for r in results)
        run_id = conn.execute(
            text("""INSERT INTO detection_runs (tenant_id, account_id, as_of, results, fired, held)
                    VALUES (:t, :a, :d, CAST(:r AS jsonb), :f, :h) RETURNING id"""),
            {"t": tenant_id, "a": account_id, "d": as_of, "r": audit.canonical(results),
             "f": fired, "h": held},
        ).scalar_one()
        audit.append_event(conn, tenant_id=tenant_id, actor_type="system", actor_id=actor_id,
                           event_type="detection.completed", resource_type="detection_run",
                           resource_id=str(run_id),
                           payload={"as_of": as_of.isoformat(), "fired": fired, "held": held,
                                    "new_anomalies": len(new_ids)})
    return DetectionOutcome(run_id, as_of, results, new_ids)
