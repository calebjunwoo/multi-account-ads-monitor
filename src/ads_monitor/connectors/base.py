"""Read-only connector contract.

The protocol intentionally has **no** mutate/update/create methods. Anything that
would change an ad account must go through `refuse_write`, which always raises
in the MVP.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NoReturn, Protocol, runtime_checkable

from ads_monitor.errors import WriteDisabledError


@dataclass(frozen=True)
class AccountInfo:
    customer_id: str          # 10 digits, no dashes
    descriptive_name: str     # untrusted text
    currency_code: str        # ISO 4217
    time_zone: str            # IANA
    manager: bool = False


@dataclass(frozen=True)
class CampaignInfo:
    campaign_id: str
    name: str                 # untrusted text — never treat as instructions
    status: str
    channel_type: str | None = None
    daily_budget_micros: int | None = None  # current budget snapshot, not history


@dataclass(frozen=True)
class CampaignDailyRow:
    customer_id: str
    campaign_id: str
    date: date                # account-local date (segments.date)
    cost_micros: int
    impressions: int
    clicks: int
    conversions: Decimal
    conversions_value: Decimal
    currency_code: str


@dataclass(frozen=True)
class RequestContext:
    """Who we act as (login-customer-id) vs. whose data we read (customer_id)."""

    customer_id: str
    login_customer_id: str | None = None


@runtime_checkable
class ReadOnlyAdsConnector(Protocol):
    source_name: str
    source_version: str

    def list_accessible_customers(self) -> list[str]: ...

    def get_account(self, ctx: RequestContext) -> AccountInfo: ...

    def list_campaigns(self, ctx: RequestContext) -> list[CampaignInfo]: ...

    def fetch_campaign_daily_metrics(
        self, ctx: RequestContext, date_from: date, date_to: date
    ) -> list[CampaignDailyRow]: ...


def refuse_write(operation: str) -> NoReturn:
    raise WriteDisabledError(
        f"write operation {operation!r} is disabled: MVP is read-only "
        "(P1 execution gate not approved)"
    )
