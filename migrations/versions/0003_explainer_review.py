"""AI explanations (W4) and proposal review state machine (W5)

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-23

* analyses: every model call for an anomaly — input hash, raw output, validator verdict.
  Rejected outputs are kept (for evals) but never become proposals.
* proposals: who drafted/submitted, when, and the analysis it came from.
* A trigger enforces the state machine *in the database*, so even a buggy or
  compromised app path cannot jump to `approved`:
      draft        -> pending_review | expired
      needs_review -> pending_review | expired
      pending_review -> approved | rejected | expired
      approved / rejected / expired -> (terminal)
  `approved` additionally requires an approvals row with verdict 'approve' by a
  member with role owner/reviewer who is NOT the submitter, and the proposal must
  not be expired. Approval never creates an execution request (still blocked).
* While a proposal is pending_review, its content, risk, submitter and expiry are
  frozen — including in the same UPDATE that decides it.
* Submissions and approvals must be recorded under the caller's identity
  (`app.user_id`, set per transaction by the application). The runtime role cannot
  write memberships, so it cannot promote anyone to reviewer.
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
CREATE TABLE analyses (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL,
    anomaly_id      uuid NOT NULL,
    provider        text NOT NULL,
    model           text NOT NULL,
    prompt_version  text NOT NULL,
    input_hash      text NOT NULL,
    output_text     text,                   -- raw model output (untrusted)
    output_json     jsonb,                  -- parsed, only when schema-valid
    status          text NOT NULL CHECK (status IN ('validated','rejected')),
    errors          jsonb NOT NULL DEFAULT '[]',
    required_confidence text NOT NULL CHECK (required_confidence IN ('low','medium','high')),
    created_by      text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, anomaly_id) REFERENCES anomalies(tenant_id, id),
    UNIQUE (tenant_id, id),
    CHECK ((status = 'validated') = (output_json IS NOT NULL))
);
CREATE INDEX analyses_anomaly ON analyses (tenant_id, anomaly_id, created_at DESC);

ALTER TABLE proposals
    ADD COLUMN analysis_id   uuid,
    ADD COLUMN created_by    uuid,
    ADD COLUMN submitted_by  uuid,
    ADD COLUMN submitted_at  timestamptz,
    ADD COLUMN decided_at    timestamptz,
    ADD COLUMN updated_at    timestamptz NOT NULL DEFAULT now(),
    ADD CONSTRAINT proposals_analysis_fk FOREIGN KEY (tenant_id, analysis_id) REFERENCES analyses(tenant_id, id),
    ADD CONSTRAINT proposals_submitter_fk FOREIGN KEY (tenant_id, submitted_by)
        REFERENCES memberships(tenant_id, user_id),
    ADD CONSTRAINT proposals_submitted_consistent
        CHECK ((status IN ('draft','needs_review')) OR status = 'expired' OR submitted_by IS NOT NULL);
-- one live proposal per analysis
CREATE UNIQUE INDEX proposals_one_per_analysis ON proposals (tenant_id, analysis_id)
    WHERE analysis_id IS NOT NULL;

CREATE FUNCTION adsmon_proposal_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status NOT IN ('draft', 'needs_review') THEN
            RAISE EXCEPTION 'proposals must start as draft or needs_review (got %)', NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- identity of the proposal never changes
    IF NEW.tenant_id <> OLD.tenant_id OR NEW.anomaly_id <> OLD.anomaly_id
       OR NEW.analysis_id IS DISTINCT FROM OLD.analysis_id THEN
        RAISE EXCEPTION 'proposal identity is immutable' USING ERRCODE = 'check_violation';
    END IF;

    IF OLD.status IN ('approved', 'rejected', 'expired') THEN
        RAISE EXCEPTION 'proposal % is final', OLD.status USING ERRCODE = 'check_violation';
    END IF;

    -- under review: everything a reviewer looked at is frozen, also in the deciding UPDATE
    IF OLD.status = 'pending_review' AND (
           NEW.diff_json IS DISTINCT FROM OLD.diff_json OR NEW.action_type IS DISTINCT FROM OLD.action_type
        OR NEW.rationale IS DISTINCT FROM OLD.rationale OR NEW.risk_level IS DISTINCT FROM OLD.risk_level
        OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
        OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
        OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
        OR NEW.created_by IS DISTINCT FROM OLD.created_by) THEN
        RAISE EXCEPTION 'proposal under review cannot be edited' USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status = OLD.status THEN
        RETURN NEW;
    END IF;

    IF NOT (
        (OLD.status IN ('draft', 'needs_review') AND NEW.status IN ('pending_review', 'expired'))
        OR (OLD.status = 'pending_review' AND NEW.status IN ('approved', 'rejected', 'expired'))
    ) THEN
        RAISE EXCEPTION 'illegal proposal transition % -> %', OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status = 'pending_review' AND (NEW.submitted_by IS NULL
           OR NEW.submitted_by IS DISTINCT FROM NULLIF(current_setting('app.user_id', true), '')::uuid) THEN
        RAISE EXCEPTION 'submit must be recorded under the calling user' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.status = 'pending_review' AND NEW.expires_at <= now() THEN
        RAISE EXCEPTION 'proposal expired' USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status IN ('approved', 'rejected') THEN
        IF NEW.expires_at <= now() THEN
            RAISE EXCEPTION 'proposal expired' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM approvals ap
            JOIN memberships m ON m.tenant_id = ap.tenant_id AND m.user_id = ap.reviewer_id
            WHERE ap.tenant_id = NEW.tenant_id AND ap.proposal_id = NEW.id
              AND ap.verdict = CASE NEW.status WHEN 'approved' THEN 'approve' ELSE 'reject' END
              AND m.role IN ('owner', 'reviewer')
              AND ap.reviewer_id <> NEW.submitted_by
        ) THEN
            RAISE EXCEPTION 'decision % needs a matching approvals row by a reviewer other than the submitter',
                NEW.status USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END $$;

CREATE TRIGGER proposals_state_machine
    BEFORE INSERT OR UPDATE ON proposals
    FOR EACH ROW EXECUTE FUNCTION adsmon_proposal_transition();

-- approvals are append-only and only for proposals under review
CREATE FUNCTION ads_monitor_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'approvals are append-only' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.reviewer_id IS DISTINCT FROM NULLIF(current_setting('app.user_id', true), '')::uuid THEN
        RAISE EXCEPTION 'approval must be recorded under the calling user' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM proposals p WHERE p.tenant_id = NEW.tenant_id AND p.id = NEW.proposal_id
                   AND p.status = 'pending_review') THEN
        RAISE EXCEPTION 'proposal is not pending review' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER approvals_guard
    BEFORE INSERT OR UPDATE OR DELETE ON approvals
    FOR EACH ROW EXECUTE FUNCTION ads_monitor_approval_guard();
CREATE UNIQUE INDEX approvals_one_per_proposal ON approvals (tenant_id, proposal_id);
"""

