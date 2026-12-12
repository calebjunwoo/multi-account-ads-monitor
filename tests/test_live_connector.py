"""MCP-002 preparation: live transport, OAuth consent, secrets, smoke test.
No network: Google endpoints are replaced by httpx.MockTransport. No real Keychain:
an in-memory keyring backend is installed for every test in this module."""
import json
import urllib.parse

import httpx
import keyring
import keyring.backend
import pytest

from ads_monitor.config import Settings
from ads_monitor.connectors.base import RequestContext
from ads_monitor.connectors.factory import build_connector
from ads_monitor.connectors.google_ads import BASE_URL, GoogleAdsReadOnlyConnector, HttpRequest
from ads_monitor.connectors.live_transport import AccessLevelError, AuthorizationError, HttpxTransport
from ads_monitor.connectors.mock_google_ads import MockGoogleAdsConnector
from ads_monitor.connectors.oauth import SCOPE, TOKEN_URL, RefreshingAccessToken
from ads_monitor.errors import AuthExpiredError, RateLimitedError, TransientUpstreamError, WriteDisabledError
from ads_monitor.oauth_consent import (
    ConsentError,
    build_auth_url,
    exchange_and_store,
    load_client_secrets,
    make_pkce,
    parse_callback,
)
from ads_monitor.secrets import SecretNotFoundError, get_secret, parse_ref, set_secret
from ads_monitor.smoke import run_smoke

REFRESH = "1//fake-refresh-token-value"
ACCESS = "ya29.fake-access-token"


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.store.pop((service, username), None)


@pytest.fixture(autouse=True)
def memory_keyring():
    previous = keyring.get_keyring()
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    yield kr
    keyring.set_keyring(previous)


def _ads_transport(handler):
    return HttpxTransport(client=httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler)))


def _connector(transport, token="tok"):
    return GoogleAdsReadOnlyConnector(api_version="v26", access_token_provider=lambda: token, transport=transport)


# ---------------------------------------------------------------- secrets
def test_secret_refs_roundtrip_and_never_echo_values(memory_keyring, monkeypatch):
    set_secret("keychain://ads-monitor-google-ads/refresh-token", REFRESH)
    assert get_secret("keychain://ads-monitor-google-ads/refresh-token") == REFRESH
    monkeypatch.setenv("ADS_MONITOR_TEST_SECRET", "abc")
    assert get_secret("env://ADS_MONITOR_TEST_SECRET") == "abc"
    with pytest.raises(SecretNotFoundError) as e:
        get_secret("keychain://ads-monitor-google-ads/missing")
    assert "missing" in str(e.value)
    for bad in ("1//raw-token", "keychain://only-service", "file:///tmp/x"):
        with pytest.raises(ValueError):
            parse_ref(bad)
    with pytest.raises(ValueError):
        set_secret("env://X", "v")


# ---------------------------------------------------------------- transport
def test_live_transport_sends_only_allowlisted_reads():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, dict(req.headers)))
        if req.url.path.endswith("listAccessibleCustomers"):
            return httpx.Response(200, json={"resourceNames": ["customers/1234567890"]})
        return httpx.Response(200, json=[{"results": [{"campaign": {"id": "111"}}, {"campaign": {"id": "112"}}]}])

    t = _ads_transport(handler)
    c = _connector(t)
    assert c.list_accessible_customers() == ["1234567890"]
    rows = c.search(RequestContext("123-456-7890", "111-222-3333"), "SELECT campaign.id FROM campaign")
    assert [r["campaign"]["id"] for r in rows] == ["111", "112"]
    assert [(m, p) for m, p, _ in seen] == [("GET", "/v26/customers:listAccessibleCustomers"),
                                            ("POST", "/v26/customers/1234567890/googleAds:searchStream")]
    hdr = seen[1][2]
    assert hdr["login-customer-id"] == "1112223333" and hdr["authorization"] == "Bearer tok"
    assert "developer-token" not in hdr  # sunset 2026-09-09; not sent
    assert t.calls == [("GET", "/v26/customers:listAccessibleCustomers", 200),
                       ("POST", "/v26/customers/1234567890/googleAds:searchStream", 200)]


@pytest.mark.parametrize("path", ["/v26/customers/1234567890/campaignBudgets:mutate",
                                  "/v26/customers/1234567890/googleAds:mutate",
                                  "/v26/customers/1234567890/campaigns/1"])
def test_live_transport_blocks_non_read_paths_before_network(path):
    def handler(req):
        raise AssertionError("must not reach the network")

    t = _ads_transport(handler)
    with pytest.raises(WriteDisabledError):
        t(HttpRequest("POST", path, {"Authorization": "Bearer x"}, {}))
    assert t.calls == []


