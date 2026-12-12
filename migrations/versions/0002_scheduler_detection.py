"""scheduler work table, sync health/freshness, budgets, detection runs

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-21

* sync_jobs: one row per (account, local-date slot). The scheduler claims rows with
  FOR UPDATE SKIP LOCKED, so several workers never run the same slot.
* ad_accounts gets schedule settings + sync health so AUTH_EXPIRED stops scheduling
  and freshness can be shown without scanning sync_runs.
* campaigns.daily_budget_micros: current budget snapshot for the budget-depletion rule.
* anomalies uniqueness treats NULL campaign_id (account-level) as equal.
* detection_runs: every evaluation (fire / no_fire / hold) is kept for audit.
* adsmon_due_tenants(): SECURITY DEFINER, returns only tenant ids that have active
  accounts, so the scheduler can iterate tenants without bypassing RLS on data.
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

RLS = """
ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {t} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {t}
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
"""

UPGRADE_SQL = """
ALTER TABLE ad_accounts
    ADD COLUMN sync_hours_local  smallint[] NOT NULL DEFAULT '{6,18}'
        CHECK (cardinality(sync_hours_local) BETWEEN 1 AND 4
               AND 0 <= ALL (sync_hours_local) AND 23 >= ALL (sync_hours_local)),
    ADD COLUMN stale_after_hours integer NOT NULL DEFAULT 36 CHECK (stale_after_hours BETWEEN 1 AND 720),
    ADD COLUMN sync_health       text NOT NULL DEFAULT 'unknown'
        CHECK (sync_health IN ('unknown','ok','retrying','rate_limited','auth_expired','failing')),
    ADD COLUMN last_success_at   timestamptz,
    ADD COLUMN last_error_code   text,
    ADD COLUMN last_error_at     timestamptz;

ALTER TABLE campaigns
    ADD COLUMN daily_budget_micros bigint CHECK (daily_budget_micros >= 0);

-- 0001's unique key treated NULL campaign_id as distinct, so account-level duplicates may
-- exist. Keep the oldest; drop the rest unless a proposal references them (then the
-- constraint below fails loudly and needs a manual merge).
DELETE FROM anomalies x
 USING anomalies keep
 WHERE x.campaign_id IS NULL AND keep.campaign_id IS NULL
   AND x.tenant_id = keep.tenant_id AND x.account_id = keep.account_id
   AND x.rule_id = keep.rule_id AND x.window_from = keep.window_from AND x.window_to = keep.window_to
   AND (keep.detected_at, keep.id) < (x.detected_at, x.id)
   AND NOT EXISTS (SELECT 1 FROM proposals pr WHERE pr.tenant_id = x.tenant_id AND pr.anomaly_id = x.id);
ALTER TABLE anomalies
    DROP CONSTRAINT anomalies_tenant_id_account_id_rule_id_campaign_id_window_f_key;
ALTER TABLE anomalies
    ADD CONSTRAINT anomalies_dedupe
    UNIQUE NULLS NOT DISTINCT (tenant_id, account_id, rule_id, campaign_id, window_from, window_to);

CREATE TABLE sync_jobs (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL,
    account_id       uuid NOT NULL,
    slot_key         text NOT NULL,              -- '<account-local date>@<hour>'
    date_from        date NOT NULL,
    date_to          date NOT NULL,
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','running','succeeded','failed','dead')),
    attempts         integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts     integer NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    next_attempt_at  timestamptz NOT NULL,
    locked_by        text,
    locked_at        timestamptz,
    sync_run_id      uuid,
    last_error_code  text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, account_id) REFERENCES ad_accounts(tenant_id, id),
    FOREIGN KEY (tenant_id, account_id, sync_run_id) REFERENCES sync_runs(tenant_id, account_id, id),
    UNIQUE (tenant_id, account_id, slot_key),
    CHECK (date_from <= date_to)
);
CREATE INDEX sync_jobs_due ON sync_jobs (tenant_id, status, next_attempt_at);

CREATE TABLE detection_runs (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL,
    account_id   uuid NOT NULL,
    as_of        date NOT NULL,                  -- account-local "today"
    results      jsonb NOT NULL CHECK (jsonb_typeof(results) = 'array'),
    fired        integer NOT NULL DEFAULT 0,
    held         integer NOT NULL DEFAULT 0,
    created_at   timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, account_id) REFERENCES ad_accounts(tenant_id, id)
);
"""

DUE_TENANTS_SQL = """
DO $$
DECLARE s text := current_schema();
BEGIN
  EXECUTE format($f$
    CREATE FUNCTION %1$I.adsmon_due_tenants() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = %1$I, pg_temp AS
    'SELECT DISTINCT t.id FROM tenants t JOIN ad_accounts a ON a.tenant_id = t.id
      WHERE t.status = ''active'' AND a.status = ''active'''
  $f$, s);
  EXECUTE format('REVOKE ALL ON FUNCTION %I.adsmon_due_tenants() FROM PUBLIC', s);
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ads_monitor_app') THEN
    EXECUTE format('GRANT EXECUTE ON FUNCTION %I.adsmon_due_tenants() TO ads_monitor_app', s);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %I.sync_jobs, %I.detection_runs TO ads_monitor_app', s, s);
  END IF;
END $$;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    for t in ("sync_jobs", "detection_runs"):
        op.execute(RLS.format(t=t))
    op.execute(DUE_TENANTS_SQL)


def downgrade() -> None:
    op.execute(
        """
        DROP FUNCTION IF EXISTS adsmon_due_tenants();
        DROP TABLE IF EXISTS detection_runs, sync_jobs;
        ALTER TABLE anomalies DROP CONSTRAINT anomalies_dedupe;
        ALTER TABLE anomalies ADD CONSTRAINT anomalies_tenant_id_account_id_rule_id_campaign_id_window_f_key
            UNIQUE (tenant_id, account_id, rule_id, campaign_id, window_from, window_to);
        ALTER TABLE campaigns DROP COLUMN daily_budget_micros;
        ALTER TABLE ad_accounts DROP COLUMN sync_hours_local, DROP COLUMN stale_after_hours,
            DROP COLUMN sync_health, DROP COLUMN last_success_at, DROP COLUMN last_error_code,
            DROP COLUMN last_error_at;
        """
    )
