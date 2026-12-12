"""initial schema: tenancy, accounts, metrics, sync runs, review workflow, audit

Revision ID: 0001
Revises:
Create Date: 2026-11-21

Design notes (see docs/architecture.md §DB):
* Every tenant-owned table has NOT NULL tenant_id and RLS keyed on the
  transaction-local setting `app.tenant_id`. Unset setting => zero rows.
* Child tables reference parents through composite (tenant_id, id) FKs, so a
  row can never point at another tenant's account/campaign even by bug.
* Money is BIGINT micros. KPI ratios are derived (view), and CPA is NULL when
  conversions = 0.
* execution_requests is blocked by trigger until the P1 execution gate.
* audit_events is append-only (trigger) and hash-chained by the application.
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TENANT_TABLES = [
    "memberships",
    "ad_accounts",
    "connections",
    "sync_runs",
    "campaigns",
    "campaign_daily_metrics",
    "anomalies",
    "proposals",
    "approvals",
    "execution_requests",
    "audit_events",
]

CID = r"'^[0-9]{10}$'"

UPGRADE_SQL = f"""
CREATE TABLE tenants (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','archived')),
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Global identities. Tenant access is only through memberships.
CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email         text NOT NULL UNIQUE CHECK (email = lower(email)),
    display_name  text,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    user_id     uuid NOT NULL REFERENCES users(id),
    role        text NOT NULL CHECK (role IN ('owner','operator','reviewer','viewer')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id)
);

CREATE TABLE ad_accounts (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL REFERENCES tenants(id),
    provider              text NOT NULL DEFAULT 'google_ads' CHECK (provider IN ('google_ads')),
    provider_customer_id  text NOT NULL CHECK (provider_customer_id ~ {CID}),
    manager_customer_id   text CHECK (manager_customer_id ~ {CID}),
    descriptive_name      text,
    currency_code         char(3) NOT NULL CHECK (currency_code ~ '^[A-Z]{{3}}$'),
    timezone              text NOT NULL CHECK (timezone ~ '^[A-Za-z_]+(/[A-Za-z0-9_+-]+)*$'),
    status                text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','disconnected')),
    created_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, provider, provider_customer_id),
    UNIQUE (tenant_id, id),
    CHECK (manager_customer_id IS NULL OR manager_customer_id <> provider_customer_id)
);

-- Credentials are never stored here, only a reference to a secret manager entry.
CREATE TABLE connections (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          uuid NOT NULL REFERENCES tenants(id),
    provider           text NOT NULL DEFAULT 'google_ads' CHECK (provider IN ('google_ads')),
    login_customer_id  text CHECK (login_customer_id ~ {CID}),
    secret_ref         text NOT NULL
                       CHECK (secret_ref ~ '^(env|keychain|gcp-sm|aws-sm|vault)://[A-Za-z0-9_./-]{{1,200}}$'),
    scopes             text[] NOT NULL DEFAULT '{{}}',
    health_state       text NOT NULL DEFAULT 'unknown'
                       CHECK (health_state IN ('unknown','healthy','degraded','auth_expired','revoked')),
    last_checked_at    timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE sync_runs (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL,
    account_id       uuid NOT NULL,
    idempotency_key  text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 200),
    date_from        date NOT NULL,
    date_to          date NOT NULL,
    status           text NOT NULL CHECK (status IN ('running','succeeded','failed')),
    attempt          integer NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    started_at       timestamptz NOT NULL DEFAULT now(),
    ended_at         timestamptz,
    cursor           jsonb,
    source           text NOT NULL,
    source_version   text NOT NULL,
    rows_fetched     integer NOT NULL DEFAULT 0,
    rows_inserted    integer NOT NULL DEFAULT 0,
    rows_updated     integer NOT NULL DEFAULT 0,
    rows_unchanged   integer NOT NULL DEFAULT 0,
    rows_stale       integer NOT NULL DEFAULT 0,  -- older than what is stored; skipped
    error_code       text,
    error_detail     text,
    retryable        boolean,
    FOREIGN KEY (tenant_id, account_id) REFERENCES ad_accounts(tenant_id, id),
    UNIQUE (tenant_id, account_id, idempotency_key),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, account_id, id),
    CHECK (date_from <= date_to),
    CHECK ((status = 'failed') = (error_code IS NOT NULL))
);
CREATE INDEX sync_runs_account_started ON sync_runs (tenant_id, account_id, started_at DESC);

