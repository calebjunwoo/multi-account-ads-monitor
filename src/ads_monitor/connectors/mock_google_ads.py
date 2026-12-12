"""In-memory Google Ads stand-in. No network, no credentials.

Supports fault injection (429, auth expiry, 5xx) and restatement (changing a
past day's conversions) so sync behaviour can be tested deterministically.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from ads_monitor.connectors.base import (
    AccountInfo,
    CampaignDailyRow,
    CampaignInfo,
    RequestContext,
    refuse_write,
)
from ads_monitor.errors import ConnectorError


@dataclass
class MockAccount:
    info: AccountInfo
    campaigns: list[CampaignInfo] = field(default_factory=list)
    rows: dict[tuple[str, date], CampaignDailyRow] = field(default_factory=dict)
    managers: set[str] = field(default_factory=set)  # manager ids allowed as login-customer-id


class MockGoogleAdsConnector:
    source_name = "mock_google_ads"
    source_version = "mock-1"

    def __init__(self) -> None:
        self.accounts: dict[str, MockAccount] = {}
        self.read_calls: list[tuple[str, str]] = []
        self.write_attempts: list[str] = []
        self._faults: list[ConnectorError] = []

    # ---- fixture helpers -------------------------------------------------
    def add_account(self, info: AccountInfo, managers: Iterable[str] = ()) -> MockAccount:
        acct = MockAccount(info=info, managers=set(managers))
        self.accounts[info.customer_id] = acct
        return acct

    def add_campaign(self, customer_id: str, campaign: CampaignInfo) -> None:
        self.accounts[customer_id].campaigns.append(campaign)

    def put_row(self, row: CampaignDailyRow) -> None:
        self.accounts[row.customer_id].rows[(row.campaign_id, row.date)] = row

    def restate(self, customer_id: str, campaign_id: str, day: date, **changes) -> None:
        acct = self.accounts[customer_id]
        acct.rows[(campaign_id, day)] = replace(acct.rows[(campaign_id, day)], **changes)

    def fail_next(self, *errors: ConnectorError) -> None:
        self._faults.extend(errors)

    # ---- read API --------------------------------------------------------
    def _check(self, op: str, ctx: RequestContext | None = None) -> MockAccount | None:
        self.read_calls.append((op, ctx.customer_id if ctx else "-"))
        if self._faults:
            raise self._faults.pop(0)
        if ctx is None:
            return None
        acct = self.accounts.get(ctx.customer_id)
        if acct is None:
            raise ConnectorError(f"customer {ctx.customer_id} not accessible")
        if ctx.login_customer_id and ctx.login_customer_id not in acct.managers:
            raise ConnectorError(
                f"login-customer-id {ctx.login_customer_id} does not manage {ctx.customer_id}"
            )
        return acct

    def list_accessible_customers(self) -> list[str]:
        self._check("list_accessible_customers")
        return sorted(self.accounts)

    def get_account(self, ctx: RequestContext) -> AccountInfo:
        acct = self._check("get_account", ctx)
        assert acct
        return acct.info

    def list_campaigns(self, ctx: RequestContext) -> list[CampaignInfo]:
        acct = self._check("list_campaigns", ctx)
        assert acct
        return list(acct.campaigns)

    def fetch_campaign_daily_metrics(
        self, ctx: RequestContext, date_from: date, date_to: date
    ) -> list[CampaignDailyRow]:
        acct = self._check("fetch_campaign_daily_metrics", ctx)
        assert acct
        return [
            r
            for (_, d), r in sorted(acct.rows.items(), key=lambda kv: (kv[0][1], kv[0][0]))
            if date_from <= d <= date_to
        ]

    # ---- anything that would change the account --------------------------
    def mutate(self, operation: str, *_args, **_kwargs):
        self.write_attempts.append(operation)
        refuse_write(operation)


def sample_connector() -> MockGoogleAdsConnector:
    """4-tenant-agnostic demo data: one KRW/Seoul account, one USD/LA account."""
    c = MockGoogleAdsConnector()
    seoul = AccountInfo("1234567890", "Demo KR Store", "KRW", "Asia/Seoul")
    la = AccountInfo("9876543210", "Demo US Shop", "USD", "America/Los_Angeles")
    c.add_account(seoul, managers={"1112223333"})
    c.add_account(la)
    c.add_campaign(seoul.customer_id, CampaignInfo("111", "Search - Brand", "ENABLED", "SEARCH", 60_000_000_000))
    c.add_campaign(seoul.customer_id, CampaignInfo("112", "PMax - All", "ENABLED", "PERFORMANCE_MAX", 32_000_000_000))
    c.add_campaign(la.customer_id, CampaignInfo("211", "Search - Generic", "ENABLED", "SEARCH", 100_000_000))
    for day in range(1, 8):
        d = date(2026, 11, day)
        c.put_row(CampaignDailyRow(seoul.customer_id, "111", d, 52_000_000_000, 4000, 180,
                                   Decimal("12"), Decimal("1450000"), "KRW"))
        # PMax has zero conversions on 11-03 -> CPA must be null
        conv = Decimal("0") if day == 3 else Decimal("4.5")
        c.put_row(CampaignDailyRow(seoul.customer_id, "112", d, 31_500_000_000, 9000, 95,
                                   conv, Decimal("380000") if day != 3 else Decimal("0"), "KRW"))
        c.put_row(CampaignDailyRow(la.customer_id, "211", d, 84_250_000, 1500, 60,
                                   Decimal("3"), Decimal("240.50"), "USD"))
    return c
