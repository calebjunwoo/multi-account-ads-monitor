# Mosaic Control Plane — Architecture (W1–W3)

> 상태: 2026-11-21, 첫 개발 세션 결과. 실제 Google Ads 계정 연결은 **하지 않았음**(mock만).
> 기획서: `01_MOSAIC_CONTROL_PLANE.md` v1.0 (2026-11-20).

## 0. 시작 시점 점검 결과 (Codex 지시문 1번)

| 항목 | 확인 결과 |
|---|---|
| 기존 Mosaic Desk 코드 | 이 컴퓨터에 없음(상위 세션에서 확인). 과거 설명된 `/operations` 화면·샘플 데이터 4개사는 **검증 불가** → 재사용 결정 보류, 백엔드부터 새로 시작 |
| 저장소 | `mosaic-control-plane/` 새 git 저장소(커밋 없음). 다른 프로젝트(GENESIS, Revenue)와 코드·DB 공유 없음 |
| 런타임 | Python **3.15.2** (기획서 권장 3.12/3.13과 다름). FastAPI 0.165 / SQLAlchemy 2.1 / Alembic 1.20 / psycopg 3.3 / pydantic 2.14 모두 3.15 휠로 설치·테스트 통과. `pyproject.toml`은 `>=3.12` 로 열어 둠 |
| DB | PostgreSQL 18.7 (Homebrew, localhost, trust 인증), DB `mosaic_control_plane`. pgvector는 설치돼 있으나 이 프로젝트 W1/W2에선 미사용 |
| 화면 | 없음. 기존 화면 diff 없음(변경할 기존 화면이 없음) |

## 1. 구성도 (현재 구현 범위 굵게)

```text
Google Ads (MCC / client)                  ← 실제 연결 없음 (승인 후 별도 단계)
      │ OAuth / developer-token / login-customer-id
      ▼
**ReadOnlyAdsConnector (protocol)**
   ├─ **MockGoogleAdsConnector**   (테스트·로컬 데모, 장애 주입·재진술 지원)
   └─ **GoogleAdsReadOnlyConnector** (요청 구성·응답 파싱만, live transport 미연결)
      │
      ▼
**sync.run_sync**  ── idempotency_key / 재시도 / 검증 / 원자적 upsert
      │
      ▼
**PostgreSQL (RLS + composite FK)**  ── campaign_daily_metrics, sync_runs, audit_events …
      │
      ▼
**FastAPI /api/v1** (accounts, metrics, sync-runs, audit-events, execution-requests=403)
      │
      ▼
(W3+) rules → anomalies → AI 설명기 → proposals → 사람 승인 → (P1) execution gate
```

## 2. 코드 배치

| 경로 | 역할 |
|---|---|
| `src/mosaic_cp/config.py` | 설정. `MOSAIC_WRITE_ENABLED=true`면 **기동 자체를 거부** |
| `src/mosaic_cp/db.py` | `tenant_tx()` — 트랜잭션마다 `SET LOCAL ROLE mosaic_app` + `app.tenant_id` 설정 |
| `src/mosaic_cp/connectors/base.py` | 읽기 전용 프로토콜(쓰기 메서드 없음), `refuse_write()` |
| `src/mosaic_cp/connectors/mock_google_ads.py` | mock 어댑터 |
| `src/mosaic_cp/connectors/google_ads.py` | 실제 커넥터 골격: GAQL, 헤더, 경로 allowlist |
| `src/mosaic_cp/sync.py` | 멱등 동기화 |
| `src/mosaic_cp/audit.py` | append-only + 테넌트별 해시 체인 |
| `src/mosaic_cp/money.py`, `timeutil.py` | micros·CPA·표시용 통화, 계정 현지 날짜 |
| `src/mosaic_cp/api/main.py` | FastAPI 앱 |
| `migrations/versions/0001_initial_schema.py` | 전체 스키마(SQL 우선) |

## 3. DB 설계

### 3.1 테넌트 격리 — 3겹
1. **RLS (DB가 강제)**: tenant 소유 12개 테이블 모두 `ENABLE` + `FORCE ROW LEVEL SECURITY`.
   정책: `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`.
   설정이 없으면 NULL → **0행**. 앱은 소유자가 아닌 `mosaic_app` 역할(NOLOGIN, NOSUPERUSER, NOBYPASSRLS)로
   `SET LOCAL ROLE` 해서 쿼리한다. (테이블 소유자·슈퍼유저는 RLS를 우회하므로 이 전환이 핵심.)
