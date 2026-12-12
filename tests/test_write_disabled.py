"""The MVP has no working write path to an ad platform."""
import uuid
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from ads_monitor.config import Settings
from ads_monitor.connectors.base import ReadOnlyAdsConnector
from ads_monitor.connectors.google_ads import GoogleAdsReadOnlyConnector, assert_read_only_path
from ads_monitor.errors import WriteDisabledError
from ads_monitor.sync import run_sync

READ_OPS = {"list_accessible_customers", "get_account", "list_campaigns", "fetch_campaign_daily_metrics"}


def test_write_flag_cannot_be_enabled():
    with pytest.raises(ValidationError, match="not allowed in the MVP"):
        Settings(write_enabled=True)


def test_connector_protocol_exposes_only_reads():
    public = {n for n in vars(ReadOnlyAdsConnector) if not n.startswith("_")}
    assert {n for n in public if callable(getattr(ReadOnlyAdsConnector, n))} == READ_OPS


@pytest.mark.parametrize("op", ["CampaignBudgetService.mutate", "CampaignService.mutate", "pause"])
def test_mock_mutate_always_refuses(connector, op):
    before = {k: dict(v.rows) for k, v in connector.accounts.items()}
    with pytest.raises(WriteDisabledError):
        connector.mutate(op, {"amount_micros": 1})
    assert {k: dict(v.rows) for k, v in connector.accounts.items()} == before
    assert connector.write_attempts == [op]


def test_real_connector_mutate_refuses():
    c = GoogleAdsReadOnlyConnector(api_version="v99", developer_token_provider=lambda: "x",
                                   access_token_provider=lambda: "y")
    with pytest.raises(WriteDisabledError):
        c.mutate("CampaignBudgetService.mutate")


@pytest.mark.parametrize("path", [
    "/v99/customers/1234567890/campaignBudgets:mutate",
    "/v99/customers/1234567890/googleAds:mutate",
    "/v99/customers/1234567890/campaigns:mutate",
    "/v99/customers/1234567890/googleAds:search:mutate",
    "/v99/customers/1234567890/offlineUserDataJobs:create",
])
def test_write_paths_are_not_in_allowlist(path):
    with pytest.raises(WriteDisabledError):
        assert_read_only_path(path)


def test_sync_issues_only_read_calls(engine, connector, tenant_a):
    run_sync(engine, connector, tenant_id=tenant_a["id"], account_id=tenant_a["accounts"]["kr"],
             date_from=date(2026, 11, 1), date_to=date(2026, 11, 7), idempotency_key="k",
             app_role="ads_monitor_app")
    assert {op for op, _ in connector.read_calls} <= READ_OPS
    assert connector.write_attempts == []


def test_execution_requests_table_rejects_inserts_even_for_owner(engine, tenant_a):
    with pytest.raises(DBAPIError, match="disabled in the MVP"):
        with engine.begin() as c:
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_a["id"])})
            c.execute(text(
                """INSERT INTO execution_requests (tenant_id, proposal_id, approval_id, approval_snapshot,
                       mode, idempotency_key, status)
                   VALUES (:t, :p, :a, '{}', 'dry_run', 'k', 'queued')"""),
                {"t": tenant_a["id"], "p": uuid.uuid4(), "a": uuid.uuid4()})
