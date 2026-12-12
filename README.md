# Multi-account ads monitor

[![CI](https://github.com/calebjunwoo/multi-account-ads-monitor/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/calebjunwoo/multi-account-ads-monitor/actions/workflows/ci.yml)

A Python backend for agencies that look after many Google Ads accounts at once. It syncs account data read-only, flags unusual changes with the evidence behind them, has an LLM explain each flag, and puts any suggested change through a human approval step. There is no code path that writes to an ad account.

## Problem

An agency analyst with 30 to 50 client accounts can't open each one every morning. The Google Ads manager (MCC) view shows totals but not which account moved, why, or whether the data is even fresh. Letting an AI agent edit accounts directly is not something clients sign off on.

## Run it

Requirements: Python 3.11+, PostgreSQL 16. Copy `.env.example` to `.env`, create the database and the restricted app role, then:

```bash
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/alembic upgrade head
.venv/bin/python -m ads_monitor.main
```

`.env.example` documents every variable, including the mock and live connector switch and the LLM provider. Health is at `GET /health`.

## Design choices

The design follows one rule: read first, then suggest, simulate and approve. Execution would need a separate permission that this version doesn't have.

- Sync: A connector pulls daily metrics per account. Syncs are idempotent: re-running with the same key makes no API calls, overlapping ranges create no duplicate rows, and restated conversions are stored as revisions.
- Scheduler: Jobs run at 06:00 and 18:00 in each account's own time zone, back off on HTTP 429, stop on expired tokens, and recover jobs from crashed workers. Stale data is marked as stale.
- Detection uses four rules: CPA increase, spend spike, conversion drop and budget exhaustion risk. Each anomaly stores evidence as row IDs, and the rules hold back when data is stale, missing, too small or still inside the conversion lag window.
- Explainer: An LLM writes a short explanation from the evidence only. A validator rejects any number, date or row ID that isn't in the evidence, rejects causal claims, and sets the confidence score itself. Campaign names are treated as untrusted text and never passed to the model.
- Review: Proposals move through draft, submitted, approved, rejected and expired. Self-approval and cross-tenant actions are blocked by a database trigger as well as the API, and `/execution-requests` always returns 403.
- Isolation: Every tenant table uses Postgres row-level security under a non-login app role that cannot bypass it.

### Architecture

Modular monolith, FastAPI and SQLAlchemy over PostgreSQL, with Alembic migrations and a PostgreSQL-backed job queue. See `docs/architecture.md` for the module map and data flow, `docs/adr/` for the decisions and `docs/operator-runbook.md` for operations.

## Verification

- 288 tests pass, with `ruff` and `mypy` clean on 36 source files (checked 2026-12-05, Python 3.13, PostgreSQL 16). The tests run against a real Postgres schema as the restricted app role, so RLS is exercised, not mocked.
- The explainer evaluation set has 42 cases: 10 real anomalies, 10 normal periods, 10 missing or late data cases and 12 deliberately malicious model outputs. All pass. These runs use a fake model; the same harness is meant for a real one.
- CI runs ruff, mypy, a migration upgrade-downgrade-upgrade cycle and pytest on every push.

```bash
.venv/bin/python -m pytest
```

Tests need a PostgreSQL 16 database; `tests/conftest.py` documents the setup.

## Scope

The backend is complete and tested, with the Google Ads connector running against a mock API — the real connector is behind the same interface and needs a developer token to go live. It is a backend only: there is no dashboard. All account data in the repo is synthetic.

## License

MIT. See [LICENSE](LICENSE).
