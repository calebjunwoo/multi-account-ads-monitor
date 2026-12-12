# Multi-Account Ads Monitor — Architecture (W1–W3)

> Status as of 2026-11-21. Not connected to a real Google Ads account (mock only).

## 0. Starting point

| Item | Detail |
|---|---|
| Codebase | Built from scratch, backend first. No code or database is shared with other projects |
| Runtime | Developed on Python 3.15 with FastAPI 0.165, SQLAlchemy 2.1, Alembic 1.20, psycopg 3.3 and pydantic 2.14. `pyproject.toml` allows `>=3.12`; CI runs 3.13 |
| Database | PostgreSQL (18 locally, 17 in CI), database `ads_monitor` |
| UI | None yet. This stage is the backend and API |

## 1. Overview (built parts in bold)

```text
Google Ads (MCC / client)                  ← no real connection (a separate step after approval)
      │ OAuth / developer-token / login-customer-id
      ▼
**ReadOnlyAdsConnector (protocol)**
   ├─ **MockGoogleAdsConnector**   (tests and local demo, fault injection and restatements)
   └─ **GoogleAdsReadOnlyConnector** (request building and response parsing; live transport optional)
      │
      ▼
**sync.run_sync**  ── idempotency_key / retries / validation / atomic upsert
      │
      ▼
**PostgreSQL (RLS + composite FKs)**  ── campaign_daily_metrics, sync_runs, audit_events …
      │
      ▼
**FastAPI /api/v1** (accounts, metrics, sync-runs, audit-events, execution-requests = 403)
      │
      ▼
(W3+) rules → anomalies → AI explainer → proposals → human approval → (P1) execution gate
```

## 2. Code layout

| Path | Role |
|---|---|
| `src/ads_monitor/config.py` | Settings. **Refuses to start** if `ADS_MONITOR_WRITE_ENABLED=true` |
| `src/ads_monitor/db.py` | `tenant_tx()`: every transaction runs `SET LOCAL ROLE ads_monitor_app` and sets `app.tenant_id` |
| `src/ads_monitor/connectors/base.py` | Read-only protocol (no write methods), `refuse_write()` |
| `src/ads_monitor/connectors/mock_google_ads.py` | Mock adapter |
| `src/ads_monitor/connectors/google_ads.py` | Real connector: GAQL, headers, path allowlist |
| `src/ads_monitor/sync.py` | Idempotent sync |
| `src/ads_monitor/audit.py` | Append-only log with a per-tenant hash chain |
| `src/ads_monitor/money.py`, `timeutil.py` | Micros, CPA and display currency; account local dates |
| `src/ads_monitor/api/main.py` | FastAPI app |
| `migrations/versions/0001_initial_schema.py` | Full schema (SQL first) |

## 3. Database design

### 3.1 Tenant isolation in three layers
1. **RLS (enforced by the database)**: all 12 tenant-owned tables have `ENABLE` and `FORCE ROW LEVEL SECURITY`.
   Policy: `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`.
   With no setting the value is NULL, so **zero rows** come back. The app queries through `SET LOCAL ROLE` as
   `ads_monitor_app` (NOLOGIN, NOSUPERUSER, NOBYPASSRLS), which is not the table owner. (Table owners and superusers
   bypass RLS, so this switch is the key.)
2. **Composite foreign keys**: child tables reference parents by `(tenant_id, account_id[, campaign_id])`. Even an owner
   who bypasses RLS cannot attach tenant A's metrics to tenant B's campaign.
3. **App-level filters**: every repository query also states `WHERE tenant_id = :t` (defence in depth).

`users` holds global identities with no tenant_id; tenant access only opens through `memberships(tenant_id, user_id, role)`.
`ads_monitor_app` has **no privileges on `users`** (it cannot read emails) and only SELECT on `tenants` (provisioning runs in owner transactions only).