CREATE TABLE campaigns (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL,
    account_id            uuid NOT NULL,
    provider_campaign_id  text NOT NULL CHECK (provider_campaign_id ~ '^[0-9]{{1,20}}$'),
    name                  text,   -- untrusted (prompt-injection surface)
    status                text,
    channel_type          text,
    first_seen_at         timestamptz NOT NULL DEFAULT now(),
    last_seen_at          timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, account_id) REFERENCES ad_accounts(tenant_id, id),
    UNIQUE (tenant_id, account_id, provider_campaign_id),
    UNIQUE (tenant_id, account_id, id)
);

CREATE TABLE campaign_daily_metrics (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL,
    account_id        uuid NOT NULL,
    campaign_id       uuid NOT NULL,
    date_local        date NOT NULL,              -- account-timezone calendar date
    currency_code     char(3) NOT NULL CHECK (currency_code ~ '^[A-Z]{{3}}$'),
    cost_micros       bigint  NOT NULL CHECK (cost_micros >= 0),
    impressions       bigint  NOT NULL CHECK (impressions >= 0),
    clicks            bigint  NOT NULL CHECK (clicks >= 0),
    conversions       numeric(20,6) NOT NULL CHECK (conversions >= 0),
    conversion_value  numeric(20,6) NOT NULL CHECK (conversion_value >= 0),
    source            text NOT NULL,
    source_version    text NOT NULL,
    payload_hash      text NOT NULL,
    revision          integer NOT NULL DEFAULT 1,
    first_sync_run_id uuid NOT NULL,
    last_sync_run_id  uuid NOT NULL,
    fetched_at        timestamptz NOT NULL,       -- UTC instant
    updated_at        timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, account_id, campaign_id) REFERENCES campaigns(tenant_id, account_id, id),
    FOREIGN KEY (tenant_id, account_id, first_sync_run_id) REFERENCES sync_runs(tenant_id, account_id, id),
    FOREIGN KEY (tenant_id, account_id, last_sync_run_id) REFERENCES sync_runs(tenant_id, account_id, id),
    UNIQUE (tenant_id, account_id, campaign_id, date_local)
);
CREATE INDEX cdm_account_date ON campaign_daily_metrics (tenant_id, account_id, date_local);

-- Derived KPIs. security_invoker => RLS of the querying role applies.
-- Ratios stay NUMERIC (tiny fractional conversions can push CPA past bigint).
CREATE VIEW campaign_daily_kpis WITH (security_invoker = true) AS
SELECT m.*,
       CASE WHEN m.conversions > 0 THEN round(m.cost_micros / m.conversions) END        AS cpa_micros,
       CASE WHEN m.impressions > 0 THEN m.clicks::numeric / m.impressions END          AS ctr,
       CASE WHEN m.clicks > 0 THEN round(m.cost_micros::numeric / m.clicks) END         AS cpc_micros
FROM campaign_daily_metrics m;

CREATE TABLE anomalies (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL,
    account_id     uuid NOT NULL,
    campaign_id    uuid,
    rule_id        text NOT NULL,
    rule_version   text NOT NULL,
    window_from    date NOT NULL,
    window_to      date NOT NULL,
    baseline_from  date,
    baseline_to    date,
    severity       text NOT NULL CHECK (severity IN ('info','low','medium','high','critical')),
    evidence_json  jsonb NOT NULL CHECK (jsonb_typeof(evidence_json) = 'object'),
    status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','dismissed','resolved')),
    detected_at    timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, account_id) REFERENCES ad_accounts(tenant_id, id),
    FOREIGN KEY (tenant_id, account_id, campaign_id) REFERENCES campaigns(tenant_id, account_id, id),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, account_id, rule_id, campaign_id, window_from, window_to),
    CHECK (window_from <= window_to)
);

