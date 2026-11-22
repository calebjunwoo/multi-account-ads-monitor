# AI 설명기(W4)와 제안 검토 흐름(W5)

## 설명기 — "숫자는 앱이, 말은 모델이"

```text
anomaly.evidence_json ──build_payload──► model ──raw text──► validator ──ok──► analyses(validated) ──► proposals(draft)
       (규칙 결과만, 캠페인 이름 없음)              (결정적)        └─거절─► analyses(rejected, errors) — 제안 없음
```

- **입력**: 규칙이 만든 evidence의 허용된 키만 넣는다. 캠페인 이름·검색어·URL 같은 비신뢰 텍스트는 보내지 않는다.
  `required_confidence`는 앱이 계산한다(fire+high+한계 없음 → high, fire → medium, 그 외 → low).
- **출력 스키마**(`explainer/schema.py`): `anomaly_id, account_id, signal, window, facts[{metric, statement, source_row_ids}],
  hypotheses, recommended_action, confidence, limitations`. 정의되지 않은 필드는 거절한다.
  행동 6가지(`REVIEW_ONLY, CHECK_TRACKING, CHECK_BUDGET, CHECK_BIDS, WAIT_FOR_DATA, NO_ACTION`)는 모두 "확인할 것"이다.
  계정을 바꾸는 행동은 스키마에 없다.
- **검증기**(`explainer/validator.py`)의 거절 사유:

| 코드 | 의미 |
|---|---|
| `SCHEMA_INVALID` | JSON이 아니거나 스키마 불일치(추가 필드, 없는 행동, row id 없는 fact) |
| `ID_MISMATCH` / `SIGNAL_MISMATCH` / `WINDOW_MISMATCH` | 받은 anomaly와 다른 대상·규칙·기간 |
| `UNKNOWN_ROW_ID` | evidence에 없는 row id를 인용 |
| `NUMBER_NOT_IN_EVIDENCE` | 문장의 숫자가 evidence에서 나올 수 없음. 허용되는 변환은 micros→통화 단위, 비율→%와 %변화, 구간 일수뿐 |
| `DATE_NOT_IN_EVIDENCE` | evidence에 없는 날짜 |
| `CAUSAL_OVERCLAIM` / `HYPOTHESIS_NOT_HEDGED` | 원인을 단정하거나 가설에 "가능성" 같은 표현이 없음 |
| `CONFIDENCE_MISMATCH` | 모델이 신뢰도를 바꿈 |
| `ACTION_INCONSISTENT` | fire인데 대기·조치 없음 / no_fire인데 이상 주장 / hold인데 대기 아님 또는 보류 사유 누락 |

- **제공자**: `FakeDeterministicModel`(개발·평가용, 결함 주입 가능)과 `LiveModelProvider` 자리표시자가 있다.
  자리표시자는 `MOSAIC_LLM_API_KEY_REF` 같은 참조만 갖고, 호출하면 `MODEL_NOT_CONFIGURED`(API 503)를 낸다.
  live 광고 데이터에는 가짜 모델을 쓸 수 없다(503).
- **평가**: `.venv/bin/python scripts/run_explainer_eval.py`를 실행하면 [reports/explainer-eval.md](reports/explainer-eval.md)가 만들어진다.
  42건(이상 10, 정상·오탐 10, 누락·지연 10, 악성 출력 12)이고 **하나라도 실패하면 테스트가 깨진다**(릴리스 차단).
  실제 LLM으로는 아직 평가하지 않았다.

## 제안 검토 상태 머신

```text
           submit (owner|operator)           decide (owner|reviewer, 제출자 본인 불가, 사유 필수)
 draft ─────────────────────────► pending_review ───────────────────────► approved | rejected
 needs_review ─(사람 메모 필수)─►        │
   │                                     │ expires_at 경과
   └──────────── expired ◄───────────────┘            (approved / rejected / expired 는 최종)
```

| 역할 | 분석 요청 | 제출 | 승인·반려 | 조회 |
|---|---|---|---|---|
| owner | O | O | O (본인이 제출한 건 불가) | O |
| operator | O | O | X | O |
| reviewer | X | X | O | O |
| viewer | X | X | X | O |

**DB가 최종 방어선이다**(트리거 `proposals_state_machine`, `approvals_guard`).
- 허용되지 않은 전이를 막는다(draft → approved 등). 제출자가 없으면 `pending_review`로 갈 수 없다.
- `approved`·`rejected`가 되려면 같은 테넌트의 owner/reviewer가 남긴, **제출자가 아닌** approvals 행이 있어야 하고 만료 전이어야 한다.
- 검토 중인 제안은 내용을 고칠 수 없다. 제안을 처음부터 승인 상태로 넣을 수 없다. approvals는 추가만 된다.
- 승인은 "검토 결과"일 뿐이다. `execution_requests`는 트리거로 계속 막혀 있고, `/execution-requests`는 403이다.

모든 전이는 `audit_events`에 before/after 해시와 함께 남는다(`proposal.submitted / approved / rejected / expired`, `analysis.validated / rejected`).

API: `POST /api/v1/anomalies/{id}/analyze`, `GET /api/v1/anomalies/{id}/analyses`, `GET /api/v1/proposals?status=`,
`GET /api/v1/proposals/{id}`, `POST /api/v1/proposals/{id}/submit` `{note}`, `POST /api/v1/proposals/{id}/decision` `{verdict, reason}`.
