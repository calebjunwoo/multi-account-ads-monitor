# Anomaly detection rules (W3, rule_version 1)

Code: `src/ads_monitor/detection/rules.py` (pure functions, no DB, no model, no randomness). Every decision comes from a
reproducible formula, and the explanation step (W4 AI) may only cite numbers and row ids produced here.

## Common

- **Date basis**: the account's local date in its time zone. `as_of` = the account's local "today" (excluded because it is still in progress).
- **Conversion lag**: conversion-based rules only look at a **mature window** ending at `as_of − 1 − lag` (default lag 3 days).
- **No row = no activity**: Google Ads returns no row for a day with no activity. A missing row on or before `data_through`
  (the last synced date) counts as zero; dates after it count as unknown.
- **Scope**: per campaign plus the account total. The budget rule applies to campaigns only.
- **Decision**: `fire` (alert) / `no_fire` (normal) / `hold` (no decision). Only `fire` is stored in `anomalies`; every
  decision is kept in `detection_runs.results`. Re-running the same rule, scope and window does not create duplicates.

### Hold reasons
| Reason | Condition |
|---|---|
| `STALE_DATA` | Account freshness is stale (no successful sync for over 36 hours, data lagging, expired token or repeated failures). All rules hold |
| `MISSING_DATA` | The end of the decision window is after `data_through` |
| `CONVERSION_LAG` | A row in the conversion window was last fetched before `date + lag` (needs a re-sync) |
| `INSUFFICIENT_SAMPLE` | Below the minimum sample (per rule) |
| `NO_BUDGET` | The campaign's daily budget is unknown |

## Rules

| rule_id | Current window | Baseline window | Minimum sample | medium | high |
|---|---|---|---|---|---|
| `CPA_INCREASE` | Mature 7 days | The 28 days before | Baseline conversions ≥ 10, current conversions ≥ 5 | CPA ratio ≥ 1.30 | ≥ 1.60 |
| `SPEND_SPIKE` | Yesterday (1 day) | Average of the 14 days before | Baseline days with spend ≥ 7 | Spend ratio ≥ 1.50 | ≥ 2.50 |
| `CONVERSION_DROP` | Mature 7 days | The 28 days before (scaled to 7 days) | Expected conversions ≥ 10 | Actual/expected ≤ 0.60 | ≤ 0.30 |
| `BUDGET_DEPLETION_RISK` | Last 3 days | — | Daily budget known | At least 2 of 3 days at ≥ 95% of budget | All 3 days at ≥ 100% |

- CPA is `null` when there are zero conversions (never written as 0). In that case the CPA rule holds with
  `INSUFFICIENT_SAMPLE`, and the conversion-drop rule covers the situation.
- `CONVERSION_DROP` also records the clicks ratio (`clicks_ratio`). It shows whether traffic fell or only the conversion rate dropped.
- The budget is the **current snapshot**, not the budget that applied on that day. Google Ads can overspend the daily budget
  on some days. This limitation is written into the evidence `limitations`.
- The account total can dilute a single campaign's problem (see `test_expected_verdicts_on_mock_history`: campaign CPA is
  ×4.5 while account CPA is ×1.27).

## Evidence JSON

```json
{
  "rule_id": "SPEND_SPIKE", "rule_version": "1", "decision": "fire", "severity": "high", "hold_reason": null,
  "scope": {"campaign_id": "112", "level": "campaign"},
  "as_of": "2026-11-21",
  "window": {"from": "2026-11-20", "to": "2026-11-20"},
  "baseline": {"from": "2026-11-06", "to": "2026-11-19"},
  "currency_code": "KRW", "cost_unit": "micros", "timezone": "Asia/Seoul",
  "date_basis": "account_local_date", "conversion_definition": "metrics.conversions (...)",
  "params": {"ratio_medium": "1.50", "ratio_high": "2.50", "min_baseline_active_days": "7"},
  "data_through": "2026-11-20",
  "values": {"current": {"cost_micros": 90000000000},
             "baseline": {"cost_micros": 441000000000, "days": 14, "active_days": 14,
                          "avg_daily_cost_micros": "31500000000.0000"},
             "ratio": "2.8571"},
  "source_row_ids": {"current": ["<campaign_daily_metrics.id>"], "baseline": ["…14 ids…"]}
}
```

Ratios and decimals are strings (4 decimal places, half-up); micros are stored as integers.

## Tests
- `tests/test_rules.py`: 31 hand-built decisions (boundary values per rule, hold reasons, the evidence contract).
- `tests/test_detection.py`: 51 days of mock history → sync → detection → API. Checks that evidence row ids point to real
  rows in the same tenant, that re-runs are idempotent, stale and conversion-lag holds, and tenant isolation.
