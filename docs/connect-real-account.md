# Connect your Google Ads account (read-only)

> This guide is for the **account owner** to follow. Never paste secrets (client secret, tokens) into a chat, issue or document.
> The script stores secrets only in the macOS Keychain.
> Official docs checked on **2026-11-23** (the pages carry no dates). If a linked page has changed, follow the page.

## Reference setup

| Item | Value | Effect |
|---|---|---|
| Google Ads account | One ad account, **no MCC** | **Leave out** `login-customer-id` (do not pass `--login-customer-id` to the smoke test) |
| Google account passkey | An existing passkey (not newly created) | The up-to-7-day security delay on new passkeys **does not apply** |
| Auth method | Single-user OAuth (desktop app) | See "Auth methods compared" below |

## The 2026 access model in short

| What changed | Source |
|---|---|
| **Developer tokens were retired on 2026-09-09.** They are ignored in the header and will be rejected in later versions. The monitor does not send one by default; the setting is optional (`ADS_MONITOR_GOOGLE_ADS_DEVELOPER_TOKEN_REF`, left empty). | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| Access levels attach to the **Google Cloud project** that owns the OAuth client. **Test** cannot call production accounts. **Explorer** allows 2,880 ops a day on production accounts and is mostly approved automatically. **Basic** needs brand verification, and **Standard** is above that. **Explorer is enough for this MVP.** | [Access levels](https://developers.google.com/google-ads/api/docs/api-policy/access-levels) |
| Calling a production account from a Test-level project returns `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION` on v25 and later. The monitor shows this as `ACCESS_LEVEL`. | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| Known issue 1: projects on a **free trial or with suspended billing** can be refused Explorer or Basic. Known issue 2: some projects upgraded after 9/9 get `AUTHORIZATION_ERROR` on production calls. The fix is to **create a new project and apply for Explorer again**. | [Developer token](https://developers.google.com/google-ads/api/docs/api-policy/developer-token) |
| An MCC is not required. `login-customer-id` (10 digits, no dashes) is only needed when going through an MCC; leave it out for direct access. | [Make your first call](https://developers.google.com/google-ads/api/docs/get-started/make-first-call) |
| There is **only one** OAuth scope, `https://www.googleapis.com/auth/adwords`, and no read-only scope. | [Single-user auth](https://developers.google.com/google-ads/api/docs/oauth/single-user-authentication) |
| Getting a refresh token through user auth **requires a passkey sign-in** (not password only, TOTP or SMS). New passkeys have a security delay of up to 7 days. | [Security requirements](https://developers.google.com/google-ads/api/docs/oauth/security-requirements) |
| Desktop apps use loopback (127.0.0.1) plus PKCE. The copy-and-paste (OOB) flow is no longer supported. While the consent screen is in "Testing", **refresh tokens expire after 7 days**. | [Native apps](https://developers.google.com/identity/protocols/oauth2/native-app), [Token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) |
| The API version is **v26** (latest v26.2, 2026-11-11); v26.x sunsets in November 2027. | [Release notes](https://developers.google.com/google-ads/api/docs/release-notes), [Sunset dates](https://developers.google.com/google-ads/api/docs/sunset-dates) |

## Auth methods compared: service account vs single-user OAuth

Google recommends service accounts and suggests single-user auth only when a service account is not an option
([Single-user auth](https://developers.google.com/google-ads/api/docs/oauth/single-user-authentication),
[Service accounts](https://developers.google.com/google-ads/api/docs/oauth/service-accounts)).

| | Service account | Single-user OAuth (desktop app) |
|---|---|---|
| Granting access | Add the service account email as a user under Google Ads → Admin → Access and security, and choose its access level | The owner consents in a browser |
| Secrets to keep | **A long-lived JSON key file** (the only copy; stays valid if leaked) | Refresh token (Keychain) and the OAuth client |
| Passkey | Not needed | Needed |
| Token expiry | None while the key is valid | Reconnect every 7 days while the consent screen is in "Testing" |
| When the person changes | Keeps working | Tied to that person's account |
| Implemented here | Not yet (needs JWT signing) | **Implemented and tested** |

**Recommendation for this MVP (a local, single-user smoke test): single-user OAuth.**
- It is already built and tested, and works straight away with a passkey.
- No long-lived key file sits on disk. The refresh token lives only in the Keychain.
- Access follows the Ads permissions of the owner's own Google account.

**Limitation**: with the consent screen in "Testing" you must reconnect every 7 days, so it does not suit unattended scheduled syncs.
For staging or scheduled syncs (W6), **switch to a service account**: keep the key in the Keychain or a secret manager, and grant
the least Ads access needed.

## Steps (1–7)

### 1. Create a Cloud project
https://console.cloud.google.com → create a new project (for example `multi-account-ads-monitor`).

### 2. Attach an active billing account
Link billing under **Billing → Link a billing account**. A free-trial or suspended billing account can get Explorer refused (known issue).

### 3. Enable the Google Ads API
Under **APIs & Services → Library**, find "Google Ads API" and **enable** it. The access level at this point is Test.

### 4. Apply for Explorer access
Under **APIs & Services → Google Ads API → Overview**, **apply for Explorer access**. Most requests are approved automatically.
Project Owners, Editors, Quota Administrators and Service Usage Admins can apply. Check the approval status on the same page.

### 5. OAuth consent screen and a desktop client
1. **OAuth consent screen**: user type "External", publishing status "Testing", and **add your own Google account as a test user**.
2. **Credentials → Create OAuth client ID**, type **Desktop app**.
3. Click **Download JSON** to get `client_secret_<number>-<text>.apps.googleusercontent.com.json`.
   **Keep it outside the repository** (default `~/Downloads/`). Do not move it into the repo.
   If it does end up there, `.gitignore` blocks `client_secret*.json`, `*credentials*.json`, `*service-account*.json` and `secrets/`.

### 6. Run the auth script (in your own terminal)

```bash
cd multi-account-ads-monitor
```

```bash
.venv/bin/python scripts/connect_google_ads.py --client-secrets ~/Downloads/client_secret_*.json
```

- There must be **only one** `client_secret_*.json` in the downloads folder. If there are several, pass the exact file name.
- When the browser opens, **sign in with your passkey** and consent. If an "unverified app" warning appears, continue: it is your own project.
- Secrets are stored under the Keychain service `ads-monitor-google-ads`, items `oauth-client-id` / `oauth-client-secret` / `refresh-token`.
  Tokens are never printed to the screen or the logs.
- When it finishes, **delete** `~/Downloads/client_secret_….json`. The client is already in the Keychain.
- When the token expires after 7 days, run it again without `--client-secrets`:

```bash
.venv/bin/python scripts/connect_google_ads.py
```

### 7. Smoke test (2 reads, 0 writes, no MCC)

```bash
ADS_MONITOR_ADS_CONNECTOR=live ADS_MONITOR_GOOGLE_ADS_API_VERSION=v26 .venv/bin/python scripts/smoke_test_live.py --customer-id 123-456-7890
```

Replace `123-456-7890` with the customer ID shown at the top right of Google Ads. With no MCC, leave out `--login-customer-id`.
It makes only two calls: `GET /v26/customers:listAccessibleCustomers` and `POST /v26/customers/{id}/googleAds:searchStream` (`SELECT campaign.id FROM campaign`).
The output shows the **campaign IDs**, the call paths and statuses, `write calls: 0` and `PASSED`.

| Result | Meaning / what to do |
|---|---|
| `PASSED` | W1 passed. Syncing a real account is a separate approval step |
| `FAILED [ACCESS_LEVEL]` | The project is still at Test level. Check the Explorer approval in step 4 |
| `FAILED [AUTHORIZATION]` | That Google account has no access to the Ads account, or it is the known issue with projects upgraded after 9/9. If access is right, **repeat steps 1–6 with a new project** |
| `FAILED [AUTH_EXPIRED]` | The refresh token expired (7 days in Testing) or was revoked. Run step 6 again |
| `FAILED [SECRET_NOT_FOUND]` | Step 6 has not been run yet |

## Safeguards in short
- **Allowed paths**: only `listAccessibleCustomers`, `googleAds:search` and `googleAds:searchStream`. `:mutate` and any other path are blocked before reaching the network.
- **Live connection**: a real HTTP transport is created only when `ADS_MONITOR_ADS_CONNECTOR=live`. The default is the mock.
- **AI explainer**: the fake model is never used on live data. The execution path (`execution_requests`) stays blocked even after approval.
- **Disconnecting**: revoke the app at https://myaccount.google.com/permissions and delete the three Keychain items.