2. **복합 FK**: 자식 테이블은 `(tenant_id, account_id[, campaign_id])`로 부모를 참조. RLS를 우회하는 소유자라도
   A 테넌트 지표를 B 테넌트 캠페인에 붙일 수 없다.
3. **앱 레벨 필터**: 모든 repository 쿼리에 `WHERE tenant_id = :t` 명시(방어 심층화).

`users`는 전역 신원이라 tenant_id가 없고, 테넌트 접근은 `memberships(tenant_id, user_id, role)`로만 열린다.
`mosaic_app`은 `users`에 **아무 권한도 없고**(이메일 열람 불가), `tenants`엔 SELECT만 있다(프로비저닝은 소유자 트랜잭션 전용).

### 3.2 핵심 테이블
| 테이블 | 핵심 제약 |
|---|---|
| `ad_accounts` | `provider_customer_id` 10자리 숫자(대시 제거 후 저장), `manager_customer_id`(=login-customer-id 후보) 별도 컬럼·서로 달라야 함, `currency_code` ISO 3자리 대문자, `timezone` IANA. `UNIQUE(tenant_id, provider, provider_customer_id)` → 같은 구글 계정을 다른 테넌트가 각자 등록 가능하되 서로 안 섞임 |
| `connections` | 토큰 본문 저장 금지: `secret_ref`는 `env:// keychain:// gcp-sm:// aws-sm:// vault://` 참조만 CHECK로 허용 |
| `sync_runs` | `UNIQUE(tenant_id, account_id, idempotency_key)`, `attempt`, `error_code`/`retryable`, `status='failed' ⇔ error_code NOT NULL` |
| `campaigns` | `provider_campaign_id`(외부 키 원문)와 내부 UUID 분리. `name`은 **신뢰하지 않는 텍스트**(prompt injection 표면) |
| `campaign_daily_metrics` | `UNIQUE(tenant_id, account_id, campaign_id, date_local)`, `cost_micros BIGINT ≥ 0`, `conversions NUMERIC(20,6)`, `currency_code` 스냅샷, `source`/`source_version`/`payload_hash`/`revision`, `first/last_sync_run_id`, `fetched_at`(UTC) |
| `campaign_daily_kpis` (view) | `security_invoker=true`(RLS 적용). `cpa_micros = CASE WHEN conversions > 0 … END` → **0 전환이면 NULL**. 비율은 NUMERIC 유지(소수 전환으로 bigint 초과 방지), API에서 정수로 변환 |
| `first/last_sync_run_id` | `(tenant_id, account_id, run_id)` 복합 FK → 다른 계정·테넌트의 실행을 가리킬 수 없음 |
| `anomalies`, `proposals`, `approvals` | W3~W5용 골격. proposal 상태 `draft/pending_review/needs_review/approved/rejected/expired`, 승인자는 같은 테넌트 membership이어야 함(복합 FK) |
| `execution_requests` | **INSERT/UPDATE 트리거가 무조건 예외** → P1 승인 전엔 소유자도 못 씀 |
| `audit_events` | UPDATE/DELETE 트리거 차단 + `mosaic_app`에 UPDATE/DELETE 권한 없음 + `prev_hash→event_hash` 체인(`verify_chain`) |

### 3.3 정합성 규칙
- 비용은 `cost_micros` 정수로만 저장·계산. 통화 변환/소수점은 표시(`format_money`)에서만. float는 거부(`TypeError` / 검증 실패).
- `date_local`은 **계정 타임존 기준 날짜**(Google Ads `segments.date`와 동일 기준). 적재 시각 `fetched_at`·`updated_at`은 UTC `timestamptz`.
- 기본 동기화 창: 계정 현지 기준 `[오늘-14일, 어제]` (`MOSAIC_CONVERSION_LOOKBACK_DAYS`). 전환 재진술을 덮어쓰기 위해.
- CPA: 앱(`money.cpa_micros`)과 SQL view가 같은 규칙(0/NULL 전환 → NULL, half-up 반올림).

## 4. 동기화(멱등성)

1. 실행권 선점은 `INSERT … ON CONFLICT DO NOTHING RETURNING` (같은 키 동시 첫 호출도 안전).
   이미 `succeeded`이거나 30분 임대 안의 `running`이면 **API 재호출 없이** 기존 결과 반환. 같은 키를 다른 날짜 창에 쓰면 422.
2. 이전 시도가 `failed`이거나 임대가 끝난 `running`(죽은 작업)이면 같은 행을 `attempt+1`로 넘겨받는다.
   실패 기록은 그 시도(attempt)가 소유한 경우에만 덮어쓴다.