-- A proposal is a suggestion, never an executable command.
CREATE TABLE proposals (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL,
    anomaly_id   uuid NOT NULL,
    action_type  text NOT NULL,
    diff_json    jsonb NOT NULL,
    rationale    text NOT NULL,
    risk_level   text NOT NULL CHECK (risk_level IN ('low','medium','high')),
    status       text NOT NULL DEFAULT 'draft'
                 CHECK (status IN ('draft','pending_review','needs_review','approved','rejected','expired')),
    expires_at   timestamptz NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, anomaly_id) REFERENCES anomalies(tenant_id, id),
    UNIQUE (tenant_id, id)
);

CREATE TABLE approvals (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL,
    proposal_id  uuid NOT NULL,
    reviewer_id  uuid NOT NULL,
    verdict      text NOT NULL CHECK (verdict IN ('approve','reject')),
    reason       text NOT NULL CHECK (length(reason) > 0),
    reviewed_at  timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, proposal_id) REFERENCES proposals(tenant_id, id),
    FOREIGN KEY (tenant_id, reviewer_id) REFERENCES memberships(tenant_id, user_id),
    UNIQUE (tenant_id, id)
);

CREATE TABLE execution_requests (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          uuid NOT NULL,
    proposal_id        uuid NOT NULL,
    approval_id        uuid NOT NULL,
    approval_snapshot  jsonb NOT NULL,
    mode               text NOT NULL CHECK (mode IN ('dry_run','execute')),
    idempotency_key    text NOT NULL,
    status             text NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, proposal_id) REFERENCES proposals(tenant_id, id),
    FOREIGN KEY (tenant_id, approval_id) REFERENCES approvals(tenant_id, id),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE FUNCTION adsmon_block_execution() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'execution_requests are disabled in the MVP (P1 execution gate not approved)'
        USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER execution_requests_disabled
    BEFORE INSERT OR UPDATE ON execution_requests
    FOR EACH ROW EXECUTE FUNCTION adsmon_block_execution();

CREATE TABLE audit_events (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq            bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    tenant_id      uuid NOT NULL REFERENCES tenants(id),
    actor_type     text NOT NULL CHECK (actor_type IN ('user','system','ai')),
    actor_id       text NOT NULL,
    event_type     text NOT NULL,
    resource_type  text NOT NULL,
    resource_id    text,
    before_hash    text,
    after_hash     text,
    payload        jsonb NOT NULL DEFAULT '{{}}',
    prev_hash      text,
    event_hash     text NOT NULL,
    happened_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_events_tenant_seq ON audit_events (tenant_id, seq);

CREATE FUNCTION adsmon_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER audit_events_append_only
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION adsmon_audit_append_only();
"""

RLS_TEMPLATE = """
ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {t} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {t}
    USING ({col} = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK ({col} = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
"""

# Grants only if the app role already exists (created by scripts/bootstrap_local_roles.sql).
GRANTS_SQL = """
DO $$
DECLARE s text := current_schema();
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ads_monitor_app') THEN
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO ads_monitor_app', s);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA %I TO ads_monitor_app', s);
    EXECUTE format('REVOKE UPDATE, DELETE ON %I.audit_events FROM ads_monitor_app', s);
    EXECUTE format('REVOKE INSERT, UPDATE ON %I.tenants FROM ads_monitor_app', s);
    -- users has no tenant_id/RLS: the runtime role must not enumerate identities.
    EXECUTE format('REVOKE ALL ON %I.users FROM ads_monitor_app', s);
  END IF;
END $$;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    op.execute(RLS_TEMPLATE.format(t="tenants", col="id"))
    for t in TENANT_TABLES:
        op.execute(RLS_TEMPLATE.format(t=t, col="tenant_id"))
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    op.execute(
        """
        DROP VIEW IF EXISTS campaign_daily_kpis;
        DROP TABLE IF EXISTS execution_requests, approvals, proposals, anomalies,
            campaign_daily_metrics, campaigns, sync_runs, connections, ad_accounts,
            audit_events, memberships, users, tenants CASCADE;
        DROP FUNCTION IF EXISTS adsmon_block_execution();
        DROP FUNCTION IF EXISTS adsmon_audit_append_only();
        """
    )
