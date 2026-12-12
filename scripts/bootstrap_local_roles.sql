-- Local development only. Creates the non-owner role the app switches to with
-- SET LOCAL ROLE so that PostgreSQL row-level security actually applies
-- (table owners and superusers bypass RLS). NOLOGIN: nobody can connect as it.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ads_monitor_app') THEN
    CREATE ROLE ads_monitor_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
  END IF;
END $$;