3. 네트워크 I/O 동안 DB 트랜잭션을 열어 두지 않는다.
4. 배치 검증: customer_id 일치, 통화 일치, 날짜 창 내, 정수·비음수, **배치 내 중복 키** 거부 → 하나라도 실패하면 아무것도 쓰지 않음.
5. 관측 시각 `fetched_at`은 **요청 직전**에 잡는다. 한 트랜잭션에서 campaign upsert → 창 안의 기존 지표 행을 `FOR UPDATE`로 잠그고 행마다 판정:
   없음 → insert / 저장된 관측이 더 최신 → **stale(건너뜀)** / 해시 같음 → `fetched_at`만 갱신 / 해시 다름 → 값 갱신 + `revision+1`.
   inserted/updated/unchanged/stale 집계를 `sync_runs`에 기록. 해시와 DB 바인딩 모두 `numeric(20,6)`과 같은 half-up 반올림 값 사용.
6. 커넥터 오류는 `RATE_LIMITED`(재시도 가능), `AUTH_EXPIRED`(불가), `UPSTREAM_UNAVAILABLE`, `CONNECTOR_UNEXPECTED`(파싱 오류 등), `DATA_VALIDATION`, `DB_WRITE_FAILED`로 기록 + 감사 이벤트. 어떤 예외도 run을 `running`으로 남기지 않는다.

## 5. API (현재 구현)

| 메서드 | 경로 | 비고 |
|---|---|---|
| GET | `/healthz` | `write_enabled:false` 노출 |
| GET | `/api/v1/accounts` | 테넌트 범위 |
| GET | `/api/v1/accounts/{id}/metrics?from&to` | `currency_code`, `timezone`, `cost_unit:"micros"`, `date_basis:"account_local_date"`, `cpa_micros`(null 가능), `row_id`(근거 링크용) |
| POST | `/api/v1/sync-runs` | owner/operator만, `idempotency_key` 필수 |
| GET | `/api/v1/audit-events` | 테넌트 범위 |
| POST | `/api/v1/execution-requests` | **항상 403** (쓰기 경로 비활성의 명시적 표식) |

인증은 **개발용 자리표시자**: `X-Tenant-Id` + `X-User-Id` 헤더를 `memberships`로 확인. 기본값은 꺼짐(`MOSAIC_DEV_HEADER_AUTH=false` → 401).
ID 쌍만 알면 사칭 가능하므로 localhost 전용. 실제 인증(OIDC/세션)은 W5.
앱은 기동 시 실효 DB 역할이 슈퍼유저/`BYPASSRLS`면 시작을 거부한다(`assert_rls_effective`).
남이 아닌 테넌트를 주장하면 403, 남의 account_id를 자기 테넌트로 조회하면 404(존재 여부 노출 안 함).

## 6. 쓰기 경로 비활성 (5겹)
1. 설정: `MOSAIC_WRITE_ENABLED=true`면 Settings 검증 실패.
2. 프로토콜: `ReadOnlyAdsConnector`에 읽기 4개 메서드만 존재(테스트로 고정).
3. 커넥터: `mutate()`는 `WriteDisabledError`. 실제 커넥터는 요청 경로를 allowlist(`listAccessibleCustomers`, `googleAds:search`, `googleAds:searchStream`)로 **생성 시점·전송 직전 두 번** 검사, `:mutate` 포함 경로는 무조건 거부.
4. DB: `execution_requests` 트리거.
5. API: `/execution-requests` 403.

## 7. 다음 단계와의 연결
- W1 남은 것: 실계정 1개 읽기 전용 smoke test (사용자 승인·콘솔 확인 필요) → `docs/google-ads-readonly-connection.md`.
- W2 남은 것: 30개 지표 샘플 대조 reconciliation report(실데이터 필요), stale-run 처리, 스케줄러.
- CI(GitHub Actions)·ruff/mypy는 아직 없음.

## 8. 2차 검토 기록
- 2026-11-21 GPT(codex exec, read-only)에 코드 검토를 맡겨 10건을 받았고, 직접 확인한 결과 모두 실제 문제여서 전부 수정했다:
  헤더 사칭(기본 off), 빈 앱 역할 시 RLS 우회(기동 거부), `users` 전체 열람, 같은 키 동시 첫 호출 경쟁, `running` 고착(임대·전체 예외 처리),
  늦게 끝난 오래된 배치의 덮어쓰기(관측 시각 순서), sync_run FK 경계, 해시/numeric 반올림 불일치, CPA bigint 오버플로, 잘못된 컨텍스트의 체인 검증.
  회귀 테스트: `tests/test_review_fixes.py`.