### 3.2 Core tables
| Table | Key constraints |
|---|---|
| `ad_accounts` | `provider_customer_id` is 10 digits (dashes removed before storing); `manager_customer_id` (the login-customer-id candidate) is a separate column and must differ; `currency_code` is a 3-letter uppercase ISO code; `timezone` is IANA. `UNIQUE(tenant_id, provider, provider_customer_id)`: different tenants can each register the same Google account without mixing |
| `connections` | No token bodies: a CHECK only allows `secret_ref` references such as `env:// keychain:// gcp-sm:// aws-sm:// vault://` |
| `sync_runs` | `UNIQUE(tenant_id, account_id, idempotency_key)`, `attempt`, `error_code`/`retryable`, `status='failed' ⇔ error_code NOT NULL` |
| `campaigns` | The external `provider_campaign_id` is kept apart from the internal UUID. `name` is **untrusted text** (a prompt-injection surface) |
| `campaign_daily_metrics` | `UNIQUE(tenant_id, account_id, campaign_id, date_local)`, `cost_micros BIGINT ≥ 0`, `conversions NUMERIC(20,6)`, a `currency_code` snapshot, `source`/`source_version`/`payload_hash`/`revision`, `first/last_sync_run_id`, `fetched_at` (UTC) |
| `campaign_daily_kpis` (view) | `security_invoker=true` (RLS applies). `cpa_micros = CASE WHEN conversions > 0 … END`, so **zero conversions give NULL**. Ratios stay NUMERIC (fractional conversions cannot overflow bigint) and the API converts to integers |
| `first/last_sync_run_id` | Composite FK `(tenant_id, account_id, run_id)`: cannot point at a run from another account or tenant |
| `anomalies`, `proposals`, `approvals` | Groundwork for W3–W5. Proposal states `draft/pending_review/needs_review/approved/rejected/expired`; approvers must have a membership in the same tenant (composite FK) |
| `execution_requests` | **INSERT/UPDATE triggers always raise**, so even the owner cannot write before P1 is approved |
| `audit_events` | UPDATE/DELETE blocked by triggers, no UPDATE/DELETE grant for `ads_monitor_app`, and a `prev_hash → event_hash` chain (`verify_chain`) |

### 3.3 Consistency rules
- Cost is stored and computed only as integer `cost_micros`. Currency conversion and decimals happen only at display (`format_money`). Floats are rejected (`TypeError` / validation failure).
- `date_local` is the **date in the account time zone** (the same basis as Google Ads `segments.date`). Load times `fetched_at` and `updated_at` are UTC `timestamptz`.
- Default sync window: `[today − 14 days, yesterday]` in account local time (`ADS_MONITOR_CONVERSION_LOOKBACK_DAYS`), so conversion restatements get overwritten.
- CPA: the app (`money.cpa_micros`) and the SQL view follow the same rule (zero or NULL conversions → NULL, half-up rounding).

## 4. Sync and idempotency

1. A run is claimed with `INSERT … ON CONFLICT DO NOTHING RETURNING`, so concurrent first calls with the same key are safe.
   If the run already `succeeded`, or is `running` within its 30-minute lease, the existing result is returned **without calling the API again**. Reusing a key for a different date window returns 422.
2. If the previous attempt `failed`, or a `running` lease has expired (a dead job), the same row is taken over as `attempt + 1`.
   A failure is only recorded if that attempt still owns the run.
3. No database transaction stays open during network I/O.
4. Batch validation: matching customer_id, matching currency, dates inside the window, non-negative integers, and no **duplicate keys within the batch**. If any check fails, nothing is written.
5. The observation time `fetched_at` is taken **just before the request**. In one transaction: upsert campaigns, lock the existing metric rows in the window with `FOR UPDATE`, then decide per row:
   missing → insert / stored observation is newer → **stale (skip)** / same hash → refresh `fetched_at` only / different hash → update values and `revision + 1`.
   Inserted/updated/unchanged/stale counts are written to `sync_runs`. Hashing and DB binding both use the same half-up rounding as `numeric(20,6)`.
6. Connector errors are recorded as `RATE_LIMITED` (retryable), `AUTH_EXPIRED` (not retryable), `UPSTREAM_UNAVAILABLE`, `CONNECTOR_UNEXPECTED` (parse errors and similar), `DATA_VALIDATION` or `DB_WRITE_FAILED`, with an audit event. No exception leaves a run in `running`.

## 5. API (current)

| Method | Path | Notes |
|---|---|---|
| GET | `/healthz` | Exposes `write_enabled:false` |
| GET | `/api/v1/accounts` | Tenant-scoped |
| GET | `/api/v1/accounts/{id}/metrics?from&to` | `currency_code`, `timezone`, `cost_unit:"micros"`, `date_basis:"account_local_date"`, `cpa_micros` (nullable), `row_id` (for evidence links) |
| POST | `/api/v1/sync-runs` | owner/operator only, `idempotency_key` required |
| GET | `/api/v1/audit-events` | Tenant-scoped |
| POST | `/api/v1/execution-requests` | **Always 403** (an explicit marker that the write path is off) |

Authentication is a **development placeholder**: `X-Tenant-Id` and `X-User-Id` headers checked against `memberships`. It is off by default (`ADS_MONITOR_DEV_HEADER_AUTH=false` → 401).
Anyone who knows an ID pair could impersonate, so it is for localhost only. Real authentication (OIDC/sessions) comes in W5.
At startup the app refuses to run if the effective DB role is a superuser or has `BYPASSRLS` (`assert_rls_effective`).
Claiming a tenant you do not belong to returns 403; asking for another tenant's account_id under your own tenant returns 404 (existence is not revealed).

