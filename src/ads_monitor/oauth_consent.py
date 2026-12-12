"""One-time OAuth consent for the user's own Google Ads account (installed-app flow).

Loopback redirect on 127.0.0.1 with PKCE (S256) and a state check, as recommended for
desktop apps (https://developers.google.com/identity/protocols/oauth2/native-app).
The refresh token goes straight into the macOS Keychain; it is never printed, logged
or written to a file. Run via scripts/connect_google_ads.py.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

from ads_monitor.connectors.oauth import SCOPE, TOKEN_URL
from ads_monitor.secrets import get_secret, set_secret

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"


class ConsentError(Exception):
    pass


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str


def make_pkce() -> Pkce:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return Pkce(verifier, challenge)


def load_client_secrets(path: Path) -> tuple[str, str]:
    """Read the 'Desktop app' OAuth client JSON downloaded from Google Cloud Console."""
    data = json.loads(path.read_text())
    block = data.get("installed")
    if not block:
        raise ConsentError("expected a Desktop app OAuth client JSON (top-level key 'installed')")
    return block["client_id"], block["client_secret"]


def build_auth_url(*, client_id: str, redirect_uri: str, state: str, pkce: Pkce) -> str:
    q = {
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": pkce.challenge, "code_challenge_method": "S256",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def parse_callback(path: str, expected_state: str) -> str:
    q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    if q.get("state", [""])[0] != expected_state:
        raise ConsentError("state mismatch — possible forged redirect; aborting")
    if "error" in q:
        raise ConsentError(f"consent was not granted: {q['error'][0]}")
    code = q.get("code", [""])[0]
    if not code:
        raise ConsentError("no authorization code in redirect")
    return code


def exchange_and_store(*, code: str, client_id: str, client_secret: str, redirect_uri: str, pkce: Pkce,
                       refresh_token_ref: str, http: httpx.Client | None = None) -> str:
    """Exchange the code, store the refresh token in Keychain, return the granted scope string."""
    http = http or httpx.Client(timeout=30.0)
    resp = http.post(TOKEN_URL, data={
        "code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri,
        "grant_type": "authorization_code", "code_verifier": pkce.verifier,
    })
    body = resp.json() if resp.content else {}
    if resp.status_code != 200:
        raise ConsentError(f"token exchange failed: {body.get('error', resp.status_code)}")
    rt = body.get("refresh_token")
    if not rt:
        raise ConsentError("no refresh token returned; remove the app's access at "
                           "https://myaccount.google.com/permissions and run again")
    scope = body.get("scope", "")
    if SCOPE not in scope.split():
        raise ConsentError("the Google Ads scope was not granted")
    set_secret(refresh_token_ref, rt)
    return scope


def wait_for_redirect(server: HTTPServer, expected_state: str, timeout_s: float = 300.0) -> str:
    """Serve until a request with the right state arrives (or timeout). Stray local requests
    get a 400 and do not end the flow."""
    import time
    captured: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ok = q.get("state", [""])[0] == expected_state
            if ok:
                captured["path"] = self.path
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "<p>Connected. You can close this tab.</p>" if ok else "<p>bad request</p>"
            self.wfile.write(msg.encode())

        def log_message(self, *args):  # silence: the URL contains the auth code
            pass

    server.RequestHandlerClass = Handler
    deadline = time.monotonic() + timeout_s
    while "path" not in captured:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ConsentError("timed out waiting for the browser redirect")
        server.timeout = remaining
        server.handle_request()
    return captured["path"]


def run_consent(*, client_id_ref: str, client_secret_ref: str, refresh_token_ref: str,
                client_secrets_file: Path | None, open_browser: Callable[[str], bool],
                say: Callable[[str], None] = print) -> None:
    if client_secrets_file:
        cid, csec = load_client_secrets(client_secrets_file)
        set_secret(client_id_ref, cid)
        set_secret(client_secret_ref, csec)
        say(f"OAuth client saved to Keychain ({client_id_ref}, {client_secret_ref}). "
            f"You can now delete {client_secrets_file}.")
    cid, csec = get_secret(client_id_ref), get_secret(client_secret_ref)
    pkce, state = make_pkce(), secrets.token_urlsafe(32)
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}"
    url = build_auth_url(client_id=cid, redirect_uri=redirect_uri, state=state, pkce=pkce)
    say("Opening the browser for Google sign-in (scope: Google Ads).")
    if not open_browser(url):
        import sys
        if sys.stdout.isatty():  # never write the in-flight URL (state) into captured logs
            say(f"Could not open a browser. Open this URL yourself:\n{url}")
        else:
            raise ConsentError("could not open a browser; run this script in an interactive terminal")
    try:
        code = parse_callback(wait_for_redirect(server, state), state)
    finally:
        server.server_close()
    scope = exchange_and_store(code=code, client_id=cid, client_secret=csec, redirect_uri=redirect_uri,
                               pkce=pkce, refresh_token_ref=refresh_token_ref)
    say(f"Refresh token saved to Keychain ({refresh_token_ref}). Granted scope: {scope}")
    say("Nothing secret was printed or written to disk.")
