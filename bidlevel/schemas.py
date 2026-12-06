from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

Money = Decimal
ScopeStatus = Literal["included", "excluded", "qualified", "not_mentioned"]
Compliance = Literal["meets", "deviates", "unknown", "not_applicable"]
RequirementCategory = Literal["technical", "service", "commercial", "schedule"]
Comparator = Literal["gte", "lte", "eq", "present"]
# Shared enum: a fact kind is an evidence category, never a company name.
FactKind = Literal["vendor", "price", "service", "numeric", "text", "date"]
FactScopeStatus = Literal["included", "excluded", "qualified"]
# Which configuration a statement describes. Only base/allowance statements govern
# compliance; alternates are never elected automatically, superseded text is history.
OfferBasis = Literal["base", "optional_alternate", "allowance", "conditional", "superseded"]
Qualification = Literal["", "allowance", "partial_exclusion", "condition", "different_basis"]
Assertion = Literal["affirmed", "negated"]
ScheduleAnchor = Literal["", "purchase_order", "approved_drawings", "deposit", "dispatch", "delivery",
                         "sat", "fat", "commissioning", "other"]
DayBasis = Literal["", "calendar", "working"]
PriceRole = Literal["", "package_total", "gross_total", "line_item", "unit_price", "tax", "allowance",
                    "discount", "optional_alternate", "other"]
TaxBasis = Literal["unknown", "excluding_tax", "including_tax"]
Eligibility = Literal["eligible", "ineligible", "unresolved"]
AbsenceBasis = Literal["", "not_found_after_recheck", "explicit_silence", "not_extracted"]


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
    # Quantity / unit price are used for line arithmetic only when the quote states them.
    extension_valid: bool = True
    # Price facts only: the amount itself was found on its page with its currency, before the
    # label checks (tax basis, revision precedence). None for non-price facts.
    amount_valid: bool | None = None


class ScopeItem(Record):
    id: str
    description: str
    category: RequirementCategory
    comparator: Comparator
    expected: Decimal | None = None
    unit: str = ""
    must_have: bool = False
    trigger: str = ""
    # Structured non-numeric criteria. expected_text is the discriminating phrase
    # (e.g. "IP54", "UL 891 listed"); expected_date is a calendar deadline/minimum.
    expected_text: str = ""
    expected_date: date | None = None
    day_basis: DayBasis = ""
    schedule_anchor: ScheduleAnchor = ""
    # None = derive (service scope or presence requirement). A missing cost-bearing
    # deliverable can be priced; a failed rating or contract term cannot.
    cost_bearing: bool | None = None
    source: Source


class Fact(Record):
    id: str
    attribute: str
    kind: FactKind
    scope_status: FactScopeStatus
    value_text: str
    unit: str = ""
    trigger: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    offer_basis: OfferBasis = "base"
    qualification: Qualification = ""
    assertion: Assertion = "affirmed"
    schedule_anchor: ScheduleAnchor = ""
    price_role: PriceRole = ""
    tax_basis: TaxBasis = "unknown"
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    governing_note: str = ""
    source: Source
    # Optional table header/heading on the same page that states the unit,
    # currency or tax basis missing from a table-row quote. Verified separately.
    context: Source | None = None


class PrecedenceClause(Record):
    """A statement that one part of a bid supersedes another.

    The engine reads the replacing/replaced revisions, replaced subjects and exempted subjects
    from the quote itself; these optional extracted fields can only narrow that reading."""
    id: str
    summary: str
    source: Source
    replacing_revision: str = ""
    replaced_revision: str = ""
    subjects: list[str] = Field(default_factory=list)
    excluded_subjects: list[str] = Field(default_factory=list)


class UnreadDependency(Record):
    """Readable text saying an unreadable page governs certain requirements."""
    id: str
    requirement_ids: list[str]
    unreadable_page: int = Field(ge=1)
    source: Source


class SilenceStatement(Record):
    """Supplier text explicitly stating that no commitment is made."""
    id: str
    requirement_ids: list[str]
    source: Source


class Bid(Record):
    id: str
    document_id: str
    facts: list[Fact]
    commercial_issues: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    precedence: list[PrecedenceClause] = Field(default_factory=list)
    unread_dependencies: list[UnreadDependency] = Field(default_factory=list)
    silence: list[SilenceStatement] = Field(default_factory=list)
    # Requirement IDs a targeted second read still found no statement for.
    not_found_after_recheck: list[str] = Field(default_factory=list)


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
    absence_basis: AbsenceBasis = ""
    superseded_ids: list[str] = Field(default_factory=list)
    alternate_ids: list[str] = Field(default_factory=list)
    # How far the quoted evidence itself supports this cell's conclusion.
    support: Literal["supported", "contradicted", "partial", "insufficient"] = "insufficient"
    interpretation_fingerprint: str = ""


class AdjustmentInput(Record):
    bid_id: str
    scope_item_id: str
    amount: Decimal = Field(ge=0)
    included_allowance: Decimal = Field(default=Decimal(0), ge=0)
    pricing_group: str
    reason: str = Field(min_length=3)


