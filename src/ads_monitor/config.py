"""Runtime configuration.

Secrets are never read into this object. Only *references* (e.g. `env://NAME`)
are stored; resolving them is the job of a secret provider at call time.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ADS_MONITOR_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg:///ads_monitor"
    # Schema the app works in (tests use an isolated schema).
    db_schema: str = "public"
    # Non-owner role the app switches to per transaction so PostgreSQL RLS applies.
    # Empty = no SET ROLE (only app-level tenant filters protect you).
    db_app_role: str = "ads_monitor_app"

    # DEV ONLY: trust X-Tenant-Id / X-User-Id headers as identity. Anyone who knows a
    # valid id pair can act as that user, so this must stay off outside localhost.
    # Real authentication (OIDC/session) is W5.
    dev_header_auth: bool = False

    # Explainer model: "fake" (deterministic, dev/tests) or "live" (placeholder; raises
    # until a provider and key are approved). Fake output is never allowed on live data.
    explainer_provider: str = "fake"
    llm_api_key_ref: str = "keychain://ads-monitor-llm/api-key"
    llm_model: str = ""

    # Which connector the API uses: "mock" (default) or "live" (read-only Google Ads REST).
    ads_connector: str = "mock"

    # Live connector (MCP-002). Values here are references, never secrets.
    google_ads_api_version: str = ""          # pin from release notes, e.g. v26
    google_ads_client_id_ref: str = "keychain://ads-monitor-google-ads/oauth-client-id"
    google_ads_client_secret_ref: str = "keychain://ads-monitor-google-ads/oauth-client-secret"
    google_ads_refresh_token_ref: str = "keychain://ads-monitor-google-ads/refresh-token"
    # OPTIONAL, legacy: developer tokens were sunset on 2026-09-09 and are ignored by the API
    # (future versions will reject them). Leave empty; only set if Google asks for it again.
    google_ads_developer_token_ref: str = ""

    # Hard safety switch. The MVP refuses to start if this is anything but false.
    write_enabled: bool = False

    # Conversions/conversion value get restated for past days; re-fetch this many days.
    conversion_lookback_days: int = 14

    @field_validator("write_enabled")
    @classmethod
    def _writes_must_stay_off(cls, v: bool) -> bool:
        if v:
            raise ValueError(
                "ADS_MONITOR_WRITE_ENABLED=true is not allowed in the MVP. "
                "Write paths require a separate approved P1 change."
            )
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
