# Google Ads 읽기 전용 연결 설계

> **2026-11-23 갱신:** 실제 연결 절차는 [connect-real-account.md](connect-real-account.md)를 따른다.
> 공식 문서 확인 결과 **developer token은 2026-09-09에 폐지**됐고 접근 수준은 Google Cloud 프로젝트에 붙는다.
> 아래 표의 developer token 항목은 더 이상 필요 없다. 코드는 developer token을 보내지 않는다.

> 상태: **설계만**. 실제 OAuth 동의, 토큰 발급, API 호출은 하지 않았다.
> 아래 "확인 필요" 항목은 2026-11 기준 Google 공식 문서·콘솔에서 사용자가 직접 확인해야 한다(기획서 §3 주의사항).
> API 버전은 코드에 박지 않는다 — 구현 시 공식 릴리스 노트에서 골라 `GOOGLE_ADS_API_VERSION`에 pin.

## 1. 필요한 자격 요소와 보관 위치

| 요소 | 무엇인가 | 보관 | 코드/DB에 남는 것 |
|---|---|---|---|
| Developer token | Google Ads API 사용 승인 토큰(관리자 계정 단위) | secret manager (로컬은 macOS Keychain 또는 `.env`, git 제외) | `connections.secret_ref` 같은 **참조 문자열**만 |
| OAuth client (id/secret) | Google Cloud 프로젝트의 OAuth 클라이언트 | secret manager | 참조만 |
| Refresh token | 사용자가 동의한 뒤 받은 장기 토큰 | secret manager | 참조만 (DB CHECK가 원문 저장을 막음) |
| Access token | refresh token으로 매 요청 전에 얻는 단기 토큰 | 메모리, 요청 단위 | 없음. `access_token_provider()`로 매번 호출 |
| login-customer-id | **우리가 "누구로서" 접근하는지** — 매니저(MCC) 계정 ID | `ad_accounts.manager_customer_id`, `connections.login_customer_id` | 평문 OK(비밀 아님) |
| customer_id | **"누구의" 데이터를 읽는지** — 대상 클라이언트 계정 ID | `ad_accounts.provider_customer_id` | 평문 OK |

로그: `HttpRequest.redacted_headers()`만 로깅 가능(`Authorization`, `developer-token`은 `***`). 테스트로 고정.

## 2. `login-customer-id` vs `customer_id`

```text
            사용자(OAuth 동의한 Google 계정)
                     │ 접근 권한
                     ▼
    매니저 계정 MCC 111-222-3333   ← login-customer-id 헤더 (대시 없이 1112223333)
                     │ 관리
                     ▼
    클라이언트 계정 123-456-7890   ← URL 경로 /customers/1234567890/...
```

- **매니저를 거쳐 접근**: URL의 `customers/{customer_id}`는 대상 클라이언트, 헤더 `login-customer-id`는 매니저.
- **사용자가 클라이언트 계정에 직접 권한이 있음**: `login-customer-id` 헤더를 보내지 않는다(`manager_customer_id = NULL`).
- 둘 다 10자리 숫자로 정규화해 저장·전송(`normalize_customer_id`). 같은 값이면 DB CHECK가 거부.
- `customers:listAccessibleCustomers`는 OAuth 사용자가 **직접** 접근 가능한 계정만 돌려준다 — 매니저 하위 전체 목록이 아니다.
  매니저 하위 계층은 매니저 계정에 `customer_client` 리소스 조회로 확인한다(W1 smoke test 2단계).
- 잘못된 매니저 조합은 mock에서도 오류로 재현하며(`test_wrong_manager_context_fails_cleanly`), `sync_runs.error_code`에 남는다.

## 3. "읽기 전용"을 어떻게 보장하나

Google Ads OAuth 스코프는 사실상 하나(`https://www.googleapis.com/auth/adwords`)이고 **읽기 전용 스코프가 따로 없다**(확인 필요).
즉 토큰 자체는 쓰기도 가능하다고 가정하고, 아래처럼 바깥에서 막는다.

