"""Connect YOUR Google Ads account (run it yourself, in your own terminal).

    .venv/bin/python scripts/connect_google_ads.py --client-secrets ~/Downloads/client_secret_XXXX.json

* Opens the browser for Google sign-in and consent (scope: adwords).
* Stores the OAuth client and the refresh token in the macOS Keychain only.
* Prints no token, writes no secret file. Never paste secrets into chat.
* Second run (client already in Keychain): omit --client-secrets.
See docs/connect-real-account.md.
"""
import argparse
import sys
import webbrowser
from pathlib import Path

from ads_monitor.config import get_settings
from ads_monitor.oauth_consent import ConsentError, run_consent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client-secrets", type=Path, help="Desktop-app OAuth client JSON from Google Cloud Console")
    args = ap.parse_args()
    s = get_settings()
    try:
        run_consent(client_id_ref=s.google_ads_client_id_ref, client_secret_ref=s.google_ads_client_secret_ref,
                    refresh_token_ref=s.google_ads_refresh_token_ref, client_secrets_file=args.client_secrets,
                    open_browser=webbrowser.open)
    except ConsentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
