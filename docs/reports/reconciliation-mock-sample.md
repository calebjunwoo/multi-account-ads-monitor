# Reconciliation report — account 1234567890

> **⚠ 실데이터 대조 미완료 (reference = mock). 실계정 연결(MCP-002) 승인 후 다시 생성해야 함.**

| 항목 | 값 |
|---|---|
| 내부 account_id | `3f3748be-fb0e-4986-8d87-71c8b78e24df` |
| 기간 (계정 현지 날짜) | 2026-11-01 ~ 2026-11-07 |
| 타임존 | Asia/Seoul |
| 통화 / 비용 단위 | KRW / micros (1 단위 = 1,000,000) |
| 전환 정의 | `metrics.conversions` (계정의 기본 전환 액션, 데이터 기반 귀속 시 소수 가능) |
| 기준(reference) 출처 | mock_google_ads (sample_connector, 1 restated day) |
| 실데이터 대조 | **미완료** |
| 생성 시각 (UTC) | 2026-11-21 12:50:30 |
| 표본 수 | 30 |

## 요약

| 분류 | 건수 | 의미 |
|---|---:|---|
| MATCH | 29 | 값 일치 |
| ATTRIBUTION_RESTATEMENT | 1 | 전환/전환가치만 다름 — 귀속 모델·전환 지연으로 과거 날짜가 재진술된 경우가 흔함. lookback 재수집 후 재확인 |
| CURRENCY_MISMATCH | 0 | 통화가 다름 — 계정 통화 설정 확인 |
| MISSING_IN_REFERENCE | 0 | 우리 DB에만 있음 — 기준 리포트의 기간/타임존/필터 확인 |
| MISSING_IN_DB | 0 | 기준에만 있음 — 동기화 누락 또는 창 밖 날짜 |
| UNEXPLAINED | 0 | 비용/노출/클릭 차이 — 원인 미상, 조사 필요 |

## 표본

| # | campaign | date | metric | stored | reference | 분류 | stored row id |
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

## 차이가 나는 알려진 이유

- 날짜: `segments.date`는 계정 타임존 기준. UTC로 자른 리포트와 하루씩 어긋날 수 있음.
- 전환: 귀속 모델·전환 지연 때문에 과거 날짜 값이 나중에 바뀜 → lookback 재수집 후 재대조.
- 비용: micros 정수로 저장. 화면 표시는 통화 소수 자릿수로 반올림되므로 UI 값과 끝자리가 다를 수 있음.