1. **Google 쪽**: 연결에 쓰는 Google 사용자에게 대상 계정의 **읽기 전용(Read only) 접근 수준**만 부여(Google Ads UI의 "액세스 및 보안"). 가장 강한 방어선. — 사용자가 직접 설정
2. **커넥터**: 경로 allowlist (`listAccessibleCustomers`, `googleAds:search`, `googleAds:searchStream`만). `:mutate` 등은 요청 객체를 만들기 전에 `WriteDisabledError`.
3. **앱 설정**: `MOSAIC_WRITE_ENABLED=true`면 기동 실패.
4. **DB**: `execution_requests` 트리거로 실행 요청 자체를 못 만듦.
5. **테스트**: `tests/test_write_disabled.py` (릴리스 차단 테스트).

## 4. 계정 1개 읽기 전용 조회 경로 (W1 smoke test 설계)

사용자 승인 후에만 진행. 모든 단계는 읽기 호출이며 결과는 로컬에만 저장.

| 단계 | 호출 | 통과 조건 |
|---|---|---|
| 0 | (사람) Google Cloud 프로젝트, OAuth 클라이언트, developer token 상태, 읽기 전용 사용자 권한 확인 | 체크리스트 완료 |
| 1 | `GET /{ver}/customers:listAccessibleCustomers` (login-customer-id 없음) | 대상 계정 또는 매니저가 목록에 있음 |
| 2 | (매니저 경유 시) 매니저에 `SELECT customer_client.id, customer_client.level, customer_client.manager FROM customer_client` | 대상 계정이 하위에 있음 |
| 3 | 대상 계정에 `ACCOUNT_GAQL` (customer.currency_code, time_zone) | 통화·타임존을 `ad_accounts`에 기록 |
| 4 | `CAMPAIGNS_GAQL` | **캠페인 ID 조회 성공 = W1 통과 조건** |
| 5 | `campaign_daily_gaql(어제-6, 어제)` → `run_sync` | 중복 0건, `sync_runs.succeeded` |
| 6 | 감사 로그·Google Ads 변경 이력에서 우리 쪽 변경 0건 확인 | 쓰기 0건 |

구현 방법: `GoogleAdsReadOnlyConnector(transport=...)`에 httpx 기반 transport 한 개를 주입(아직 없음).
transport는 `assert_read_only_path`를 다시 거치며, 429/5xx/401을 `RateLimitedError`/`TransientUpstreamError`/`AuthExpiredError`로 매핑한다.
REST의 int64 값은 문자열로 온다 → 파서가 `int()` 변환(테스트 있음).

## 5. 확인 필요(사용자/콘솔)

- [ ] developer token의 현재 접근 수준과 2026년 변경된 API 접근 정책(Cloud 프로젝트 연결 방식) — https://developers.google.com/google-ads/api/docs/api-policy/developer-token
- [ ] OAuth 사용자 흐름 vs 서비스 계정 중 어떤 경로를 쓸지, 동의 화면 게시 상태(테스트/프로덕션)
- [ ] 쓸 API 버전(지원 종료일 포함) — 공식 릴리스 노트에서 pin
- [ ] 대상 계정 1개와(필요 시) 매니저 계정 ID, 그 Google 사용자의 접근 수준이 **읽기 전용**인지
- [ ] 대상 계정 통화·타임존(나중에 API 값과 대조)
- [ ] 비밀값 보관 위치(로컬 Keychain / 클라우드 secret manager)

## 6. 날짜·통화·전환 차이 메모 (DoD "차이 설명 문서"의 초안)
- `segments.date`는 계정 타임존 날짜 → 그대로 `date_local`. UTC 기준 리포트와 하루 어긋날 수 있다.
- `metrics.cost_micros`는 계정 통화 micros. 계정 통화는 생성 후 바뀌지 않는다는 가정이지만, 바뀌면 검증 실패로 동기화가 멈추게 함.
- `metrics.conversions`는 소수 가능(데이터 기반 귀속). 귀속 모델·전환 지연 때문에 과거 날짜가 바뀐다 → lookback 재수집 + `revision`.
- 0 전환 CPA는 `null`. UI·AI 설명에서 "0원"으로 표기 금지.