@pytest.mark.parametrize("status,body,exc", [
    (401, {"error": {"status": "UNAUTHENTICATED"}}, AuthExpiredError),
    (429, {"error": {"status": "RESOURCE_EXHAUSTED"}}, RateLimitedError),
    (503, {}, TransientUpstreamError),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"errors": [{"errorCode": {
        "authorizationError": "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION"}}]}]}}, AccessLevelError),
    (403, {"error": {"details": [{"errors": [{"errorCode": {
        "authorizationError": "USER_PERMISSION_DENIED"}}]}]}}, AuthorizationError),
    (403, {"error": {"details": [{"errors": [{"errorCode": {
        "authorizationError": "DEVELOPER_TOKEN_PROHIBITED"}}]}]}}, AuthorizationError),
])
def test_live_transport_maps_errors(status, body, exc):
    t = _ads_transport(lambda req: httpx.Response(status, json=body))
    with pytest.raises(exc):
        _connector(t).list_accessible_customers()


def test_error_messages_tell_the_user_what_to_do():
    def run(code):
        body = {"error": {"details": [{"errors": [{"errorCode": {"authorizationError": code}}]}]}}
        t = _ads_transport(lambda req: httpx.Response(403, json=body))
        with pytest.raises(Exception) as e:
            _connector(t).list_accessible_customers()
        return str(e.value)
    assert "Explorer access" in run("CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION")
    assert "--login-customer-id" in run("USER_PERMISSION_DENIED")
    assert "new Cloud project" in run("SOMETHING_NEW")


def test_developer_token_is_optional_and_only_sent_when_configured(memory_keyring):
    seen = []

    def handler(req):
        seen.append(dict(req.headers))
        return httpx.Response(200, json={"resourceNames": []})

    set_secret("keychain://ads-monitor-google-ads/developer-token", "legacy-dev-token")
    t = _ads_transport(handler)
    GoogleAdsReadOnlyConnector(api_version="v26", access_token_provider=lambda: "tok", transport=t,
                               developer_token_provider=lambda: get_secret(
                                   "keychain://ads-monitor-google-ads/developer-token")).list_accessible_customers()
    _connector(_ads_transport(handler)).list_accessible_customers()
    assert seen[0]["developer-token"] == "legacy-dev-token" and "developer-token" not in seen[1]
    assert Settings().google_ads_developer_token_ref == ""


def test_factory_live_requires_pinned_version_and_mock_is_default():
    assert isinstance(build_connector(Settings()), MockGoogleAdsConnector)
    with pytest.raises(RuntimeError, match="must be pinned"):
        build_connector(Settings(ads_connector="live"))
    live = build_connector(Settings(ads_connector="live", google_ads_api_version="v26"))
    assert isinstance(live, GoogleAdsReadOnlyConnector) and live.api_version == "v26"
    with pytest.raises(RuntimeError):
        build_connector(Settings(ads_connector="something"))


def test_factory_live_reads_secrets_from_keychain_lazily(memory_keyring):
    # building the connector must not read secrets (they are fetched per token refresh)
    build_connector(Settings(ads_connector="live", google_ads_api_version="v26"))
    assert memory_keyring.store == {}


# ---------------------------------------------------------------- access token refresh
def _token_http(responses):
    calls = []

    def handler(req: httpx.Request):
        calls.append(urllib.parse.parse_qs(req.content.decode()))
        return responses.pop(0)

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_access_token_refresh_and_cache(memory_keyring):
    set_secret("keychain://s/rt", REFRESH)
    http, calls = _token_http([httpx.Response(200, json={"access_token": ACCESS, "expires_in": 3600})])
    tok = RefreshingAccessToken(client_id=lambda: "cid", client_secret=lambda: "csec",
                                refresh_token=lambda: get_secret("keychain://s/rt"), http=http)
    assert tok() == ACCESS and tok() == ACCESS  # second call cached
    assert len(calls) == 1 and calls[0]["grant_type"] == ["refresh_token"]


def test_revoked_refresh_token_is_auth_expired_without_leaking_it():
    http, _ = _token_http([httpx.Response(400, json={"error": "invalid_grant",
                                                       "error_description": "Token has been expired"})])
    tok = RefreshingAccessToken(client_id=lambda: "cid", client_secret=lambda: "csec",
                                refresh_token=lambda: REFRESH, http=http)
    with pytest.raises(AuthExpiredError) as e:
        tok()
    assert "invalid_grant" in str(e.value) and REFRESH not in str(e.value)


