"""Build the configured connector. `live` is opt-in via ADS_MONITOR_ADS_CONNECTOR=live."""
from __future__ import annotations

from ads_monitor.config import Settings
from ads_monitor.connectors.base import ReadOnlyAdsConnector


def build_connector(settings: Settings) -> ReadOnlyAdsConnector:
    if settings.ads_connector == "mock":
        from ads_monitor.connectors.mock_google_ads import sample_connector
        return sample_connector()
    if settings.ads_connector != "live":
        raise RuntimeError(f"unknown ADS_MONITOR_ADS_CONNECTOR={settings.ads_connector!r} (mock|live)")
    if not settings.google_ads_api_version:
        raise RuntimeError("ADS_MONITOR_GOOGLE_ADS_API_VERSION must be pinned (e.g. v26) for the live connector")

    from ads_monitor.connectors.google_ads import GoogleAdsReadOnlyConnector
    from ads_monitor.connectors.live_transport import HttpxTransport
    from ads_monitor.connectors.oauth import RefreshingAccessToken
    from ads_monitor.secrets import get_secret

    s = settings
    token = RefreshingAccessToken(
        client_id=lambda: get_secret(s.google_ads_client_id_ref),
        client_secret=lambda: get_secret(s.google_ads_client_secret_ref),
        refresh_token=lambda: get_secret(s.google_ads_refresh_token_ref),
    )
    dev_ref = s.google_ads_developer_token_ref
    return GoogleAdsReadOnlyConnector(
        api_version=s.google_ads_api_version, access_token_provider=token, transport=HttpxTransport(),
        developer_token_provider=(lambda: get_secret(dev_ref)) if dev_ref else None)
