# Mosaic Control Plane

여러 Google Ads 계정을 **읽기 전용으로** 관찰하고, 성과 이상을 근거와 함께 설명하며, 변경안은 사람 승인 워크플로에만 올리는 운영 도구의 백엔드.
원칙: `Read-only first → Suggest → Simulate → Approve → (별도 허가 시) Execute`. **MVP에는 광고 계정을 바꾸는 경로가 없다.**

현재 단계: 기획서 7장 W1~W5 백엔드 — 연결 설계·mock 커넥터, 스키마·멱등 동기화·스케줄러·대조 리포트 형식, 규칙 기반 이상 감지, AI 설명기 계약·검증기·평가셋(가짜 모델), 제안 검토·승인 상태 머신. 실계정 읽기 전용 연결(MCP-002)은 **준비만 됨** — [docs/connect-real-account.md](docs/connect-real-account.md).
**실제 Google 계정 연결 없음**, 화면 없음. **실데이터 대조는 아직 하지 않음**(대조 리포트는 mock 기준으로만 생성).

| 문서 | 내용 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 시작 점검 결과, 구성, DB·격리·동기화·API 설계 |
| [docs/google-ads-readonly-connection.md](docs/google-ads-readonly-connection.md) | 인증·시크릿, `login-customer-id` vs `customer_id`, 계정 1개 읽기 전용 smoke test 설계, 확인 필요 항목 |
| [docs/connect-real-account.md](docs/connect-real-account.md) | **사용자용** 실계정 연결 안내(Cloud 프로젝트, Explorer 접근, OAuth, Keychain, smoke test) — 공식 문서 확인일 2026-11-23 |
| [docs/detection-rules.md](docs/detection-rules.md) | 이상 감지 규칙 4종, 보류 조건, evidence JSON 형식 |
| [docs/explainer-and-review.md](docs/explainer-and-review.md) | AI 설명기 계약·검증 규칙, 제안 상태 머신·역할 |
| [docs/reports/explainer-eval.md](docs/reports/explainer-eval.md) | 설명기 평가 리포트 42건 (**가짜 모델 기준**, 실제 LLM 미평가) |
| [docs/reports/reconciliation-mock-sample.md](docs/reports/reconciliation-mock-sample.md) | 대조 리포트 예시 (**mock 기준, 실데이터 대조 미완료**) |

## 요구 사항
- Python 3.12+ (이 저장소는 **3.15.2**에서 개발·테스트. 기획서 권장은 3.12/3.13 — 고정 버전은 `requirements.lock.txt`)
- PostgreSQL 16+ (개발: Homebrew 18.7, `localhost`, DB `mosaic_control_plane`)

## 설치

```bash
cd mosaic-control-plane
```

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

RLS용 앱 역할(로그인 불가, 슈퍼유저 아님) 만들기 — 한 번만:

```bash
/opt/homebrew/opt/postgresql@18/bin/psql -d mosaic_control_plane -f scripts/bootstrap_local_roles.sql
```

마이그레이션:

```bash
.venv/bin/alembic upgrade head
```

## 실행 (mock 데이터)

```bash
cp .env.example .env
```

`.env`에서 로컬 전용으로 `MOSAIC_DEV_HEADER_AUTH=true`로 바꾼 뒤:

```bash
.venv/bin/python scripts/seed_demo.py
```

```bash
.venv/bin/uvicorn --factory mosaic_cp.api.main:app_factory --host 127.0.0.1 --port 8791
```

시드 스크립트가 출력한 `X-Tenant-Id`, `X-User-Id`, `account_id`로 호출:

```bash
curl -s -H "X-Tenant-Id: <tenant>" -H "X-User-Id: <user>" -H 'content-type: application/json' -X POST localhost:8791/api/v1/sync-runs -d '{"account_id":"<account>","from":"2026-11-01","to":"2026-11-07","idempotency_key":"demo-1"}'
```

```bash
curl -s -H "X-Tenant-Id: <tenant>" -H "X-User-Id: <user>" "localhost:8791/api/v1/accounts/<account>/metrics?from=2026-11-01&to=2026-11-07"
```

이상 감지 실행과 조회:

```bash
curl -s -H "X-Tenant-Id: <tenant>" -H "X-User-Id: <user>" -X POST localhost:8791/api/v1/accounts/<account>/detect
```

```bash
curl -s -H "X-Tenant-Id: <tenant>" -H "X-User-Id: <user>" "localhost:8791/api/v1/anomalies?status=open"
```

스케줄러 한 번 돌리기(계정 현지 06:00·18:00 슬롯, cron/launchd로 5분마다 호출하는 용도):

```bash
.venv/bin/python scripts/run_scheduler.py
```

대조 리포트 다시 만들기(mock 기준):

```bash
.venv/bin/python scripts/reconciliation_report.py
```

> 헤더 인증은 **개발용 자리표시자**다. 유효한 ID 쌍을 아는 누구든 그 사용자로 행동할 수 있으므로 localhost 밖에서 켜지 말 것. 실제 인증은 W5.

## 테스트

```bash
.venv/bin/pytest -q
```

테스트는 `mosaic_control_plane` DB 안의 전용 스키마 `mcp_test`를 Alembic으로 만들고 끝나면 지운다(다른 DB·스키마는 건드리지 않음). 쿼리는 `mosaic_app` 역할로 실행해 RLS를 실제로 검증한다.

### 최근 결과 (2026-11-23, Python 3.15.2, PostgreSQL 18.7)

```text
268 passed, 1 warning
ruff check: All checks passed!   mypy: Success: no issues found in 21 source files
```

