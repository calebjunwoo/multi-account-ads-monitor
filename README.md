# Mosaic Control Plane

여러 Google Ads 계정을 **읽기 전용으로** 관찰하고, 성과 이상을 근거와 함께 설명하며, 변경안은 사람 승인 워크플로에만 올리는 운영 도구의 백엔드.
원칙: `Read-only first → Suggest → Simulate → Approve → (별도 허가 시) Execute`. **MVP에는 광고 계정을 바꾸는 경로가 없다.**

현재 단계: 기획서 7장 W1(연결 설계·mock 커넥터) + W2(스키마·멱등 동기화). **실제 Google 계정 연결 없음**, 화면 없음.

| 문서 | 내용 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 시작 점검 결과, 구성, DB·격리·동기화·API 설계 |
| [docs/google-ads-readonly-connection.md](docs/google-ads-readonly-connection.md) | 인증·시크릿, `login-customer-id` vs `customer_id`, 계정 1개 읽기 전용 smoke test 설계, 확인 필요 항목 |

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

> 헤더 인증은 **개발용 자리표시자**다. 유효한 ID 쌍을 아는 누구든 그 사용자로 행동할 수 있으므로 localhost 밖에서 켜지 말 것. 실제 인증은 W5.

## 테스트

```bash
.venv/bin/pytest -q
```

테스트는 `mosaic_control_plane` DB 안의 전용 스키마 `mcp_test`를 Alembic으로 만들고 끝나면 지운다(다른 DB·스키마는 건드리지 않음). 쿼리는 `mosaic_app` 역할로 실행해 RLS를 실제로 검증한다.

### 최근 결과 (2026-11-21, Python 3.15.2, PostgreSQL 18.7)

```text
97 passed, 1 warning in 1.48s
```

| 파일 | 개수 | 다루는 것 |
|---|---|---|
| `test_sync.py` | 16 | 멱등 upsert, 같은 키 재호출 시 API 0회, 겹치는 재동기화 **중복 0건**, 전환 재진술 → `revision`, 429 재시도, 토큰 만료, 잘못된 배치 원자적 거부, 감사 기록 |
| `test_isolation.py` | 21 | RLS로 타 테넌트 행 0건(7개 테이블, WHERE 없이도), 컨텍스트 없으면 0건, 타 테넌트 INSERT/UPDATE 차단, 복합 FK, 같은 구글 계정을 두 테넌트가 등록해도 분리 |
| `test_write_disabled.py` | 13 | 쓰기 플래그 거부, 프로토콜에 읽기 메서드만, mutate 거부, `:mutate` 경로 차단, 동기화는 읽기 호출만, `execution_requests` 트리거 |
| `test_schema.py` | 13 | 전 테이블 FORCE RLS + `tenant_id NOT NULL`, `cost_micros BIGINT`, 계정·시크릿 참조 제약, 0 전환 CPA = NULL, 감사 로그 append-only·변조 탐지, 마이그레이션 down/up 왕복 |
| `test_google_ads_connector.py` | 10 | `login-customer-id`(헤더) vs `customer_id`(URL), 비밀 헤더 마스킹, 기본 transport는 네트워크 안 씀, API 버전 pin 강제, int64 문자열 파싱 |
| `test_api.py` | 9 | 역할 검사(viewer는 동기화 불가), 응답에 통화·타임존·micros 단위, `cpa_micros: null`, 타 테넌트 403/404, 실행 엔드포인트 403 |
| `test_review_fixes.py` | 10 | GPT 2차 검토로 고친 10건의 회귀 테스트 |
| `test_money_time.py` | 5 | CPA null, micros 정수 연산, 표시용 통화, 계정 타임존별 날짜 |

경고 1건: Starlette의 `TestClient`가 `httpx` 대신 `httpx2`를 권장한다는 DeprecationWarning(동작 영향 없음).

## 안전 경계
- 실제 Google Ads 호출, 광고 변경, 배포, 결제, 권한 확장 없음. 실계정 작업은 사용자 승인 후 별도 단계.
- 비밀값은 코드·DB·로그에 남기지 않는다(`connections.secret_ref`는 참조만 허용하는 CHECK, 요청 로그는 마스킹).
- `MOSAIC_WRITE_ENABLED=true`면 앱이 뜨지 않는다. 실행 요청 테이블은 트리거로 막혀 있다.
- 앱 DB 역할이 RLS를 우회하는 역할이면 앱이 뜨지 않는다.

## 다음 작업 3개
1. **MCP-002 실계정 1개 읽기 전용 smoke test (사용자 승인 필요)** — `docs/google-ads-readonly-connection.md` §5 체크리스트를 사용자가 콘솔에서 확인 → httpx transport 1개 추가 → §4 단계 1~6 실행. 통과 조건: 캠페인 ID 조회, 쓰기 0건.
2. **W2 마무리: reconciliation report + 스케줄러** — 실데이터 30개 지표 표본을 Google Ads UI/리포트와 대조해 차이(타임존·귀속·지연)를 문서화, 하루 1~2회 lookback 동기화 작업(작업 테이블 기반), stale-data 표시.
3. **CI와 정적 검사** — GitHub Actions(PostgreSQL 서비스 + `alembic upgrade` + pytest), ruff/mypy 추가. 그다음 W3 규칙 기반 이상 감지(CPA·지출 급증·전환 급감·예산 소진, 최소 표본·전환 지연 보류).
