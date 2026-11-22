# 내 Google Ads 계정 연결하기 (읽기 전용, MCP-002)

> 이 문서는 **사용자가 직접** 따라 하는 안내서다. 비밀값(클라이언트 시크릿, 토큰)은 채팅에 붙여 넣지 않는다.
> 비밀값은 스크립트가 macOS Keychain에만 저장한다.
> 공식 문서 확인일: **2026-11-23**(페이지에 날짜 표기 없음). 링크의 내용이 바뀌었으면 링크 쪽을 따른다.

## 이 사용자의 조건 (2026-11-23 확정)

| 항목 | 값 | 결과 |
|---|---|---|
| Google Ads 계정 | 광고 계정 1개, **MCC 없음** | `login-customer-id`를 **생략**한다(smoke test에 `--login-customer-id`를 붙이지 않음) |
| Google 계정 패스키 | 2024년에 만든 패스키 있음 | 새 패스키에 붙는 최대 7일 보안 지연이 **해당되지 않는다** |
| 인증 방식 | 단일 사용자 OAuth(Desktop 앱) | 아래 "인증 방식 비교" 참고 |

## 바뀐 접근 체계 요약 (2026)

| 내용 | 출처 |
|---|---|
| **Developer token은 2026-09-09에 종료**됐다. 헤더에 보내도 무시되고, 향후 버전에서는 거부될 예정이다. Mosaic은 기본적으로 보내지 않는다. 설정은 선택 항목(`MOSAIC_GOOGLE_ADS_DEVELOPER_TOKEN_REF`, 비워 둠)이다. | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| 접근 수준은 OAuth 클라이언트를 만든 **Google Cloud 프로젝트**에 붙는다. **Test**는 운영 계정에 쓸 수 없다. **Explorer**는 운영 계정 기준 하루 2,880 ops이고, 대부분 자동 승인된다. **Basic**은 브랜드 인증이 필요하고, **Standard**가 그 위다. **이 MVP는 Explorer면 충분하다.** | [Access levels](https://developers.google.com/google-ads/api/docs/api-policy/access-levels) |
| Test 수준 프로젝트로 운영 계정을 부르면 v25 이상에서 `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION`이 나온다. Mosaic은 이를 `ACCESS_LEVEL`로 보여 준다. | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| 알려진 문제 ①: **무료 체험 중이거나 결제가 정지된** 프로젝트는 Explorer/Basic 승인이 거부될 수 있다. 알려진 문제 ②: 9/9 이후 승급된 일부 프로젝트는 운영 계정 호출에서 `AUTHORIZATION_ERROR`가 난다. 해결책은 **새 프로젝트를 만들어 Explorer를 다시 신청**하는 것이다. | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| MCC는 필수가 아니다. MCC를 거칠 때만 `login-customer-id`(10자리, 하이픈 없음)가 필요하고, 직접 접근하면 생략한다. | [Make your first call](https://developers.google.com/google-ads/api/docs/get-started/make-first-call) |
| OAuth 스코프는 `https://www.googleapis.com/auth/adwords` **하나**뿐이고, 읽기 전용 스코프는 없다. | [Single-user auth](https://developers.google.com/google-ads/api/docs/oauth/single-user-authentication) |
| 사용자 인증으로 refresh token을 받으려면 **패스키 로그인이 필수**다(비밀번호만, TOTP, SMS 불가). 새 패스키는 최대 7일 보안 지연이 있다. | [Security requirements](https://developers.google.com/google-ads/api/docs/oauth/security-requirements) |
| 데스크톱 앱은 루프백(127.0.0.1) + PKCE를 쓴다. 복사·붙여넣기 방식(OOB)은 지원이 끝났다. 동의 화면이 "테스트" 상태이면 **refresh token은 7일 뒤 만료**된다. | [Native apps](https://developers.google.com/identity/protocols/oauth2/native-app), [Token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) |
| API 버전은 **v26**(최신 v26.2, 2026-11-11)이고 v26.x는 2027년 11월에 종료된다. | [Release notes](https://developers.google.com/google-ads/api/docs/release-notes), [Sunset dates](https://developers.google.com/google-ads/api/docs/sunset-dates) |

## 인증 방식 비교: 서비스 계정 vs 단일 사용자 OAuth

Google은 서비스 계정을 권장하고, 서비스 계정을 쓸 수 없을 때만 단일 사용자 방식을 쓰라고 한다
([Single-user auth](https://developers.google.com/google-ads/api/docs/oauth/single-user-authentication),
[Service accounts](https://developers.google.com/google-ads/api/docs/oauth/service-accounts)).

| | 서비스 계정 | 단일 사용자 OAuth (Desktop 앱) |
|---|---|---|
| 권한 부여 | Google Ads → 관리자 → 액세스 및 보안에서 서비스 계정 이메일을 사용자로 추가하고 접근 수준을 고름 | 브라우저에서 본인이 동의 |
| 보관해야 할 비밀 | **장기 JSON 키 파일**(유일한 사본, 유출 시 계속 유효) | refresh token(Keychain), OAuth 클라이언트 |
| 패스키 | 필요 없음 | 필요(이 사용자는 이미 있음) |
| 토큰 만료 | 없음(키가 유효한 동안) | 동의 화면이 "테스트" 상태이면 7일마다 재연결 |
| 담당자가 바뀔 때 | 계속 동작 | 그 사람 계정에 묶임 |
| Mosaic 구현 상태 | 아직 없음(JWT 서명 필요) | **구현·테스트 완료** |

**추천: 이번 MVP(로컬 단일 사용자 smoke test)는 단일 사용자 OAuth.**
- 이미 구현과 테스트가 끝났고, 사용자에게 패스키가 있어 바로 진행할 수 있다.
- 디스크에 남는 장기 키 파일이 없다. refresh token은 Keychain에만 있다.
- 접근 범위는 본인 Google 계정의 Ads 권한을 따른다.

**한계**: 동의 화면이 테스트 상태이면 7일마다 다시 연결해야 하므로 무인 예약 동기화에는 맞지 않는다.
스테이징이나 예약 동기화(W6)로 갈 때는 **서비스 계정으로 바꾸는 것을 권장**한다. 그때는 키를 Keychain이나 secret manager에 두고,
Ads 접근 수준은 최소 권한으로 준다.

## 진행 순서 (1~7)

### 1. Cloud 프로젝트 만들기
https://console.cloud.google.com → 새 프로젝트를 만든다(예: `mosaic-control-plane`).

### 2. 정상 결제 계정 연결
**결제 → 결제 계정 연결**에서 결제를 연결한다. 무료 체험 상태나 정지된 결제 계정이면 Explorer 승인이 거부될 수 있다(알려진 문제).

### 3. Google Ads API 사용 설정
**API 및 서비스 → 라이브러리**에서 "Google Ads API"를 찾아 **사용 설정**한다. 이 시점의 접근 수준은 Test다.

### 4. Explorer 접근 신청
**API 및 서비스 → Google Ads API → 개요**(Overview)에서 **Explorer access를 신청**한다. 대부분 자동으로 승인된다.
신청 권한은 프로젝트 Owner/Editor/Quota Administrator/Service Usage Admin에게 있다. 승인 상태는 같은 페이지에서 확인한다.

### 5. OAuth 동의 화면 + Desktop 클라이언트
1. **OAuth 동의 화면**: 사용자 유형은 "외부", 게시 상태는 "테스트"로 하고, **테스트 사용자에 본인 Google 계정을 추가**한다.
2. **사용자 인증 정보 → OAuth 클라이언트 ID 만들기**에서 유형을 **데스크톱 앱**으로 고른다.
3. **JSON 다운로드**를 누르면 `client_secret_<숫자>-<문자>.apps.googleusercontent.com.json`이 생긴다.
   **저장소 밖에 그대로 둔다**(기본 위치 `~/Downloads/`). 저장소 안으로 옮기지 않는다.
   혹시 옮기더라도 `.gitignore`가 `client_secret*.json`, `*credentials*.json`, `*service-account*.json`, `secrets/`를 막는다.

### 6. 인증 스크립트 실행 (본인 터미널에서)

```bash
cd ~/AI.cowork/mosaic-control-plane
```

```bash
.venv/bin/python scripts/connect_google_ads.py --client-secrets ~/Downloads/client_secret_*.json
```

- 다운로드 폴더에 `client_secret_*.json`이 **하나만** 있어야 한다. 여러 개면 정확한 파일 이름을 넣는다.
- 브라우저가 열리면 **패스키로 로그인**하고 동의한다. "확인되지 않은 앱" 경고가 나오면 본인 프로젝트이므로 계속 진행한다.
- 저장 위치는 Keychain 서비스 `mosaic-google-ads`, 항목 `oauth-client-id` / `oauth-client-secret` / `refresh-token`이다.
  토큰은 화면에도 로그에도 출력되지 않는다.
- 끝나면 `~/Downloads/client_secret_….json`을 **삭제**한다. 클라이언트는 이미 Keychain에 들어 있다.
- 7일 뒤 토큰이 만료되면 `--client-secrets` 없이 다시 실행한다:

```bash
.venv/bin/python scripts/connect_google_ads.py
```

### 7. smoke test (읽기 2회, 쓰기 0회, MCC 없음)

```bash
MOSAIC_ADS_CONNECTOR=live MOSAIC_GOOGLE_ADS_API_VERSION=v26 .venv/bin/python scripts/smoke_test_live.py --customer-id 123-456-7890
```

`123-456-7890` 자리에 Google Ads 화면 오른쪽 위에 보이는 고객 ID를 넣는다. MCC가 없으므로 `--login-customer-id`는 붙이지 않는다.
호출은 `GET /v26/customers:listAccessibleCustomers`와 `POST /v26/customers/{id}/googleAds:searchStream`(`SELECT campaign.id FROM campaign`) 두 번뿐이다.
출력은 **캠페인 ID**, 호출 경로·상태, `write calls: 0`, `PASSED`다.

| 결과 | 의미 / 할 일 |
|---|---|
| `PASSED` | W1 통과. 실계정 동기화는 별도 승인 단계 |
| `FAILED [ACCESS_LEVEL]` | 프로젝트가 아직 Test 수준이다. 4단계 Explorer 승인 상태를 확인한다 |
| `FAILED [AUTHORIZATION]` | 그 Google 계정에 Ads 계정 권한이 없거나, 9/9 이후 승급 프로젝트의 알려진 문제다. 권한이 맞다면 **새 프로젝트로 1~6단계를 다시** 한다 |
| `FAILED [AUTH_EXPIRED]` | refresh token이 만료(테스트 상태 7일)됐거나 철회됐다. 6단계를 다시 실행한다 |
| `FAILED [SECRET_NOT_FOUND]` | 6단계를 아직 안 했다 |

## 안전장치 요약
- **보내는 경로**: `listAccessibleCustomers`, `googleAds:search`, `googleAds:searchStream` 세 가지만 보낸다. `:mutate`나 다른 경로는 네트워크에 나가기 전에 차단된다.
- **live 연결**: `MOSAIC_ADS_CONNECTOR=live`일 때만 실제 HTTP 전송이 만들어진다. 기본값은 mock이다.
- **AI 설명기**: live 데이터에는 가짜 모델을 쓰지 않는다. 실행 경로(`execution_requests`)는 승인 후에도 막혀 있다.
- **연결 해제**: https://myaccount.google.com/permissions 에서 앱 접근을 철회하고, Keychain 항목 3개를 지운다.
