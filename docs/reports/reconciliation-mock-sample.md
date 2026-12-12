# Reconciliation report — account 1234567890

> **⚠ Not yet reconciled against real data (reference = mock). Regenerate after a real account is connected.**

| Item | Value |
|---|---|
| Internal account_id | `3f3748be-fb0e-4986-8d87-71c8b78e24df` |
| Period (account local dates) | 2026-11-01 to 2026-11-07 |
| Time zone | Asia/Seoul |
| Currency / cost unit | KRW / micros (1 unit = 1,000,000) |
| Conversion definition | `metrics.conversions` (primary conversion actions; fractional under data-driven attribution) |
| Reference source | mock_google_ads (sample_connector, 1 restated day) |
| Reconciled with real data | **no** |
| Generated (UTC) | 2026-11-21 12:50:30 |
| Samples | 30 |

## Summary

| Category | Count | Meaning |
|---|---:|---|
| MATCH | 29 | Values match |
| ATTRIBUTION_RESTATEMENT | 1 | Only conversions or conversion value differ. Attribution models and conversion lag often restate past dates. Re-sync the lookback window and check again |
| CURRENCY_MISMATCH | 0 | Currency differs. Check the account currency setting |
| MISSING_IN_REFERENCE | 0 | Only in our DB. Check the reference report's date range, time zone and filters |
| MISSING_IN_DB | 0 | Only in the reference. A missed sync or a date outside the window |
| UNEXPLAINED | 0 | Cost, impressions or clicks differ. Cause unknown, needs investigation |

## Samples

| # | campaign | date | metric | stored | reference | category | stored row id |
|---:|---|---|---|---:|---:|---|---|
| 1 | 111 | 2026-11-01 | clicks | 180 | 180 | MATCH | `5e143aba-f97f-4102-bff2-b2f2914b6a73` |
| 2 | 111 | 2026-11-01 | impressions | 4000 | 4000 | MATCH | `5e143aba-f97f-4102-bff2-b2f2914b6a73` |
| 3 | 111 | 2026-11-02 | clicks | 180 | 180 | MATCH | `3b71b941-e6a9-429f-b8b1-6b48a59cd990` |
| 4 | 111 | 2026-11-02 | conversions | 12.000000 | 12 | MATCH | `3b71b941-e6a9-429f-b8b1-6b48a59cd990` |
| 5 | 111 | 2026-11-02 | impressions | 4000 | 4000 | MATCH | `3b71b941-e6a9-429f-b8b1-6b48a59cd990` |
| 6 | 111 | 2026-11-03 | clicks | 180 | 180 | MATCH | `d5a1f34b-cfe3-4ef6-aad7-f229feb76629` |
| 7 | 111 | 2026-11-03 | conversion_value | 1450000.000000 | 1450000 | MATCH | `d5a1f34b-cfe3-4ef6-aad7-f229feb76629` |
| 8 | 111 | 2026-11-04 | clicks | 180 | 180 | MATCH | `ef8cfb4f-2612-409b-bb74-7b0148e2943c` |
| 9 | 111 | 2026-11-05 | clicks | 180 | 180 | MATCH | `a74c90e6-b875-4f3f-b88c-0ab5a98f530e` |
| 10 | 111 | 2026-11-05 | conversions | 12.000000 | 12 | MATCH | `a74c90e6-b875-4f3f-b88c-0ab5a98f530e` |
| 11 | 111 | 2026-11-05 | cost_micros | 52000000000 | 52000000000 | MATCH | `a74c90e6-b875-4f3f-b88c-0ab5a98f530e` |
| 12 | 111 | 2026-11-06 | clicks | 180 | 180 | MATCH | `44fdb0a1-bcd1-4fa1-a462-4cb45d7a102d` |
| 13 | 111 | 2026-11-06 | conversion_value | 1450000.000000 | 1450000 | MATCH | `44fdb0a1-bcd1-4fa1-a462-4cb45d7a102d` |
| 14 | 111 | 2026-11-07 | clicks | 180 | 180 | MATCH | `fdfea7d3-e42a-47d4-9e52-92548a02ce92` |
| 15 | 112 | 2026-11-01 | clicks | 95 | 95 | MATCH | `241ca0d4-806e-4a9d-909d-dc25ee41ae91` |
| 16 | 112 | 2026-11-01 | cost_micros | 31500000000 | 31500000000 | MATCH | `241ca0d4-806e-4a9d-909d-dc25ee41ae91` |
| 17 | 112 | 2026-11-02 | cost_micros | 31500000000 | 31500000000 | MATCH | `b5638cc3-22f7-409a-a6cb-286c1d7c115c` |
| 18 | 112 | 2026-11-02 | impressions | 9000 | 9000 | MATCH | `b5638cc3-22f7-409a-a6cb-286c1d7c115c` |
| 19 | 112 | 2026-11-04 | conversion_value | 380000.000000 | 380000 | MATCH | `3447e2bb-6ec5-4f65-8814-a31ca6310238` |
| 20 | 112 | 2026-11-04 | impressions | 9000 | 9000 | MATCH | `3447e2bb-6ec5-4f65-8814-a31ca6310238` |
| 21 | 112 | 2026-11-05 | conversion_value | 380000.000000 | 380000 | MATCH | `12aff59f-657a-4d5d-9c3b-26b892521074` |
| 22 | 112 | 2026-11-05 | conversions | 4.500000 | 5.5 | ATTRIBUTION_RESTATEMENT | `12aff59f-657a-4d5d-9c3b-26b892521074` |
| 23 | 112 | 2026-11-05 | cost_micros | 31500000000 | 31500000000 | MATCH | `12aff59f-657a-4d5d-9c3b-26b892521074` |
| 24 | 112 | 2026-11-05 | impressions | 9000 | 9000 | MATCH | `12aff59f-657a-4d5d-9c3b-26b892521074` |
| 25 | 112 | 2026-11-06 | conversion_value | 380000.000000 | 380000 | MATCH | `bea0a915-58f3-41bb-aa8b-35a43b918fd6` |
| 26 | 112 | 2026-11-06 | cost_micros | 31500000000 | 31500000000 | MATCH | `bea0a915-58f3-41bb-aa8b-35a43b918fd6` |
| 27 | 112 | 2026-11-06 | impressions | 9000 | 9000 | MATCH | `bea0a915-58f3-41bb-aa8b-35a43b918fd6` |
| 28 | 112 | 2026-11-07 | clicks | 95 | 95 | MATCH | `0c03edae-9f45-454b-bd4f-ef2d6eb96401` |
| 29 | 112 | 2026-11-07 | conversions | 4.500000 | 4.5 | MATCH | `0c03edae-9f45-454b-bd4f-ef2d6eb96401` |
| 30 | 112 | 2026-11-07 | cost_micros | 31500000000 | 31500000000 | MATCH | `0c03edae-9f45-454b-bd4f-ef2d6eb96401` |

## Known reasons for differences

- Dates: `segments.date` uses the account time zone, so it can be a day off from a report cut in UTC.
- Conversions: attribution and conversion lag change past dates later. Re-sync the lookback window and compare again.
- Cost: stored as integer micros. The UI rounds to the currency's decimals, so the last digit can differ.