## 9. W2 마무리 + W3 (2026-11-21, 마이그레이션 0002)

### 스케줄러 (`scheduler.py`, `sync_jobs`)
- 계정마다 현지 시각 슬롯(`ad_accounts.sync_hours_local`, 기본 06·18시). 가장 최근에 도래한 슬롯 하나만
  `sync_jobs`에 만든다(`ON CONFLICT DO NOTHING`). 창은 `[현지 오늘−14일, 어제]`.
- 작업 선점은 `FOR UPDATE SKIP LOCKED`라 워커 여러 개가 동시에 돌아도 안전하다. 1시간 넘게 `running`인 작업은 회수한다.
- 동기화 키는 `sched:<slot>`. 실패하면 같은 sync_run을 `attempt+1`로 재시도한다.
- 재시도: 429는 15분부터, 그 밖의 일시 오류는 5분부터 지수 백오프(최대 6시간), `max_attempts` 후 `dead`.
  `AUTH_EXPIRED`·검증 실패는 자동 재시도하지 않고, `AUTH_EXPIRED`면 그 계정의 새 작업 계획을 멈춘다.
- `ad_accounts.sync_health / last_success_at / last_error_code / last_error_at`가 모든 동기화 결과를 기록한다.
- 테넌트 순회: `mosaic_due_tenants()` SECURITY DEFINER 함수는 **테넌트 id만** 돌려준다. PUBLIC 실행 권한은 없고
  `mosaic_app`만 실행할 수 있다. 데이터 접근은 여전히 테넌트별 RLS 트랜잭션에서 한다.
  운영 환경에서는 함수 소유자(마이그레이션 역할)가 BYPASSRLS여야 하며, 아니면 빈 목록이 나온다(안전 쪽 실패).

### stale-data 표시 (`freshness.py`)
`NEVER_SYNCED`, `SYNC_TOO_OLD`(`stale_after_hours`, 기본 36), `DATA_BEHIND`(현지 어제까지 데이터 없음),
`AUTH_EXPIRED`/`FAILING`. 계정 목록·지표 API 응답에 `freshness` 블록으로 붙고, 이상 감지는 stale이면 전부 보류한다.

### 대조 리포트 (`reconcile.py`)
저장된 값 30개를 고정 seed로 뽑아 기준값(실제로는 Google Ads UI/리포트 내보내기)과 비교하고 차이를 분류한다.
**지금은 기준이 mock뿐이라 모든 리포트에 "실데이터 대조 미완료"가 찍힌다.**

### 이상 감지 (`detection/`)
규칙·보류 조건·evidence 형식은 [detection-rules.md](detection-rules.md). API:
`POST /api/v1/accounts/{id}/detect`(owner/operator), `GET /api/v1/anomalies?status=&account_id=`, `GET /api/v1/anomalies/{id}`.

### CI
`.github/workflows/ci.yml`: ruff, mypy, 마이그레이션 왕복, pytest(PostgreSQL 17 서비스, Python 3.13).

### 2차 검토 (W2/W3, 2026-11-21)
GPT(codex exec, read-only)에 W2/W3 변경분 검토를 맡겨 8건을 받았고, 확인 후 전부 수정했다(`tests/test_review2_fixes.py`):
1. 회수된 작업·재시도된 sync_run을 이전 워커/시도가 덮어쓰던 문제 → `locked_by + attempts`, `sync_runs.attempt` 소유권 확인, 밀려난 시도는 `superseded`.
2. `data_through`를 마지막 행 날짜로 잡아 0활동 날을 "데이터 없음"으로 보던 문제 → 성공한 sync_runs의 **수집 범위**(`covered_ranges`)로 판단, 범위 밖은 `MISSING_DATA`.
3. 비교 구간 비용 0 → 0으로 나누기 → `INSUFFICIENT_SAMPLE` 보류.
4. 0001 시절 계정 단위 중복 anomaly가 있으면 0002가 실패 → 마이그레이션에서 중복 정리(proposal이 참조하면 정리하지 않고 실패).
5. 중지/연결 해제 계정의 대기 작업 실행 → 선점 시 계정 상태 확인.
6. 전환 지연 검사가 현재 구간만 보던 문제 → 비교 구간까지 검사.
7. 백오프·잠금 시각을 순회 시작 시각으로 계산 → 선점/실패 시점의 시계 사용.
8. 예산 사용률을 반올림 후 비교 → 정확한 값으로 비교하고 표시할 때만 반올림.
