# 이상 감지 규칙 (W3, rule_version 1)

코드: `src/mosaic_cp/detection/rules.py` (DB·모델·난수 없음, 순수 함수). 판정은 재현 가능한 수식으로만 하고,
설명(W4 AI)은 여기서 나온 숫자와 row id만 인용할 수 있다.

## 공통

- **날짜 기준**: 계정 타임존의 현지 날짜. `as_of` = 계정 현지 "오늘"(진행 중이라 제외).
- **전환 지연**: 전환 기반 규칙은 `as_of − 1 − lag`(기본 lag 3일)로 끝나는 **성숙 구간**만 본다.
- **0행 = 0 활동**: Google Ads는 활동이 없는 날의 행을 돌려주지 않는다. `data_through`(동기화된 마지막 날짜)
  이하에서 행이 없으면 0으로 보고, 그 이후 날짜는 "모름"으로 본다.
- **범위**: 캠페인별 + 계정 합계. 예산 규칙은 캠페인에만 적용한다.
- **판정**: `fire`(경보) / `no_fire`(정상) / `hold`(판정하지 않음). `fire`만 `anomalies`에 저장하고, 모든 판정은
  `detection_runs.results`에 남는다. 같은 규칙·범위·기간으로 다시 실행해도 중복 저장되지 않는다.

### 보류(hold) 사유
| 사유 | 조건 |
|---|---|
| `STALE_DATA` | 계정 freshness가 stale(성공 동기화 36시간 초과, 데이터 뒤처짐, 토큰 만료·반복 실패) — 모든 규칙 보류 |
| `MISSING_DATA` | 판정 구간 끝이 `data_through` 이후 |
| `CONVERSION_LAG` | 전환 구간의 어떤 날짜 행이 `날짜 + lag` 이전에 마지막으로 수집됨(재수집 필요) |
| `INSUFFICIENT_SAMPLE` | 최소 표본 미달(규칙별) |
| `NO_BUDGET` | 캠페인 일예산을 모름 |

## 규칙

| rule_id | 현재 구간 | 비교 구간 | 최소 표본 | medium | high |
|---|---|---|---|---|---|
| `CPA_INCREASE` | 성숙 7일 | 그 앞 28일 | 비교 전환 ≥ 10, 현재 전환 ≥ 5 | CPA 비율 ≥ 1.30 | ≥ 1.60 |
| `SPEND_SPIKE` | 어제 1일 | 그 앞 14일 평균 | 비교 구간 지출 있는 날 ≥ 7 | 지출 비율 ≥ 1.50 | ≥ 2.50 |
| `CONVERSION_DROP` | 성숙 7일 | 그 앞 28일(7일로 환산) | 기대 전환 ≥ 10 | 실제/기대 ≤ 0.60 | ≤ 0.30 |
| `BUDGET_DEPLETION_RISK` | 최근 3일 | — | 일예산 알려짐 | 3일 중 2일 이상 예산의 95% 이상 | 3일 모두 100% 이상 |

- CPA는 전환이 0이면 `null`이다(0으로 쓰지 않음). 이 경우 CPA 규칙은 `INSUFFICIENT_SAMPLE`로 보류하고,
  전환 급감 규칙이 그 상황을 맡는다.
- `CONVERSION_DROP`에는 클릭 비율(`clicks_ratio`)도 같이 기록한다. 트래픽이 줄었는지, 전환율만 떨어졌는지 구분하는 단서다.
- 예산은 **현재 스냅샷**이다(그날 실제로 적용된 예산이 아님). Google Ads는 하루 예산을 넘겨 쓰는 날이 있을 수 있다.
  이 한계는 evidence의 `limitations`에 적는다.
- 계정 합계는 한 캠페인의 문제를 희석할 수 있다(테스트 `test_expected_verdicts_on_mock_history` 참고: 캠페인 CPA는
  ×4.5인데 계정 CPA는 ×1.27).

## evidence JSON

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

비율과 소수 값은 문자열(소수 4자리, half-up)이고, micros 정수는 정수로 기록한다.

## 테스트
- `tests/test_rules.py`: 손으로 만든 판정 31건(규칙별 경계값, 보류 사유, evidence 계약).
- `tests/test_detection.py`: mock 51일치 이력 → 동기화 → 감지 → API. evidence의 row id가 실제 같은 테넌트 행을
  가리키는지, 다시 실행해도 멱등인지, stale·전환 지연 보류, 테넌트 격리를 확인한다.