## 6. Write path disabled (five layers)
1. Settings: `ADS_MONITOR_WRITE_ENABLED=true` fails settings validation.
2. Protocol: `ReadOnlyAdsConnector` has only four read methods (locked in by tests).
3. Connector: `mutate()` raises `WriteDisabledError`. The real connector checks request paths against an allowlist (`listAccessibleCustomers`, `googleAds:search`, `googleAds:searchStream`) **twice, when building and just before sending**; any path containing `:mutate` is always refused.
4. Database: the `execution_requests` trigger.
5. API: `/execution-requests` returns 403.

## 7. Next steps
- W1: a read-only smoke test against one real account (needs the owner's approval and console checks); see `docs/google-ads-readonly-connection.md`.
- W2: a reconciliation report on 30 sampled metrics against real data, stale-run handling and the scheduler (done in section 9 below, except real data).

## 8. Code review record
- On 2026-11-21 a read-only code review found 10 issues. Each was confirmed as real and fixed:
  header spoofing (now off by default), RLS bypass with an empty app role (startup refused), reading all of `users`, a race between concurrent first calls with the same key, runs stuck in `running` (leases and catch-all handling),
  late, older batches overwriting newer data (ordering by observation time), the sync_run FK boundary, hash vs numeric rounding mismatch, CPA bigint overflow, and chain verification in the wrong context.
  Regression tests: `tests/test_security_regressions.py`.

## 9. Finishing W2, and W3 (2026-11-21, migration 0002)

### Scheduler (`scheduler.py`, `sync_jobs`)
- Each account has local-time slots (`ad_accounts.sync_hours_local`, default 06:00 and 18:00). Only the most recent due slot
  is created in `sync_jobs` (`ON CONFLICT DO NOTHING`). The window is `[local today − 14 days, yesterday]`.
- Jobs are claimed with `FOR UPDATE SKIP LOCKED`, so several workers can run at once. Jobs `running` for over an hour are reclaimed.
- The sync key is `sched:<slot>`. A failure retries the same sync_run as `attempt + 1`.
- Retries: exponential backoff from 15 minutes for 429 and from 5 minutes for other transient errors (up to 6 hours); after `max_attempts` the job is `dead`.
  `AUTH_EXPIRED` and validation failures are not retried automatically, and `AUTH_EXPIRED` stops new jobs for that account.
- `ad_accounts.sync_health / last_success_at / last_error_code / last_error_at` record every sync outcome.
- Tenant iteration: the SECURITY DEFINER function `adsmon_due_tenants()` returns **tenant ids only**. PUBLIC cannot execute it;
  only `ads_monitor_app` can. Data access still happens in per-tenant RLS transactions.
  In production the function owner (the migration role) must have BYPASSRLS; otherwise it returns an empty list (fails safe).

### Stale-data flags (`freshness.py`)
`NEVER_SYNCED`, `SYNC_TOO_OLD` (`stale_after_hours`, default 36), `DATA_BEHIND` (no data up to local yesterday),
`AUTH_EXPIRED`/`FAILING`. They are attached as a `freshness` block to the account list and metrics API responses, and detection holds every rule when data is stale.

### Reconciliation report (`reconcile.py`)
Draws 30 stored values with a fixed seed, compares them with a reference (in practice a Google Ads UI or report export) and classifies the differences.
**For now the reference is the mock only, so every report is marked "not yet reconciled against real data".**

### Anomaly detection (`detection/`)
Rules, hold conditions and the evidence format are in [detection-rules.md](detection-rules.md). API:
`POST /api/v1/accounts/{id}/detect` (owner/operator), `GET /api/v1/anomalies?status=&account_id=`, `GET /api/v1/anomalies/{id}`.

### CI
`.github/workflows/ci.yml`: ruff, mypy, a migration round trip and pytest (PostgreSQL 17 service, Python 3.13).

### Code review (W2/W3, 2026-11-21)
A code review of the W2/W3 changes found 8 issues. All were confirmed and fixed (`tests/test_worker_sync_regressions.py`):
1. A previous worker or attempt could overwrite a reclaimed job or retried sync_run → `locked_by + attempts`, ownership checks on `sync_runs.attempt`, and displaced attempts marked `superseded`.
2. `data_through` used the last row's date, so zero-activity days looked like missing data → decided by the **covered ranges** of successful sync_runs (`covered_ranges`); anything outside is `MISSING_DATA`.
3. Zero baseline cost caused division by zero → held as `INSUFFICIENT_SAMPLE`.
4. Migration 0002 failed if account-level duplicate anomalies existed from 0001 → the migration cleans duplicates (and fails instead if a proposal references them).
5. Pending jobs ran for paused or disconnected accounts → the account state is checked when a job is claimed.
6. The conversion-lag check only looked at the current window → it now checks the baseline window too.
7. Backoff and lock times used the loop's start time → the clock at claim or failure time is used.
8. Budget utilization was compared after rounding → compared on exact values and rounded only for display.
