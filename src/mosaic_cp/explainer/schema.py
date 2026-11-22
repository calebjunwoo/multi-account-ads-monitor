"""Structured output contract for the AI explainer (W4)."""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

PROMPT_VERSION = "explainer-v1"


class Action(StrEnum):
    """What the operator should *look at*. None of these change an ad account."""

    REVIEW_ONLY = "REVIEW_ONLY"
    CHECK_TRACKING = "CHECK_TRACKING"      # conversion tag / attribution setup
    CHECK_BUDGET = "CHECK_BUDGET"
    CHECK_BIDS = "CHECK_BIDS"
    WAIT_FOR_DATA = "WAIT_FOR_DATA"        # held: not enough / not mature / stale data
    NO_ACTION = "NO_ACTION"                # rule did not fire


class Confidence(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: str = Field(alias="from", pattern=r"^\d{4}-\d{2}-\d{2}$")
    to: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class Fact(BaseModel):
    """`metric` is a path into evidence.values (e.g. "ratio", "current.cost_micros",
    "days[2].utilization") and `value` must be exactly the value found there. The statement
    may only use numbers derived from that one value; the server renders its own text."""

    model_config = ConfigDict(extra="forbid")
    metric: str = Field(min_length=1, max_length=80, pattern=r"^[a-z_]+(\[\d+\])?(\.[a-z_]+(\[\d+\])?)*$")
    value: str = Field(min_length=1, max_length=40)
    statement: str = Field(min_length=1, max_length=400)
    source_row_ids: list[str] = Field(min_length=1, max_length=200)


class Explanation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    anomaly_id: str
    account_id: str
    signal: str
    window: Window
    facts: list[Fact] = Field(max_length=10)
    hypotheses: list[str] = Field(max_length=5)
    recommended_action: Action
    confidence: Confidence
    limitations: list[str] = Field(max_length=10)


def json_schema() -> dict:
    return Explanation.model_json_schema(by_alias=True)
