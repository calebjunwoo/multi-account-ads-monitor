"""Run one scheduler pass (plan due slots, run due jobs) against the MOCK connector.

    .venv/bin/python scripts/run_scheduler.py

Call it from cron/launchd every ~5 minutes. Safe to run concurrently.
"""
import json

from ads_monitor.config import get_settings
from ads_monitor.connectors.mock_google_ads import sample_connector
from ads_monitor.db import make_engine
from ads_monitor.scheduler import run_scheduler_once


def main() -> None:
    s = get_settings()
    if s.ads_connector != "mock":
        raise SystemExit("only the mock connector is wired; real accounts need an approved step")
    rep = run_scheduler_once(make_engine(s), sample_connector(), app_role=s.db_app_role or None,
                             lookback_days=s.conversion_lookback_days)
    print(json.dumps(rep.__dict__, default=str, indent=2))


if __name__ == "__main__":
    main()
