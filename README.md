# Multi-account ads monitor

[![CI](https://github.com/calebjunwoo/multi-account-ads-monitor/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/calebjunwoo/multi-account-ads-monitor/actions/workflows/ci.yml)

A Python backend for agencies that look after many Google Ads accounts at once. It syncs account data read-only, flags unusual changes with the evidence behind them, has an LLM explain each flag, and puts any suggested change through a human approval step. The MVP has no code path that writes to an ad account.

## Problem

An agency analyst with 30 to 50 client accounts can't open each one every morning. The Google Ads manager (MCC) view shows totals but not which account moved, why, or whether the data is even fresh. Letting an AI agent edit accounts directly is not something clients sign off on.

## Solution

The design follows one rule: read first, then suggest, simulate and approve. Execution would need a separate permission that this version doesn't have.

- Sync: A connector pulls daily metrics per account. Syncs are idempotent: re-running with the same key makes no API calls, overlapping ranges create no duplicate rows, and restated conversions are stored as revisions.
- Scheduler: Jobs run at 06:00 and 18:00 in each account's own time zone, back off on HTTP 429, stop on expired tokens, and recover jobs from crashed workers. Stale data is marked as stale.
- Detection uses four rules: CPA increase, spend spike, conversion drop and budget exhaustion risk. Each anomaly stores evidence as row IDs, and the rules hold back when data is stale, missing, too small or still inside the conversion lag window.
- Explainer: An LLM writes a short explanation from the evidence only. A validator rejects any number, date or row ID that isn't in the evidence, rejects causal claims, and sets the confidence score itself. Campaign names are treated as untrusted text and never passed to the model.
- Review: Proposals move through draft, submitted, approved, rejected and expired. Self-approval and cross-tenant actions are blocked by a database trigger as well as the API, and `/execution-requests` always returns 403.
- Isolation: Every tenant table uses Postgres row-level security under a non-login app role that cannot bypass it.

## Results

- 288 tests pass, with `ruff` and `mypy` clean on 36 source files (checked 2026-12-05, Python 3.13, PostgreSQL 16). The tests run against a real Postgres schema as the restricted app role, so RLS is exercised, not mocked.
- The explainer evaluation set has 42 cases: 10 real anomalies, 10 normal periods, 10 missing or late data cases and 12 deliberately malicious model outputs. All pass. These runs use a fake model; the same harness is meant for a real one.
- CI runs ruff, mypy, a migration upgrade-downgrade-upgrade cycle and pytest on every push.

Current status: the Google Ads connector runs against a mock API. A live read-only connection (OAuth with PKCE, tokens in the OS keychain, a smoke test that makes zero writes) is built and tested without network access, and a real-account check is the next step. The reconciliation report in `docs/reports` is marked as mock data. The documents under `docs/` are written in Korean.

## Architecture

```mermaid
flowchart LR
  S[Scheduler<br/>06:00 / 18:00 account time] --> SY[Idempotent sync]
  C[Google Ads connector<br/>mock or live read-only] --> SY
  SY --> DB[(Postgres + RLS)]
  DB --> D[Rule-based detection]
  D -->|evidence row IDs| E[LLM explainer]
  E --> V[Validator]
  V --> P[Proposal]
  P --> R{Human review}
  R -->|approved| A[Audit log]
  R -->|rejected or expired| A
  X[Execution request] -.->|always 403| R
```

| Path | What it does |
|---|---|
| `src/mosaic_cp/connectors/` | Connector interface, mock API, live read-only transport, OAuth |
| `src/mosaic_cp/sync.py`, `scheduler.py`, `freshness.py` | Idempotent sync, scheduling, staleness |
| `src/mosaic_cp/detection/` | Anomaly rules and evidence |
| `src/mosaic_cp/explainer/` | Prompt, output schema, validator, evaluation set |
| `src/mosaic_cp/review.py`, `audit.py` | Proposal state machine and audit trail |
| `src/mosaic_cp/api/main.py` | FastAPI routes |
| `migrations/` | Alembic migrations, including RLS policies |
| `docs/` | Architecture, detection rules, explainer contract, read-only connection guide |

## Run it

Requires Python 3.12+ and PostgreSQL 16+.

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
createdb mosaic_control_plane
psql -d mosaic_control_plane -f scripts/bootstrap_local_roles.sql
.venv/bin/alembic upgrade head
cp .env.example .env            # set MOSAIC_DEV_HEADER_AUTH=true for local use only
.venv/bin/python scripts/seed_demo.py
.venv/bin/uvicorn --factory mosaic_cp.api.main:app_factory --port 8791
```

The seed script prints a tenant ID, user ID and account ID. Then:

```sh
curl -s -H "X-Tenant-Id: <tenant>" -H "X-User-Id: <user>" -X POST \
  localhost:8791/api/v1/accounts/<account>/detect
curl -s -H "X-Tenant-Id: <tenant>" -H "X-User-Id: <user>" \
  "localhost:8791/api/v1/anomalies?status=open"
```

Header auth is a development placeholder. Don't enable it outside localhost.

## Tests

```sh
.venv/bin/pytest -q
.venv/bin/ruff check src tests scripts migrations
.venv/bin/mypy
```
