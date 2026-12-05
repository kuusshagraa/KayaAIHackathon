from __future__ import annotations

from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

Money = Decimal
ScopeStatus = Literal["included", "excluded", "qualified", "not_mentioned"]
Compliance = Literal["meets", "deviates", "unknown", "not_applicable"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Page(Record):
    number: int = Field(ge=1)
    text: str
    readable: bool


class Document(Record):
    id: str
    name: str
    sha256: str
    pages: list[Page]
    issues: list[str] = Field(default_factory=list)


class Source(Record):
    document_id: str
    file_hash: str
    page_index: int = Field(ge=1)
    quote: str = Field(min_length=1)


class EvidenceCheck(Record):
    location: Literal["exact_normalized", "not_found", "unreadable"]
    value_valid: bool
    issues: list[str] = Field(default_factory=list)


class ScopeItem(Record):
    id: str
    description: str
    category: Literal["technical", "service", "commercial", "schedule"]
    comparator: Literal["gte", "lte", "eq", "present"]
    expected: Decimal | None = None
    unit: str = ""
    must_have: bool = False
    trigger: str = ""
    source: Source


class Fact(Record):
    id: str
    attribute: str
    kind: Literal["vendor", "price", "service", "numeric"]
    scope_status: Literal["included", "excluded", "qualified"]
    value_text: str
    unit: str = ""
    trigger: str = ""
    source: Source


class Bid(Record):
    id: str
    document_id: str
    facts: list[Fact]
    commercial_issues: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class Match(Record):
    scope_item_id: str
    fact_ids: list[str]


class BidMatches(Record):
    bid_id: str
    matches: list[Match]


class Cell(Record):
    scope_item_id: str
    bid_id: str
    scope_status: ScopeStatus
    compliance_status: Compliance
    evidence_ids: list[str]
    rationale: str
    issues: list[str] = Field(default_factory=list)
    human_reviewed: bool = False


class AdjustmentInput(Record):
    bid_id: str
    scope_item_id: str
    amount: Decimal = Field(ge=0)
    included_allowance: Decimal = Field(default=Decimal(0), ge=0)
    pricing_group: str
    reason: str = Field(min_length=3)


class Adjustment(Record):
    id: str
    bid_id: str
    scope_item_ids: list[str]
    pricing_group: str
    amount: Decimal
    included_allowance: Decimal
    net_delta: Decimal
    reason: str
    actor: str


class Override(Record):
    bid_id: str
    scope_item_id: str
    scope_status: ScopeStatus
    compliance_status: Compliance
    reason: str = Field(min_length=3)


class ComparisonInputs(Record):
    currency: Literal["INR", "USD", "EUR", "GBP"] = "INR"
    basis_confirmed: bool = False
    actor: str = Field(default="Local reviewer", min_length=1)
    adjustments: list[AdjustmentInput] = Field(default_factory=list)
    overrides: list[Override] = Field(default_factory=list)


class BidTotal(Record):
    bid_id: str
    vendor: str
    currency: str
    base: Decimal | None
    known_adjustments: Decimal
    known_subtotal: Decimal | None
    complete_adjusted_total: Decimal | None
    scenario_total: Decimal | None
    unpriced_gaps: list[str]
    eligible: bool
    blockers: list[str]


class Decision(Record):
    status: Literal["preferred", "provisional", "withheld"]
    candidate_bid_id: str | None
    reasons: list[str]
    blockers: list[str]
    score: float = Field(ge=0, le=1)
    score_calibration: Literal["uncalibrated"] = "uncalibrated"
    needs_human_review: bool


class AuditEvent(Record):
    timestamp: str
    actor: str
    action: str
    before: dict
    after: dict


class Report(Record):
    schema_version: str = "0.1"
    run_id: str
    report_version: int = 1
    mode: Literal["demo", "live"]
    project: str
    documents: list[Document]
    scope: list[ScopeItem]
    bids: list[Bid]
    matches: list[BidMatches]
    checks: dict[str, EvidenceCheck]
    matrix: list[Cell]
    adjustments: list[Adjustment]
    inputs: ComparisonInputs
    totals: list[BidTotal]
    decision: Decision
    clarifications: list[dict[str, str]]
    audit_events: list[AuditEvent] = Field(default_factory=list)
    run_stats: dict = Field(default_factory=dict)