# ---------------------------------------------------------------- OAuth consent
def test_auth_url_uses_pkce_loopback_offline_access():
    pkce = make_pkce()
    url = build_auth_url(client_id="cid.apps.googleusercontent.com", redirect_uri="http://127.0.0.1:54321",
                         state="st", pkce=pkce)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert q["scope"] == [SCOPE] and q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["code_challenge_method"] == ["S256"] and q["code_challenge"] == [pkce.challenge]
    assert q["redirect_uri"] == ["http://127.0.0.1:54321"]
    assert pkce.verifier not in url and 43 <= len(pkce.verifier) <= 128


def test_callback_requires_matching_state():
    assert parse_callback("/?state=good&code=abc", "good") == "abc"
    with pytest.raises(ConsentError, match="state mismatch"):
        parse_callback("/?state=evil&code=abc", "good")
    with pytest.raises(ConsentError, match="not granted"):
        parse_callback("/?state=good&error=access_denied", "good")


def test_exchange_stores_refresh_token_only_in_keychain(memory_keyring, capsys):
    pkce = make_pkce()
    http, calls = _token_http([httpx.Response(200, json={
        "access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3599, "scope": SCOPE,
        "token_type": "Bearer"})])
    scope = exchange_and_store(code="c", client_id="cid", client_secret="csec",
                               redirect_uri="http://127.0.0.1:5", pkce=pkce,
                               refresh_token_ref="keychain://ads-monitor-google-ads/refresh-token", http=http)
    assert scope == SCOPE
    assert memory_keyring.store[("ads-monitor-google-ads", "refresh-token")] == REFRESH
    assert calls[0]["code_verifier"] == [pkce.verifier] and calls[0]["grant_type"] == ["authorization_code"]
    out = capsys.readouterr()
    assert REFRESH not in out.out + out.err and ACCESS not in out.out + out.err


def test_exchange_without_ads_scope_or_refresh_token_fails(memory_keyring):
    for body in ({"access_token": ACCESS, "scope": SCOPE},
                 {"access_token": ACCESS, "refresh_token": REFRESH, "scope": "openid"}):
        http, _ = _token_http([httpx.Response(200, json=body)])
        with pytest.raises(ConsentError):
            exchange_and_store(code="c", client_id="cid", client_secret="csec", redirect_uri="http://127.0.0.1:5",
                               pkce=make_pkce(), refresh_token_ref="keychain://s/rt", http=http)
    assert memory_keyring.store == {}


def test_client_secrets_file_must_be_desktop_type(tmp_path):
    good = tmp_path / "c.json"
    good.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "csec"}}))
    assert load_client_secrets(good) == ("cid", "csec")
    web = tmp_path / "w.json"
    web.write_text(json.dumps({"web": {"client_id": "cid", "client_secret": "csec"}}))
    with pytest.raises(ConsentError, match="Desktop app"):
        load_client_secrets(web)


# ---------------------------------------------------------------- smoke test
def test_smoke_reads_campaign_ids_with_zero_writes():
    def handler(req):
        if req.url.path.endswith("listAccessibleCustomers"):
            return httpx.Response(200, json={"resourceNames": ["customers/1234567890", "customers/5550001111"]})
        assert json.loads(req.content)["query"] == "SELECT campaign.id FROM campaign"
        return httpx.Response(200, json=[{"results": [{"campaign": {"id": "222"}}, {"campaign": {"id": "111"}}]}])

    t = _ads_transport(handler)
    rep = run_smoke(_connector(t), t, customer_id="123-456-7890", login_customer_id=None)
    assert rep.passed and rep.write_calls == 0 and rep.target_accessible
    assert rep.campaign_ids == ["111", "222"] and len(rep.calls) == 2


def test_smoke_fails_cleanly_on_test_only_access():
    def handler(req):
        if req.url.path.endswith("listAccessibleCustomers"):
            return httpx.Response(200, json={"resourceNames": ["customers/1234567890"]})
        return httpx.Response(403, json={"error": {"details": [{"errors": [{"errorCode": {
            "authorizationError": "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION"}}]}]}})

    t = _ads_transport(handler)
    with pytest.raises(AccessLevelError, match="Explorer"):
        run_smoke(_connector(t), t, customer_id="1234567890", login_customer_id=None)


def test_token_endpoint_constant():
    assert TOKEN_URL == "https://oauth2.googleapis.com/token"


def test_gitignore_blocks_google_credential_files():
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for name in ("client_secret_123-abc.apps.googleusercontent.com.json", "credentials.json",
                 "my-service-account.json", "secrets/key.json", "key.p12"):
        r = subprocess.run(["git", "check-ignore", "-q", name], cwd=root, check=False)
        assert r.returncode == 0, f"{name} is not git-ignored"