RLS = """
ALTER TABLE analyses ENABLE ROW LEVEL SECURITY;
ALTER TABLE analyses FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON analyses
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
DO $$
DECLARE s text := current_schema();
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ads_monitor_app') THEN
    EXECUTE format('GRANT SELECT, INSERT ON %I.analyses TO ads_monitor_app', s);
    EXECUTE format('REVOKE UPDATE, DELETE ON %I.analyses FROM ads_monitor_app', s);
    EXECUTE format('REVOKE UPDATE, DELETE ON %I.approvals FROM ads_monitor_app', s);
    -- the runtime role must not be able to grant itself (or anyone) the reviewer role
    EXECUTE format('REVOKE INSERT, UPDATE, DELETE ON %I.memberships FROM ads_monitor_app', s);
  END IF;
END $$;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    op.execute(RLS)


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS approvals_guard ON approvals;
        DROP FUNCTION IF EXISTS ads_monitor_approval_guard();
        DROP INDEX IF EXISTS approvals_one_per_proposal;
        DROP TRIGGER IF EXISTS proposals_state_machine ON proposals;
        DROP FUNCTION IF EXISTS adsmon_proposal_transition();
        DROP INDEX IF EXISTS proposals_one_per_analysis;
        ALTER TABLE proposals DROP CONSTRAINT IF EXISTS proposals_submitted_consistent,
            DROP CONSTRAINT IF EXISTS proposals_submitter_fk,
            DROP CONSTRAINT IF EXISTS proposals_analysis_fk,
            DROP COLUMN analysis_id, DROP COLUMN created_by, DROP COLUMN submitted_by,
            DROP COLUMN submitted_at, DROP COLUMN decided_at, DROP COLUMN updated_at;
        DROP TABLE IF EXISTS analyses;
        """
    )
