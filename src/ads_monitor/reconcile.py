"""Reconciliation report: stored metrics vs. an independent reference.

The reference should eventually be a Google Ads UI/report export for the same
account, date range and timezone. Until a real account is connected the only
reference available is the mock connector, so every report says so loudly.
"""
from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from ads_monitor.connectors.base import CampaignDailyRow

METRICS = ("cost_micros", "impressions", "clicks", "conversions", "conversion_value")
INT_METRICS = {"cost_micros", "impressions", "clicks"}
DEC_TOLERANCE = Decimal("0.000001")
REAL_DATA_PENDING = ("⚠ Not yet reconciled against real data (reference = mock). "
                     "Regenerate after a real account is connected.")

# Diff categories, in the order an operator should check them.
CATEGORIES = {
    "MATCH": "Values match",
    "ATTRIBUTION_RESTATEMENT": (
        "Only conversions or conversion value differ. Attribution models and conversion lag often restate past dates. "
        "Re-sync the lookback window and check again"
    ),
    "CURRENCY_MISMATCH": "Currency differs. Check the account currency setting",
    "MISSING_IN_REFERENCE": "Only in our DB. Check the reference report's date range, time zone and filters",
    "MISSING_IN_DB": "Only in the reference. A missed sync or a date outside the window",
    "UNEXPLAINED": "Cost, impressions or clicks differ. Cause unknown, needs investigation",
}


@dataclass
class Sample:
    campaign_id: str
    date: date
    metric: str
    stored: Any
    reference: Any
    category: str
    stored_row_id: str | None


@dataclass
class ReconciliationReport:
    account_id: str
    customer_id: str
    currency_code: str
    timezone: str
    date_from: date
    date_to: date
    reference_source: str
    real_data_verified: bool
    generated_at: datetime
    samples: list[Sample] = field(default_factory=list)
    missing_in_db: list[tuple[str, date]] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {k: 0 for k in CATEGORIES}
        for s in self.samples:
            out[s.category] += 1
        out["MISSING_IN_DB"] += len(self.missing_in_db)
        return out


def _classify(metric: str, stored: Any, ref: Any, stored_cur: str, ref_cur: str) -> str:
    if stored_cur != ref_cur:
        return "CURRENCY_MISMATCH"
    if metric in INT_METRICS:
        return "MATCH" if int(stored) == int(ref) else "UNEXPLAINED"
    if abs(Decimal(str(stored)) - Decimal(str(ref))) <= DEC_TOLERANCE:
        return "MATCH"
    return "ATTRIBUTION_RESTATEMENT"


def build_report(
    conn: Connection,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    reference_rows: list[CampaignDailyRow],
    *,
    date_from: date,
    date_to: date,
    reference_source: str,
    sample_size: int = 30,
    seed: int = 20261121,
) -> ReconciliationReport:
    acct = conn.execute(text("SELECT * FROM ad_accounts WHERE tenant_id = :t AND id = :a"),
                        {"t": tenant_id, "a": account_id}).mappings().one()
    stored = {
        (r.provider_campaign_id, r.date_local): r
        for r in conn.execute(
            text("""SELECT m.id, c.provider_campaign_id, m.date_local, m.currency_code,
                           m.cost_micros, m.impressions, m.clicks, m.conversions, m.conversion_value
                    FROM campaign_daily_metrics m
                    JOIN campaigns c ON c.tenant_id = m.tenant_id AND c.id = m.campaign_id
                    WHERE m.tenant_id = :t AND m.account_id = :a
                      AND m.date_local BETWEEN :f AND :to"""),
            {"t": tenant_id, "a": account_id, "f": date_from, "to": date_to})
    }
    ref = {(r.campaign_id, r.date): r for r in reference_rows if date_from <= r.date <= date_to}

    report = ReconciliationReport(
        account_id=str(account_id), customer_id=acct["provider_customer_id"],
        currency_code=acct["currency_code"].strip(), timezone=acct["timezone"],
        date_from=date_from, date_to=date_to, reference_source=reference_source,
        real_data_verified=not reference_source.startswith("mock"),
        generated_at=datetime.now(UTC),
    )
    report.missing_in_db = sorted(k for k in ref if k not in stored)

    population = sorted((k, m) for k in stored for m in METRICS)
    rng = random.Random(seed)
    picked = sorted(rng.sample(population, min(sample_size, len(population))))
    for (cid, d), metric in picked:
        s = stored[(cid, d)]
        r = ref.get((cid, d))
        stored_v = getattr(s, metric)
        if r is None:
            report.samples.append(Sample(cid, d, metric, stored_v, None, "MISSING_IN_REFERENCE", str(s.id)))
            continue
        ref_v = getattr(r, "conversions_value" if metric == "conversion_value" else metric)
        report.samples.append(Sample(
            cid, d, metric, stored_v, ref_v,
            _classify(metric, stored_v, ref_v, s.currency_code.strip(), r.currency_code), str(s.id)))
    return report


def render_markdown(rep: ReconciliationReport) -> str:
    lines = [
        f"# Reconciliation report — account {rep.customer_id}",
        "",
    ]
    if not rep.real_data_verified:
        lines += [f"> **{REAL_DATA_PENDING}**", ""]
    lines += [
        "| Item | Value |", "|---|---|",
        f"| Internal account_id | `{rep.account_id}` |",
        f"| Period (account local dates) | {rep.date_from} to {rep.date_to} |",
        f"| Time zone | {rep.timezone} |",
        f"| Currency / cost unit | {rep.currency_code} / micros (1 unit = 1,000,000) |",
        "| Conversion definition | `metrics.conversions` "
        "(primary conversion actions; fractional under data-driven attribution) |",
        f"| Reference source | {rep.reference_source} |",
        f"| Reconciled with real data | {'yes' if rep.real_data_verified else '**no**'} |",
        f"| Generated (UTC) | {rep.generated_at:%Y-%m-%d %H:%M:%S} |",
        f"| Samples | {len(rep.samples)} |",
        "",
        "## Summary", "", "| Category | Count | Meaning |", "|---|---:|---|",
    ]
    for k, n in rep.counts().items():
        lines.append(f"| {k} | {n} | {CATEGORIES[k]} |")
    lines += ["", "## Samples", "",
              "| # | campaign | date | metric | stored | reference | category | stored row id |",
              "|---:|---|---|---|---:|---:|---|---|"]
    for i, s in enumerate(rep.samples, 1):
        lines.append(f"| {i} | {s.campaign_id} | {s.date} | {s.metric} | {s.stored} | "
                     f"{'—' if s.reference is None else s.reference} | {s.category} | `{s.stored_row_id}` |")
    if rep.missing_in_db:
        lines += ["", "## Rows only in the reference", ""]
        lines += [f"- campaign {c} / {d}" for c, d in rep.missing_in_db]
    lines += ["", "## Known reasons for differences", "",
              "- Dates: `segments.date` uses the account time zone, so it can be a day off from a report cut in UTC.",
              "- Conversions: attribution and conversion lag change past dates later. "
              "Re-sync the lookback window and compare again.",
              "- Cost: stored as integer micros. The UI rounds to the currency's decimals, "
              "so the last digit can differ.",
              ""]
    return "\n".join(lines)
