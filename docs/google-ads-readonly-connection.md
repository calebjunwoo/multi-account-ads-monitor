# Google Ads read-only connection design

> **Updated 2026-11-23:** follow [connect-real-account.md](connect-real-account.md) for the actual connection steps.
> The official docs show that **developer tokens were retired on 2026-09-09** and access levels now attach to the Google Cloud project.
> The developer token rows in the table below are no longer needed. The code does not send a developer token.

> Status: **design only**. No real OAuth consent, token issuance or API call was made here.
> The "to confirm" items below must be checked by the account owner in Google's official docs and console (as of 2026-11).
> The API version is not hard-coded: pick it from the official release notes and pin it in `GOOGLE_ADS_API_VERSION`.

## 1. Credentials and where they live

| Item | What it is | Stored in | What the code and DB keep |
|---|---|---|---|
| Developer token | Approval token for using the Google Ads API (per manager account) | Secret manager (locally macOS Keychain or `.env`, excluded from git) | A **reference string** only, such as `connections.secret_ref` |
| OAuth client (id/secret) | The OAuth client of the Google Cloud project | Secret manager | Reference only |
| Refresh token | Long-lived token received after the user consents | Secret manager | Reference only (a DB CHECK blocks storing the raw value) |
| Access token | Short-lived token fetched with the refresh token before each request | Memory, per request | Nothing. `access_token_provider()` is called every time |
| login-customer-id | **Who we access as**: the manager (MCC) account ID | `ad_accounts.manager_customer_id`, `connections.login_customer_id` | Plain text is fine (not secret) |
| customer_id | **Whose data we read**: the target client account ID | `ad_accounts.provider_customer_id` | Plain text is fine |

Logging: only `HttpRequest.redacted_headers()` may be logged (`Authorization` and `developer-token` become `***`). Locked in by tests.

## 2. `login-customer-id` vs `customer_id`

```text
            User (the Google account that gave OAuth consent)
                     │ access
                     ▼
    Manager account MCC 111-222-3333   ← login-customer-id header (no dashes: 1112223333)
                     │ manages
                     ▼
    Client account 123-456-7890        ← URL path /customers/1234567890/...
```

- **Access through a manager**: `customers/{customer_id}` in the URL is the target client; the `login-customer-id` header is the manager.
- **The user has direct access to the client account**: do not send the `login-customer-id` header (`manager_customer_id = NULL`).
- Both are normalized to 10 digits before storing and sending (`normalize_customer_id`). A DB CHECK rejects them being equal.
- `customers:listAccessibleCustomers` only returns accounts the OAuth user can access **directly**, not everything under a manager.
  The hierarchy under a manager is checked by querying the `customer_client` resource on the manager account (W1 smoke test step 2).
- A wrong manager pairing is reproduced as an error even in the mock (`test_wrong_manager_context_fails_cleanly`) and recorded in `sync_runs.error_code`.

## 3. How "read-only" is guaranteed

Google Ads effectively has one OAuth scope (`https://www.googleapis.com/auth/adwords`) and **no separate read-only scope** (to confirm).
So we assume the token itself can write, and block writes from the outside:

1. **Google side**: give the connecting Google user only **Read only** access to the target account (Google Ads UI, "Access and security"). The strongest defence; set by the account owner.
2. **Connector**: a path allowlist (`listAccessibleCustomers`, `googleAds:search`, `googleAds:searchStream` only). `:mutate` and similar raise `WriteDisabledError` before a request object is built.
3. **App settings**: startup fails if `ADS_MONITOR_WRITE_ENABLED=true`.
4. **Database**: a trigger on `execution_requests` stops execution requests from being created at all.
5. **Tests**: `tests/test_write_disabled.py` (a release-blocking test).

## 4. Read-only path for one account (W1 smoke test design)

Runs only after the owner approves. Every step is a read call, and results stay local.

| Step | Call | Pass condition |
|---|---|---|
| 0 | (Human) check the Google Cloud project, OAuth client, developer token status and read-only user access | Checklist done |
| 1 | `GET /{ver}/customers:listAccessibleCustomers` (no login-customer-id) | The target account or its manager is listed |
| 2 | (Through a manager) on the manager: `SELECT customer_client.id, customer_client.level, customer_client.manager FROM customer_client` | The target account is underneath |
| 3 | `ACCOUNT_GAQL` on the target (customer.currency_code, time_zone) | Currency and time zone recorded in `ad_accounts` |
| 4 | `CAMPAIGNS_GAQL` | **Campaign IDs returned = W1 pass condition** |
| 5 | `campaign_daily_gaql(yesterday-6, yesterday)` → `run_sync` | Zero duplicates, `sync_runs.succeeded` |
| 6 | Check the audit log and Google Ads change history for changes made by us | Zero writes |

Implementation: inject one httpx-based transport into `GoogleAdsReadOnlyConnector(transport=...)`.
The transport re-checks `assert_read_only_path` and maps 429/5xx/401 to `RateLimitedError`/`TransientUpstreamError`/`AuthExpiredError`.
REST returns int64 values as strings, so the parser converts them with `int()` (tested).

## 5. To confirm (owner / console)

- [ ] The developer token's current access level and the 2026 API access policy change (access tied to the Cloud project): https://developers.google.com/google-ads/api/docs/api-policy/developer-token
- [ ] OAuth user flow or service account, and the consent screen publishing status (testing or production)
- [ ] The API version to use (including its sunset date), pinned from the official release notes
- [ ] One target account and, if needed, the manager account ID, and whether that Google user's access is **Read only**
- [ ] The target account's currency and time zone (to compare with the API values later)
- [ ] Where secrets are stored (local Keychain or a cloud secret manager)

## 6. Notes on date, currency and conversion differences
- `segments.date` is a date in the account time zone and is stored as `date_local`. It can be a day off from a UTC report.
- `metrics.cost_micros` is in the account currency. We assume the account currency never changes after creation; if it does, validation fails and syncing stops.
- `metrics.conversions` can be fractional (data-driven attribution). Attribution and conversion lag change past dates, so we re-sync a lookback window and keep a `revision`.
- CPA with zero conversions is `null`. The UI and AI explanations must never show it as zero.
