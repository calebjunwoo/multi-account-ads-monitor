"""MCP-002 smoke test against YOUR real account (read-only). Run only after
docs/connect-real-account.md is done.

    ADS_MONITOR_ADS_CONNECTOR=live ADS_MONITOR_GOOGLE_ADS_API_VERSION=v26 \\
      .venv/bin/python scripts/smoke_test_live.py --customer-id 123-456-7890 [--login-customer-id 111-222-3333]

Makes exactly two read calls and prints campaign IDs only. Exit code 0 = passed.
"""
import argparse
import sys

from ads_monitor.config import get_settings
from ads_monitor.connectors.factory import build_connector
from ads_monitor.errors import AdsMonitorError
from ads_monitor.smoke import run_smoke


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--customer-id", required=True, help="the client account to read (10 digits, dashes ok)")
    ap.add_argument("--login-customer-id", help="manager (MCC) id, only if you access the account through it")
    args = ap.parse_args()
    s = get_settings()
    if s.ads_connector != "live":
        print("set ADS_MONITOR_ADS_CONNECTOR=live to run the real-account smoke test", file=sys.stderr)
        return 2
    connector = build_connector(s)
    transport = connector._transport  # type: ignore[attr-defined]
    try:
        rep = run_smoke(connector, transport, customer_id=args.customer_id,  # type: ignore[arg-type]
                        login_customer_id=args.login_customer_id)
    except AdsMonitorError as exc:
        print(f"FAILED [{exc.code}]: {exc}", file=sys.stderr)
        print("see the failure table in docs/connect-real-account.md", file=sys.stderr)
        return 1
    print(f"accessible customers: {len(rep.accessible_customer_ids)} (target listed: {rep.target_accessible})")
    print(f"campaign ids ({len(rep.campaign_ids)}): {', '.join(rep.campaign_ids) or '-'}")
    for m, path, st in rep.calls:
        print(f"  {m} {path} -> {st}")
    print(f"write calls: {rep.write_calls}")
    print("PASSED" if rep.passed else "FAILED")
    return 0 if rep.passed else 1


if __name__ == "__main__":
    sys.exit(main())