class OwnerEstimate(Record):
    """An owner-approved replacement estimate mapped to generated requirement IDs.

    Applied once per bid across all listed requirements that are missing,
    excluded or qualified for that bid. Never created automatically."""
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    scope_item_ids: list[str] = Field(min_length=1)
    amount: Decimal = Field(ge=0)
    currency: str = "INR"
    approved_by: str = Field(min_length=1)
    provenance: str = Field(min_length=3)


class AllowanceConfirmation(Record):
    """Reviewer confirmation of an allowance already inside a bid's base price."""
    bid_id: str
    estimate_id: str
    amount: Decimal = Field(ge=0)
    fact_ids: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=3)


class PriceConfirmation(Record):
    """Reviewer confirmation of a bid's comparison price when no verified package total exists."""
    bid_id: str
    amount: Decimal = Field(gt=0)
    currency: Literal["INR", "USD", "EUR", "GBP"]
    fact_ids: list[str] = Field(default_factory=list)
    confirmed_by: str = Field(min_length=1)
    reason: str = Field(min_length=3)


class FxRate(Record):
    from_currency: Literal["INR", "USD", "EUR", "GBP"]
    to_currency: Literal["INR", "USD", "EUR", "GBP"]
    rate: Decimal = Field(gt=0)
    provenance: str = Field(min_length=3)
    approved_by: str = Field(min_length=1)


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


class BaselineApproval(Record):
    """A reviewer's sign-off that the typed requirement list matches the specification.

    Bound to a fingerprint of the exact requirement list: any later edit voids it."""
    approved_by: str = Field(min_length=1)
    reason: str = Field(min_length=3)
    scope_fingerprint: str = Field(min_length=8)
    # The reviewer read (or OCR'd) every unreadable specification page and the list covers it.
    unread_pages_reviewed: bool = False


class InterpretationApproval(Record):
    """A reviewer's confirmation that the linked evidence really supports a cell's conclusion.

    Bound to the cell's interpretation fingerprint (requirement content, supplier document hash,
    linked evidence and copied values, scope/compliance reading). Any change reopens review."""
    bid_id: str
    scope_item_id: str
    approved_by: str = Field(min_length=1)
    reason: str = Field(min_length=3)
    fingerprint: str = ""


class ComparisonInputs(Record):
    currency: Literal["INR", "USD", "EUR", "GBP"] = "INR"
    basis_confirmed: bool = False
    actor: str = Field(default="Local reviewer", min_length=1)
    adjustments: list[AdjustmentInput] = Field(default_factory=list)
    overrides: list[Override] = Field(default_factory=list)
    owner_estimates: list[OwnerEstimate] = Field(default_factory=list)
    allowance_confirmations: list[AllowanceConfirmation] = Field(default_factory=list)
    fx_rates: list[FxRate] = Field(default_factory=list)
    price_confirmations: list[PriceConfirmation] = Field(default_factory=list)
    evaluation_date: date | None = None
    baseline_approval: BaselineApproval | None = None
    interpretation_approvals: list[InterpretationApproval] = Field(default_factory=list)


class PriceBranch(Record):
    label: str
    status: Literal["current", "superseded", "conflicting", "gross", "line_sum", "unelected_option",
                    "needs_confirmation", "calculated", "confirmed"]
    native_amount: Decimal
    native_currency: str
    amount: Decimal | None
    subtotal: Decimal | None = None
    fact_ids: list[str]
    reason: str = ""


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
    # Kept for compatibility: True only for confirmed eligibility.
    eligible: bool
    blockers: list[str]
    eligibility: Eligibility = "unresolved"
    native_currency: str = ""
    native_base: Decimal | None = None
    fx_note: str = ""
    tax_basis: TaxBasis = "unknown"
    price_branches: list[PriceBranch] = Field(default_factory=list)
    excluded_options: list[str] = Field(default_factory=list)
    evidence_blocked: list[str] = Field(default_factory=list)
    # verified: a stated total passed every check; confirmed: a reviewer confirmed the price;
    # needs_confirmation: an amount was found but a label is unclear or the total had to be calculated.
    price_state: Literal["verified", "confirmed", "needs_confirmation", "missing"] = "missing"
    price_reason: str = ""
    # The extraction model's own commentary. Unverified, so shown for the reviewer but never a blocker:
    # anything that matters is checked deterministically from cited evidence.
    notes: list[str] = Field(default_factory=list)


class Decision(Record):
    status: Literal["preferred", "provisional", "withheld"]
    candidate_bid_id: str | None
    reasons: list[str]
    blockers: list[str]
    score: float = Field(ge=0, le=1)
    score_calibration: Literal["uncalibrated"] = "uncalibrated"
    needs_human_review: bool
    # Review gates still open. A non-empty list caps the outcome at provisional.
    review_gates: list[str] = Field(default_factory=list)
    scope_fingerprint: str = ""


class AuditEvent(Record):
    timestamp: str
    actor: str
    action: str
    before: dict
    after: dict


class Report(Record):
    schema_version: str = "0.3"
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
