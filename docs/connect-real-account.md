# 내 Google Ads 계정 연결하기 (읽기 전용, MCP-002)

> 이 문서는 **사용자가 직접** 따라 하는 안내서다. 비밀값(클라이언트 시크릿, 토큰)은 채팅에 붙여 넣지 않는다.
> 비밀값은 스크립트가 macOS Keychain에만 저장한다.
> 공식 문서 확인일: **2026-11-23**. 아래 링크의 내용이 바뀌었으면 링크 쪽을 따른다.

## 0. 먼저 알아 둘 변경 사항 (2026)

| 내용 | 출처 |
|---|---|
| **Developer token은 2026-09-09에 폐지됐다.** 새 사용자는 developer token도, 관리자(MCC) 계정도 필요 없다. 접근 수준은 OAuth 클라이언트를 가진 **Google Cloud 프로젝트**에 붙는다. 토큰을 보내도 API가 무시한다. | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| API를 켜면 **Test** 접근 수준이 된다. Test는 **테스트 계정만** 읽을 수 있다. 실제 계정을 읽으려면 **Explorer** 이상이 필요하다. Explorer는 Cloud Console의 Google Ads API 개요 페이지에서 신청하고, 대부분 자동으로 승인된다. 실계정 기준 하루 2,880 operations까지 쓸 수 있다. | [Access levels](https://developers.google.com/google-ads/api/docs/api-policy/access-levels), [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| Test 접근 프로젝트로 실계정을 부르면 v25 이상에서 `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION` 오류가 난다. 이 경우 smoke test는 `ACCESS_LEVEL`로 실패한다. | 위 문서 |
| 현재 API 버전은 **v26**(최신 v26.2, 2026-11-11)이고, v26.x는 2027년 11월에 종료된다. Mosaic은 `v26`으로 고정한다. | [Release notes](https://developers.google.com/google-ads/api/docs/release-notes), [Sunset dates](https://developers.google.com/google-ads/api/docs/sunset-dates) |
| OAuth 스코프는 `https://www.googleapis.com/auth/adwords` 하나뿐이다. **읽기 전용 스코프는 없다.** 그래서 읽기 전용은 ① Google Ads 계정 안의 사용자 권한과 ② Mosaic 코드의 경로 허용 목록으로 지킨다. | [REST auth](https://developers.google.com/google-ads/api/rest/auth), [Single-user auth](https://developers.google.com/google-ads/api/docs/oauth/single-user-authentication) |
| 데스크톱 앱은 **루프백(127.0.0.1) + PKCE**를 쓴다. 복사해 붙여 넣는 방식(OOB)은 더 이상 지원되지 않는다. | [OAuth for desktop apps](https://developers.google.com/identity/protocols/oauth2/native-app) |
| OAuth 동의 화면이 **"테스트(Testing)" 게시 상태**이면 refresh token이 **7일 뒤 만료**된다. 만료되면 연결 스크립트를 다시 실행한다. | [Refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) |
| 단일 사용자 인증 안내에는 Google 계정에 **패스키가 설정돼 있어야 한다**는 조건이 적혀 있다(보안 대기 7일이 걸릴 수 있음). Google은 서비스 계정 방식을 권장하지만, 개인 계정 하나를 연결하는 지금은 사용자 인증이 더 간단하다. | [Single-user auth](https://developers.google.com/google-ads/api/docs/oauth/single-user-authentication) |
| 매니저(MCC)를 거쳐 접근할 때만 `login-customer-id` 헤더가 필요하다. 고객 ID는 대시 없이 10자리로 쓴다. | [REST auth](https://developers.google.com/google-ads/api/rest/auth) |

## 1. Google Cloud 프로젝트 준비 (Cloud Console)

1. https://console.cloud.google.com 에서 새 프로젝트를 만든다(예: `mosaic-control-plane`). 공식 문서의 알려진 문제에 따르면, 무료 체험 중이거나 결제가 정지된 프로젝트는 Explorer/Basic 신청이 거절될 수 있다.
2. **API 및 서비스 → 라이브러리**에서 "Google Ads API"를 찾아 **사용 설정**한다.
3. **Google Ads API → 개요** 페이지에서 접근 수준을 확인하고 **Explorer access를 신청**한다.
   신청 권한은 프로젝트 Owner/Editor/Quota Administrator/Service Usage Admin에게 있다.
4. **OAuth 동의 화면**: 사용자 유형은 "외부"(개인 Gmail이면 이것밖에 없음)로 하고, 게시 상태는 "테스트"로 둔다.
   **테스트 사용자**에 본인 Google 계정을 추가한다. 이 상태에서는 토큰이 7일마다 만료된다는 점을 기억해 둔다.
5. **사용자 인증 정보 → OAuth 클라이언트 ID 만들기**에서 애플리케이션 유형을 **데스크톱 앱**으로 고른다.
   만든 뒤 **JSON 다운로드**를 누르면 `client_secret_….json` 파일이 생긴다. 이 파일은 비밀이므로 채팅에 올리지 않는다.

## 2. Google Ads 계정 쪽 준비

1. 읽을 계정의 **고객 ID**(10자리, 화면 우상단 `123-456-7890` 형식)를 확인한다.
2. 연결에 쓸 Google 계정이 그 Ads 계정에 **"읽기 전용(Read only)" 접근 수준**만 갖도록 한다.
   위치는 Google Ads → 관리자 → 액세스 및 보안이다. 이것이 가장 강한 읽기 전용 보장이다.
3. 계정에 직접 권한이 없고 **매니저(MCC) 계정을 통해서만** 접근한다면, 그 매니저 ID를 메모해 둔다. 이 값이 `login-customer-id`다.

## 3. 연결 스크립트 실행 (본인 터미널에서)

```bash
cd ~/AI.cowork/mosaic-control-plane
```

```bash
.venv/bin/python scripts/connect_google_ads.py --client-secrets ~/Downloads/client_secret_XXXX.json
```

- 브라우저가 열린다. 본인 계정으로 로그인하고 동의한다("확인되지 않은 앱" 경고가 나오면 본인 프로젝트이므로 계속 진행).
- OAuth 클라이언트 ID·시크릿과 refresh token이 **Keychain**에 저장된다
  (서비스 `mosaic-google-ads`, 항목 `oauth-client-id` / `oauth-client-secret` / `refresh-token`).
- 화면과 로그에 토큰은 출력되지 않는다. 끝나면 다운로드한 `client_secret_….json`을 **삭제**한다.
- 7일 뒤 다시 연결할 때는 `--client-secrets` 없이 실행한다(클라이언트가 이미 Keychain에 있음).
- Keychain에서 직접 확인하거나 지우려면 "키체인 접근" 앱에서 `mosaic-google-ads`를 검색한다.

## 4. smoke test (읽기 2회, 쓰기 0회)

Explorer 승인과 3번 단계를 마친 뒤:

```bash
MOSAIC_ADS_CONNECTOR=live MOSAIC_GOOGLE_ADS_API_VERSION=v26 .venv/bin/python scripts/smoke_test_live.py --customer-id 123-456-7890
```

매니저를 거쳐 접근한다면 `--login-customer-id 111-222-3333`을 덧붙인다.

호출하는 것은 두 가지뿐이다.
1. `GET /v26/customers:listAccessibleCustomers`
2. `POST /v26/customers/{id}/googleAds:searchStream`, 질의는 `SELECT campaign.id FROM campaign`

출력은 접근 가능한 계정 수, **캠페인 ID 목록**, 호출한 경로와 상태 코드, `write calls: 0`, 그리고 `PASSED`다.
캠페인 이름이나 지표는 출력하지 않는다.

| 결과 | 의미 / 할 일 |
|---|---|
| `PASSED` | W1 통과 조건 충족. 이후 동기화(W2)를 실계정으로 돌리는 것은 별도 승인 단계 |
| `FAILED [ACCESS_LEVEL]` | 프로젝트가 아직 Test 접근 수준이다. 1-3의 Explorer 신청과 승인 상태를 확인한다 |
| `FAILED [AUTH_EXPIRED]` | refresh token이 만료됐거나(테스트 상태 7일) 철회됐다. 3번을 다시 실행한다 |
| `FAILED [SECRET_NOT_FOUND]` | 3번을 아직 안 했거나 Keychain 항목 이름이 다르다 |
| `FAILED [CONNECTOR_ERROR]` (403) | 그 Google 계정에 대상 Ads 계정 권한이 없거나, `--login-customer-id`가 필요하거나 틀렸다 |

## 5. 안전장치 요약

- **경로 허용 목록**: `listAccessibleCustomers`, `googleAds:search`, `googleAds:searchStream` 세 경로만 보낸다.
  `:mutate`나 다른 경로는 네트워크에 나가기 전에 `WriteDisabledError`로 막는다(테스트 `tests/test_live_connector.py`).
- **live 전송 기본값 꺼짐**: live 전송은 `MOSAIC_ADS_CONNECTOR=live`일 때만 만들어진다. 기본값은 `mock`이다.
- **AI 설명기**: live 데이터에는 가짜 모델을 쓰지 않는다(503). 실제 LLM은 키가 생기고 승인받기 전까지 연결하지 않는다.
- **실행 경로**: 광고를 바꾸는 실행 경로(`execution_requests`)는 계속 막혀 있다. 승인(W5)을 받아도 실행되지 않는다.
- **연결 해제**: https://myaccount.google.com/permissions 에서 앱 접근을 철회하고, Keychain 항목 3개를 삭제한다.