| 파일 | 개수 | 다루는 것 |
|---|---|---|
| `test_explainer.py` | 53 | 평가셋 42건(이상 10·정상 10·누락/지연 10·악성 출력 12) 전부 통과 게이트, 숫자·날짜·row id 검증, 인과 단정 거부, 신뢰도는 앱이 산정, 캠페인 이름 등 비신뢰 텍스트 미전달 |
| `test_review.py` | 27 | 분석→초안→제출→승인/반려/만료, 잘못된 역할·자기 승인·타 테넌트 차단, **DB 트리거로 승인 우회 차단**(직접 SQL 포함), 승인 후에도 실행 불가 |
| `test_live_connector.py` | 21 | live 전송 허용 경로만, `:mutate` 네트워크 전 차단, 401/429/5xx/접근 수준 오류 매핑, 토큰 갱신, OAuth PKCE·state·Keychain 저장(토큰 미출력), smoke test 쓰기 0건 — 네트워크·실제 Keychain 미사용 |
| `test_rules.py` | 31 | **손으로 만든 이상 판정 사례**: CPA 상승, 지출 급증, 전환 급감, 예산 소진 위험의 경계값, 보류(STALE/MISSING/INSUFFICIENT_SAMPLE/CONVERSION_LAG/NO_BUDGET), evidence 계약 |
| `test_detection.py` | 11 | mock 51일 이력 → 동기화 → 감지 → API. evidence row id가 실제 같은 테넌트 행인지, 다시 실행해도 멱등인지, 테넌트 격리 |
| `test_scheduler.py` | 14 | 계정 현지 시각 슬롯, 계획 멱등, 429 백오프 후 성공, 토큰 만료 시 실패·계획 중단, 최대 시도 후 dead, 죽은 워커의 작업 회수, freshness(stale 표시) |
| `test_reconcile.py` | 4 | 표본 30개, 재현 가능한 표본 추출, 차이 분류, "실데이터 대조 미완료" 표기 |
| `test_sync.py` | 16 | 멱등 upsert, 같은 키 재호출 시 API 0회, 겹치는 재동기화 **중복 0건**, 전환 재진술 → `revision`, 429 재시도, 토큰 만료, 잘못된 배치 원자적 거부 |
| `test_isolation.py` | 21 | RLS로 타 테넌트 행 0건, 컨텍스트 없으면 0건, 타 테넌트 INSERT/UPDATE 차단, 복합 FK, 같은 구글 계정을 두 테넌트가 등록해도 분리 |
| `test_write_disabled.py` | 13 | 쓰기 플래그 거부, 프로토콜에 읽기 메서드만, mutate 거부, `:mutate` 경로 차단, `execution_requests` 트리거 |
| `test_schema.py` | 13 | FORCE RLS + `tenant_id NOT NULL`, `cost_micros BIGINT`, 시크릿 참조 제약, 0 전환 CPA = NULL, 감사 로그 append-only·변조 탐지, 마이그레이션 왕복 |
| `test_google_ads_connector.py` | 10 | `login-customer-id`(헤더) vs `customer_id`(URL), 비밀 헤더 마스킹, 네트워크 미사용, 버전 pin 강제 |
| `test_review_fixes.py` | 10 | 1차 GPT 검토로 고친 10건의 회귀 테스트 |
| `test_review2_fixes.py` | 10 | 2차 GPT 검토(W2/W3)로 고친 8건의 회귀 테스트 |
| `test_api.py` | 9 | 역할 검사, 단위·통화·타임존 표기, `cpa_micros: null`, 타 테넌트 403/404, 실행 엔드포인트 403 |
| `test_money_time.py` | 5 | CPA null, micros 정수 연산, 계정 타임존별 날짜 |

경고 1건: Starlette의 `TestClient`가 `httpx` 대신 `httpx2`를 권장한다는 DeprecationWarning(동작 영향 없음).

### CI
`.github/workflows/ci.yml`: PostgreSQL 17 서비스 + Python 3.13에서 ruff → mypy → 앱 역할 생성 → `alembic upgrade/downgrade/upgrade` → pytest.

## 안전 경계
- 실제 Google Ads 호출, 광고 변경, 배포, 결제, 권한 확장 없음. 실계정 작업은 사용자 승인 후 별도 단계.
- 비밀값은 코드·DB·로그에 남기지 않는다(`connections.secret_ref`는 참조만 허용하는 CHECK, 요청 로그는 마스킹).
- `MOSAIC_WRITE_ENABLED=true`면 앱이 뜨지 않는다. 실행 요청 테이블은 트리거로 막혀 있다.
- 앱 DB 역할이 RLS를 우회하는 역할이면 앱이 뜨지 않는다.

## 다음 작업 3개
1. **(사용자) 실계정 연결 → smoke test** — [docs/connect-real-account.md](docs/connect-real-account.md) 1~4단계. `PASSED`가 나오면 W1 통과.
2. **실계정 읽기 동기화 + 실데이터 대조** — 승인 후 계정 1개를 lookback 동기화하고, 대조 리포트를 Google Ads 화면 값 30개와 비교해 다시 생성한다(지금은 mock 기준).
3. **실제 LLM 연결 + 평가** — 제공자·모델을 정하고 키를 Keychain 참조로 넣은 뒤, 같은 42건 평가셋을 실제 모델로 돌려 통과율과 거절 사유를 기록한다. 이와 함께 실제 인증(OIDC)으로 개발용 헤더 인증을 대체한다(W5 남은 부분).
