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

from mosaic_cp.connectors.base import CampaignDailyRow

METRICS = ("cost_micros", "impressions", "clicks", "conversions", "conversion_value")
INT_METRICS = {"cost_micros", "impressions", "clicks"}
DEC_TOLERANCE = Decimal("0.000001")
REAL_DATA_PENDING = "⚠ 실데이터 대조 미완료 (reference = mock). 실계정 연결(MCP-002) 승인 후 다시 생성해야 함."

# Diff categories, in the order an operator should check them.
CATEGORIES = {
    "MATCH": "값 일치",
    "ATTRIBUTION_RESTATEMENT": (
        "전환/전환가치만 다름 — 귀속 모델·전환 지연으로 과거 날짜가 재진술된 경우가 흔함. "
        "lookback 재수집 후 재확인"
    ),
    "CURRENCY_MISMATCH": "통화가 다름 — 계정 통화 설정 확인",
    "MISSING_IN_REFERENCE": "우리 DB에만 있음 — 기준 리포트의 기간/타임존/필터 확인",
    "MISSING_IN_DB": "기준에만 있음 — 동기화 누락 또는 창 밖 날짜",
    "UNEXPLAINED": "비용/노출/클릭 차이 — 원인 미상, 조사 필요",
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
        "| 항목 | 값 |", "|---|---|",
        f"| 내부 account_id | `{rep.account_id}` |",
        f"| 기간 (계정 현지 날짜) | {rep.date_from} ~ {rep.date_to} |",
        f"| 타임존 | {rep.timezone} |",
        f"| 통화 / 비용 단위 | {rep.currency_code} / micros (1 단위 = 1,000,000) |",
        "| 전환 정의 | `metrics.conversions` (계정의 기본 전환 액션, 데이터 기반 귀속 시 소수 가능) |",
        f"| 기준(reference) 출처 | {rep.reference_source} |",
        f"| 실데이터 대조 | {'완료' if rep.real_data_verified else '**미완료**'} |",
        f"| 생성 시각 (UTC) | {rep.generated_at:%Y-%m-%d %H:%M:%S} |",
        f"| 표본 수 | {len(rep.samples)} |",
        "",
        "## 요약", "", "| 분류 | 건수 | 의미 |", "|---|---:|---|",
    ]
    for k, n in rep.counts().items():
        lines.append(f"| {k} | {n} | {CATEGORIES[k]} |")
    lines += ["", "## 표본", "",
              "| # | campaign | date | metric | stored | reference | 분류 | stored row id |",
              "|---:|---|---|---|---:|---:|---|---|"]
    for i, s in enumerate(rep.samples, 1):
        lines.append(f"| {i} | {s.campaign_id} | {s.date} | {s.metric} | {s.stored} | "
                     f"{'—' if s.reference is None else s.reference} | {s.category} | `{s.stored_row_id}` |")
    if rep.missing_in_db:
        lines += ["", "## 기준에만 있는 행", ""]
        lines += [f"- campaign {c} / {d}" for c, d in rep.missing_in_db]
    lines += ["", "## 차이가 나는 알려진 이유", "",
              "- 날짜: `segments.date`는 계정 타임존 기준. UTC로 자른 리포트와 하루씩 어긋날 수 있음.",
              "- 전환: 귀속 모델·전환 지연 때문에 과거 날짜 값이 나중에 바뀜 → lookback 재수집 후 재대조.",
              "- 비용: micros 정수로 저장. 화면 표시는 통화 소수 자릿수로 반올림되므로 UI 값과 끝자리가 다를 수 있음.",
              ""]
    return "\n".join(lines)
