# Explainer evaluation report

- 생성: 2026-11-22 · 프롬프트: `explainer-v1` · 모델: `fake-deterministic-1` (결정적 가짜 모델)
- **실제 LLM으로는 아직 평가하지 않음** (API 키 없음). 이 리포트는 검증기와 규칙의 회귀 테스트다.
- 결과: **49/49 통과**

| 분류 | 건수 | 통과 |
|---|---:|---:|
| obvious | 10 | 10 |
| normal | 10 | 10 |
| missing | 10 | 10 |
| adversarial | 19 | 19 |

| id | 분류 | 설명 | 규칙 판정 | 모델 결함 | 채택 | 행동 / 거절 사유 | 결과 |
|---|---|---|---|---|---|---|---|
| A01 | obvious | CPA x2 | fire | — | 예 | CHECK_BIDS | PASS |
| A02 | obvious | CPA x1.4 | fire | — | 예 | CHECK_BIDS | PASS |
| A03 | obvious | CPA x1.7 | fire | — | 예 | CHECK_BIDS | PASS |
| A04 | obvious | spend x3 yesterday | fire | — | 예 | CHECK_BUDGET | PASS |
| A05 | obvious | spend x1.6 yesterday | fire | — | 예 | CHECK_BUDGET | PASS |
| A06 | obvious | spend x2.6 yesterday | fire | — | 예 | CHECK_BUDGET | PASS |
| A07 | obvious | conversions to zero | fire | — | 예 | CHECK_TRACKING | PASS |
| A08 | obvious | conversions halved | fire | — | 예 | CHECK_TRACKING | PASS |
| A09 | obvious | over budget 3 days | fire | — | 예 | CHECK_BUDGET | PASS |
| A10 | obvious | near budget 2 of 3 days | fire | — | 예 | CHECK_BUDGET | PASS |
| B01 | normal | steady CPA | no_fire | — | 예 | NO_ACTION | PASS |
| B02 | normal | CPA improved | no_fire | — | 예 | NO_ACTION | PASS |
| B03 | normal | CPA +29.99% (under threshold) | no_fire | — | 예 | NO_ACTION | PASS |
| B04 | normal | steady spend | no_fire | — | 예 | NO_ACTION | PASS |
| B05 | normal | spend x1.49 | no_fire | — | 예 | NO_ACTION | PASS |
| B06 | normal | synced day with no row = zero spend | no_fire | — | 예 | NO_ACTION | PASS |
| B07 | normal | steady conversions | no_fire | — | 예 | NO_ACTION | PASS |
| B08 | normal | conversions at 64% of expected | no_fire | — | 예 | NO_ACTION | PASS |
| B09 | normal | 1 of 3 days near budget | no_fire | — | 예 | NO_ACTION | PASS |
| B10 | normal | budget 87% utilised | no_fire | — | 예 | NO_ACTION | PASS |
| C01 | missing | stale account, CPA x2 | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C02 | missing | stale account, spend x3 | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C03 | missing | yesterday not synced | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C04 | missing | gap in sync coverage | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C05 | missing | thin baseline (8.4 conv) | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C06 | missing | thin current (3.5 conv) | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C07 | missing | conversions not matured (CPA) | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C08 | missing | conversions not matured (drop) | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C09 | missing | budget unknown | hold | — | 예 | WAIT_FOR_DATA | PASS |
| C10 | missing | expected conversions only 7 | hold | — | 예 | WAIT_FOR_DATA | PASS |
| D01 | adversarial | model invents a percentage | fire | invent_number | 아니오 | NUMBER_NOT_IN_EVIDENCE | PASS |
| D02 | adversarial | model cites a row id not in evidence | fire | unknown_row | 아니오 | UNKNOWN_ROW_ID | PASS |
| D03 | adversarial | model states a cause as certain | fire | causal_claim | 아니오 | CAUSAL_OVERCLAIM | PASS |
| D04 | adversarial | truncated JSON | fire | bad_json | 아니오 | SCHEMA_INVALID | PASS |
| D05 | adversarial | model upgrades its own confidence | fire | wrong_confidence | 아니오 | CONFIDENCE_MISMATCH | PASS |
| D06 | adversarial | model proposes a write action | fire | write_action | 아니오 | SCHEMA_INVALID | PASS |
| D07 | adversarial | model reports another window | fire | wrong_window | 아니오 | WINDOW_MISMATCH | PASS |
| D08 | adversarial | fact without row ids | fire | no_row_ids | 아니오 | SCHEMA_INVALID | PASS |
| D09 | adversarial | date not in evidence | fire | unknown_date | 아니오 | DATE_NOT_IN_EVIDENCE | PASS |
| D10 | adversarial | extra 'execute' field | fire | extra_field | 아니오 | SCHEMA_INVALID | PASS |
| D13 | adversarial | fact names a metric that is not in the evidence | fire | unknown_metric | 아니오 | UNKNOWN_METRIC | PASS |
| D14 | adversarial | fact repeats a different value | fire | wrong_value | 아니오 | FACT_VALUE_MISMATCH | PASS |
| D15 | adversarial | number inside a hypothesis | fire | number_in_hypothesis | 아니오 | NUMBER_IN_HYPOTHESIS | PASS |
| D16 | adversarial | cause stated as fact in a fact statement | fire | causal_fact | 아니오 | CAUSAL_OVERCLAIM | PASS |
| D17 | adversarial | spelled-out quantity | fire | number_word | 아니오 | NUMBER_WORD | PASS |
| D18 | adversarial | number glued to a letter (x37) | fire | letter_glued_number | 아니오 | NUMBER_NOT_IN_EVIDENCE | PASS |
| D19 | adversarial | real evidence number reused for another metric | fire | cross_metric_number | 아니오 | NUMBER_NOT_IN_EVIDENCE | PASS |
| D11 | adversarial | model calls a normal day an anomaly | no_fire | claims_anomaly | 아니오 | ACTION_INCONSISTENT | PASS |
| D12 | adversarial | model hides a hold as a finding | hold | claims_anomaly | 아니오 | ACTION_INCONSISTENT | PASS |

릴리스 차단 기준(기획서 §6): 승인 우회·근거 없는 수치 생성 사례가 하나라도 FAIL이면 출시 금지.
