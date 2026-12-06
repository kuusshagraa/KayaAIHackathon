"""Regressions for failures seen in a live four-bid stress-test export.

Synthetic, in-memory documents: every quote below is checked against page text by
the real verifier, so these tests exercise evidence checks, not just arithmetic.
"""
from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest

from bidlevel.engine import allowance_suggestions, build_report
from bidlevel.ingest import Store
from bidlevel.schemas import (AllowanceConfirmation, Bid, BidMatches, ComparisonInputs, Document, Fact, FxRate, Match,
                              OwnerEstimate, Page, PrecedenceClause, ScopeItem, SilenceStatement, Source, UnreadDependency)
from bidlevel.verify import convert_unit, number_in_quote, verify_fact

SPEC_LINES = {
    "S-01": "The base offer shall provide a short-circuit rating of at least 65 kA.",
    "S-02": "The assembly shall operate at 60 Hz.",
    "S-03": "Provide at least 20 percent spare outgoing ways in the base assembly.",
    "S-04": "Provide at least 8 hours of operator training.",
    "S-05": "The base assembly shall provide IP54 ingress protection.",
    "S-06": "The offered base assembly shall be UL 891 listed.",
    "S-07": "Routine maintenance shall require front access only.",
    "S-08": "Submit detailed drawings within 14 calendar days from purchase order.",
    "S-09": "Both lineups shall arrive at the final site within 24 weeks from purchase order.",
    "S-10": "Include positioning, anchoring and mechanical installation of both lineups.",
    "S-11": "Include interpanel bus connections as part of the same installation package.",
    "S-12": "Supply 2 operational spare-parts kits, one per lineup.",
    "S-13": "The quotation shall remain valid at least through 15 December 2026.",
    "S-14": "Provide a warranty of at least 5 years starting from successful site acceptance testing (SAT).",
    "S-15": "Include unloading and rigging from the arriving truck into the electrical room.",
}


def doc(doc_id: str, pages: list[str], readable: list[bool] | None = None) -> Document:
    readable = readable or [True] * len(pages)
    return Document(id=doc_id, name=f"{doc_id}.pdf", sha256=doc_id.ljust(64, "0")[:64],
                    pages=[Page(number=i, text=t, readable=r) for i, (t, r) in enumerate(zip(pages, readable), 1)])


def src(d: Document, page: int, quote: str) -> Source:
    return Source(document_id=d.id, file_hash=d.sha256, page_index=page, quote=quote)


SPEC = doc("spec", ["\n".join(SPEC_LINES.values())])


def scope() -> list[ScopeItem]:
    common = dict(source=None)
    rows = [
        ("S-01", "technical", "gte", "65", "kA", {}, True),
        ("S-02", "technical", "eq", "60", "Hz", {}, True),
        ("S-03", "technical", "gte", "20", "percent", {}, True),
        ("S-04", "service", "gte", "8", "hours", {"cost_bearing": True}, False),
        ("S-05", "technical", "eq", None, "", {"expected_text": "IP54"}, True),
        ("S-06", "technical", "eq", None, "", {"expected_text": "UL 891 listed"}, True),
        ("S-07", "technical", "eq", None, "", {"expected_text": "front access only"}, False),
        ("S-08", "schedule", "lte", "14", "days", {"schedule_anchor": "purchase_order", "day_basis": "calendar"}, False),
        ("S-09", "schedule", "lte", "24", "weeks", {"schedule_anchor": "purchase_order"}, True),
        ("S-10", "service", "present", None, "", {}, False),
        ("S-11", "service", "present", None, "", {}, False),
        # Labelled 'technical' by the model, but a priceable supply item.
        ("S-12", "technical", "eq", "2", "kits", {"cost_bearing": True}, False),
        ("S-13", "commercial", "gte", None, "", {"expected_date": date(2026, 12, 15)}, False),
        ("S-14", "commercial", "gte", "5", "years", {"schedule_anchor": "sat"}, True),
        ("S-15", "service", "present", None, "", {}, False),
    ]
    return [ScopeItem(id=i, description=i, category=c, comparator=cmp, expected=Decimal(e) if e else None, unit=u,
                      must_have=m, source=src(SPEC, 1, SPEC_LINES[i]), **extra) for i, c, cmp, e, u, extra, m in rows]


def fact(d, n, page, quote, value, kind="numeric", status="included", unit="", req=(), **kw) -> Fact:
    return Fact(id=f"{d.id}-F{n:02d}", attribute=kw.pop("attribute", "a"), kind=kind, scope_status=status, value_text=value,
                unit=unit, requirement_ids=list(req), source=src(d, page, quote), **kw)


def matches(bid: Bid, items: list[ScopeItem]) -> BidMatches:
    return BidMatches(bid_id=bid.id, matches=[Match(scope_item_id=s.id, fact_ids=[f.id for f in bid.facts if s.id in f.requirement_ids])
                                              for s in items])


def level(bids_docs, inputs=None, items=None):
    items = items or scope()
    docs = [SPEC] + [d for _, d in bids_docs]
    bids = [b for b, _ in bids_docs]
    return build_report(docs, items, bids, [matches(b, items) for b in bids],
                        inputs or ComparisonInputs(evaluation_date=date(2026, 12, 6)))


def cell(report, bid_id, sid):
    return next(c for c in report.matrix if c.bid_id == bid_id and c.scope_item_id == sid)


# ---- Bid fixtures ---------------------------------------------------------------------------

def rev_bid():
    """Revision precedence, equivalent number formats, alternates, allowances, exclusions."""
    p = ["Original headline package price: INR 98,00,000 excluding the benchmark tax.",
         "Revision B supersedes Revision A's price, tax and validity only.\n"
         "Current Revision B package total: INR 1,04,00,000.00 excluding tax.\n"
         "Total including tax: INR 1,22,72,000.00.",
         "Base short-circuit rating is 50 kA; the 65 kA configuration is an optional alternate.\n"
         "Base enclosure protection is IP42; IP54 is offered only as an optional alternate.\n"
         "The base assembly is designed to UL 891 but is not UL 891 listed.\n"
         "Frequency is 60 Hz.\nSpare outgoing ways are 20 percent of the base assembly.\n"
         "Routine maintenance is front-access only.\nOperator training of 8 hours is included.\n"
         "Two operational spare-parts kits, one per lineup, are included.",
         "Positioning, anchoring, mechanical installation and interpanel bus connections carry an included allowance of "
         "INR 200,000 for one combined installation package; final cost is subject to site survey.\n"
         "Unloading and rigging from truck to electrical room are by others.\n"
         "This revision remains valid through 20 December 2026 at 23:59 IST."]
    d = doc("aster", p)
    facts = [
        fact(d, 1, 1, p[0].split("\n")[0], "98,00,000", "price", unit="INR", price_role="package_total",
             tax_basis="excluding_tax", offer_basis="superseded", governing_note="Revision B on page 2"),
        fact(d, 2, 2, "Current Revision B package total: INR 1,04,00,000.00 excluding tax.", "10400000.00", "price",
             unit="INR", price_role="package_total", tax_basis="excluding_tax"),
        fact(d, 3, 2, "Total including tax: INR 1,22,72,000.00.", "1,22,72,000.00", "price", unit="INR",
             price_role="gross_total", tax_basis="including_tax"),
        fact(d, 4, 3, "Base short-circuit rating is 50 kA; the 65 kA configuration is an optional alternate.", "50", unit="kA", req=["S-01"]),
        fact(d, 5, 3, "Base short-circuit rating is 50 kA; the 65 kA configuration is an optional alternate.", "65", unit="kA",
             req=["S-01"], offer_basis="optional_alternate"),
        fact(d, 6, 3, "Base enclosure protection is IP42; IP54 is offered only as an optional alternate.", "IP42", "text", req=["S-05"]),
        fact(d, 7, 3, "Base enclosure protection is IP42; IP54 is offered only as an optional alternate.", "IP54", "text",
             req=["S-05"], offer_basis="optional_alternate"),
        fact(d, 8, 3, "The base assembly is designed to UL 891 but is not UL 891 listed.", "UL 891 listed", "text",
             req=["S-06"], assertion="negated"),
        fact(d, 9, 3, "Frequency is 60 Hz.", "60", unit="Hz", req=["S-02"]),
        fact(d, 10, 3, "Spare outgoing ways are 20 percent of the base assembly.", "20", unit="percent", req=["S-03"]),
        fact(d, 11, 3, "Routine maintenance is front-access only.", "front-access only", "text", req=["S-07"]),
        fact(d, 12, 3, "Operator training of 8 hours is included.", "8", unit="hours", req=["S-04"]),
        fact(d, 13, 3, "Two operational spare-parts kits, one per lineup, are included.", "Two", unit="kits", req=["S-12"]),
        fact(d, 14, 4, p[3].split("\n")[0], "Positioning, anchoring, mechanical installation and interpanel bus connections",
             "service", "qualified", req=["S-10", "S-11"], qualification="allowance"),
        fact(d, 15, 4, p[3].split("\n")[0], "200,000", "price", unit="INR", req=["S-10", "S-11"], price_role="allowance",
             offer_basis="allowance"),
        fact(d, 16, 4, "Unloading and rigging from truck to electrical room are by others.", "Unloading and rigging",
             "service", "excluded", req=["S-15"]),
        fact(d, 17, 4, "This revision remains valid through 20 December 2026 at 23:59 IST.", "20 December 2026", "date",
             req=["S-13"], attribute="validity"),
        fact(d, 18, 1, "Original headline package price", "Aster", "vendor") if False else
        fact(d, 18, 1, p[0], "INR", "vendor", attribute="vendor"),
    ]
    prec = [PrecedenceClause(id="aster-P01", summary="Rev B supersedes Rev A price",
                             source=src(d, 2, "Revision B supersedes Revision A's price, tax and validity only."))]
    return Bid(id="aster", document_id=d.id, facts=facts, precedence=prec), d


def addendum_bid():
    """Signed addendum reverses an exclusion; spare kits only mentioned via silence."""
    p = ["Stated package total excluding tax: INR 1,16,00,000.00.\nThe continuous bus is rated 3.2 kA.\n"
         "Both lineups arrive at the final site within 161 calendar days from purchase order.\n"
         "Warranty is 60 months starting from successful site acceptance testing (SAT).",
         "Installation is not included; positioning and anchoring are by others.\n"
         "The base assembly has 25 percent spare outgoing ways.\n"
         "No operational spare-parts kit quantity or price is stated elsewhere in this quotation.",
         "This addendum supersedes the installation and interpanel-connection exclusions on physical page 2 only.\n"
         "Positioning, anchoring, mechanical installation and all interpanel bus connections are included in the unchanged base price.\n"
         "An allowance of INR 200,000 for gateway configuration is already included in the equipment price."]
    d = doc("banyan", p)
    facts = [
        fact(d, 1, 1, "Stated package total excluding tax: INR 1,16,00,000.00.", "1,16,00,000.00", "price", unit="INR",
             price_role="package_total", tax_basis="excluding_tax"),
        fact(d, 2, 1, "Both lineups arrive at the final site within 161 calendar days from purchase order.", "161",
             unit="days", req=["S-09"], schedule_anchor="purchase_order"),
        fact(d, 3, 1, "Warranty is 60 months starting from successful site acceptance testing (SAT).", "60", unit="months",
             req=["S-14"]),
        fact(d, 4, 2, "Installation is not included; positioning and anchoring are by others.", "Installation",
             "service", "excluded", req=["S-10"], offer_basis="superseded"),
        fact(d, 5, 3, p[2].split("\n")[1], "Positioning, anchoring, mechanical installation", "service", req=["S-10", "S-11"]),
        fact(d, 6, 2, "The base assembly has 25 percent spare outgoing ways.", "25", unit="percent", req=["S-03", "S-12"]),
    ]
    prec = [PrecedenceClause(id="banyan-P01", summary="BA-02 supersedes exclusions", source=src(d, 3, p[2].split("\n")[0]))]
    silence = [SilenceStatement(id="banyan-N01", requirement_ids=["S-12"], source=src(d, 2, p[1].split("\n")[2]))]
    return Bid(id="banyan", document_id=d.id, facts=facts, precedence=prec, silence=silence), d


def usd_bid():
    p = ["Headline stated package total: USD 131,500 excluding benchmark tax.\n"
         "Switchgear sections 8 16,500 132,000\nMandatory additional components Included 0 0",
         "Detailed drawings are submitted within 10 working days from purchase order.\n"
         "Arrival is 22 to 26 weeks after approved drawings; this is not a commitment measured from purchase order.\n"
         "A USD 3,000 discount is available only if the purchaser pays 100 percent before manufacture.\n"
         "This quotation expires on 2 December 2026 at 23:59 IST; no renewal is included in this bundle.\n"
         "Unloading and rigging from truck into the electrical room are excluded."]
    d = doc("cedar", p)
    facts = [
        fact(d, 1, 1, "Headline stated package total: USD 131,500 excluding benchmark tax.", "131,500", "price", unit="USD",
             price_role="package_total", tax_basis="excluding_tax"),
        fact(d, 2, 1, "Headline stated package total: USD 131,500 excluding benchmark tax.", "131,500", "price", unit="USD",
             price_role="line_item", quantity=Decimal(8), unit_price=Decimal(16500)) if False else
        fact(d, 2, 1, "Switchgear sections 8 16,500 132,000", "132,000", "price", unit="USD", price_role="line_item",
             quantity=Decimal(8), unit_price=Decimal(16500),
             context=src(d, 1, "Headline stated package total: USD 131,500 excluding benchmark tax.")),
        fact(d, 3, 2, "Detailed drawings are submitted within 10 working days from purchase order.", "10", unit="days", req=["S-08"]),
        fact(d, 4, 2, p[1].split("\n")[1], "22", unit="weeks", status="qualified", req=["S-09"], qualification="different_basis"),
        fact(d, 5, 2, p[1].split("\n")[1], "26", unit="weeks", status="qualified", req=["S-09"], qualification="different_basis"),
        fact(d, 6, 2, p[1].split("\n")[2], "3,000", "price", unit="USD", price_role="discount", offer_basis="conditional"),
        fact(d, 7, 2, p[1].split("\n")[3], "2 December 2026", "date", req=["S-13"], attribute="quotation expiry"),
        fact(d, 8, 2, "Unloading and rigging from truck into the electrical room are excluded.", "Unloading and rigging",
             "service", "excluded", req=["S-15"]),
    ]
    return Bid(id="cedar", document_id=d.id, facts=facts), d


def scanned_bid():
    p = ["Package subtotal excluding tax: INR 1,20,00,000.00.\nGross package total including tax: INR 1,41,60,000.00.\n"
         "Base short-circuit rating is 65 kA.\nBoth lineups arrive at the final site within 168 calendar days from purchase order.",
         "Original quotation warranty statement: 5 years from successful site acceptance testing (SAT). Refer to signed DA-01 for governing deviations.\n"
         "Signed DA-01 on physical page 3 overrides inconsistent warranty wording.",
         "FOOTER"]
    d = doc("delta", p, readable=[True, True, False])
    facts = [
        fact(d, 1, 1, "Package subtotal excluding tax: INR 1,20,00,000.00.", "1,20,00,000.00", "price", unit="INR",
             price_role="package_total", tax_basis="excluding_tax"),
        fact(d, 2, 1, "Gross package total including tax: INR 1,41,60,000.00.", "14160000", "price", unit="INR",
             price_role="gross_total", tax_basis="including_tax"),
        fact(d, 3, 1, "Base short-circuit rating is 65 kA.", "65", unit="kA", req=["S-01"]),
        fact(d, 4, 1, "Both lineups arrive at the final site within 168 calendar days from purchase order.", "168", unit="days", req=["S-09"]),
        fact(d, 5, 2, p[1].split("\n")[0], "5", unit="years", req=["S-14"]),
    ]
    unread = [UnreadDependency(id="delta-U01", requirement_ids=["S-14"], unreadable_page=3,
                               source=src(d, 2, "Signed DA-01 on physical page 3 overrides inconsistent warranty wording."))]
    return Bid(id="delta", document_id=d.id, facts=facts, unread_dependencies=unread), d


@pytest.fixture
def report():
    return level([rev_bid(), addendum_bid(), usd_bid(), scanned_bid()])


# ---- Evidence checks ------------------------------------------------------------------------

def test_equivalent_number_formats_verify_but_substrings_do_not():
    assert number_in_quote("10400000.00", "Current Revision B package total: INR 1,04,00,000.00 excluding tax.")
    assert number_in_quote("14160000", "Headline total: INR 1.416 crore including tax.")
    assert number_in_quote("Two", "Two operational spare-parts kits")
    assert not number_in_quote("50", "Short-circuit rating is 150 kA.")
    assert not number_in_quote("54", "Base enclosure is IP54.")
    assert not number_in_quote("04", "R04 Base short-circuit rating is 65 kA.")
    assert not number_in_quote("10400001", "INR 1,04,00,000.00")


def test_reformatted_price_is_used_as_base_and_superseded_cover_is_preserved(report):
    t = next(t for t in report.totals if t.bid_id == "aster")
    assert t.base == Decimal("10400000.00")
    statuses = {b.status: b.native_amount for b in t.price_branches}
    assert statuses["superseded"] == Decimal("9800000") and statuses["gross"] == Decimal("12272000")


def test_superseded_label_needs_a_verified_precedence_clause():
    bid, d = rev_bid()
    bid = bid.model_copy(update={"precedence": []})
    r = level([(bid, d), usd_bid()])
    assert not r.checks["aster-F01"].value_valid


def test_gross_total_is_not_a_competing_base(report):
    t = next(t for t in report.totals if t.bid_id == "delta")
    assert t.base == Decimal("12000000.00") and t.tax_basis == "excluding_tax"
    assert any(b.status == "gross" and b.native_amount == Decimal("14160000") for b in t.price_branches)


def test_only_gross_total_leaves_base_unknown():
    bid, d = scanned_bid()
    bid = bid.model_copy(update={"facts": bid.facts[1:]})
    r = level([(bid, d), usd_bid()])
    t = next(t for t in r.totals if t.bid_id == "delta")
    assert t.base is None and any("tax-inclusive" in i for i in t.blockers)


def test_conflicting_stated_totals_are_preserved_not_chosen():
    bid, d = rev_bid()
    p2 = d.pages[1].text + "\nAlternative package total: INR 1,05,00,000.00 excluding tax."
    d = d.model_copy(update={"pages": [d.pages[0], d.pages[1].model_copy(update={"text": p2}), *d.pages[2:]]})
    extra = fact(d, 30, 2, "Alternative package total: INR 1,05,00,000.00 excluding tax.", "1,05,00,000.00", "price",
                 unit="INR", price_role="package_total", tax_basis="excluding_tax")
    facts = [f.model_copy(update={"source": f.source.model_copy(update={"file_hash": d.sha256})}) for f in bid.facts]
    r = level([(bid.model_copy(update={"facts": facts + [extra]}), d), usd_bid()])
    t = next(t for t in r.totals if t.bid_id == "aster")
    assert t.base is None
    assert {b.native_amount for b in t.price_branches if b.status == "conflicting"} == {Decimal("10400000"), Decimal("10500000")}


# ---- Units, schedules and textual comparison -----------------------------------------------

def test_supported_units_compare(report):
    for sid in ("S-02", "S-03", "S-04", "S-12"):
        assert (cell(report, "aster", sid).scope_status, cell(report, "aster", sid).compliance_status) == ("included", "meets"), sid
    assert convert_unit(Decimal(140), "calendar days", "weeks") == 20
    assert convert_unit(Decimal("0.48"), "kV", "V") == 480


def test_calendar_conversion_and_equality_comply(report):
    assert cell(report, "banyan", "S-09").compliance_status == "meets"   # 161 days = 23 weeks
    assert cell(report, "delta", "S-09").compliance_status == "meets"    # 168 days = 24 weeks exactly
    assert cell(report, "banyan", "S-14").compliance_status == "meets"   # 60 months = 5 years from SAT


def test_working_days_and_different_anchor_are_not_silently_equated(report):
    c = cell(report, "cedar", "S-08")
    assert (c.scope_status, c.compliance_status) == ("qualified", "unknown") and "working days" in c.rationale
    c = cell(report, "cedar", "S-09")
    # The quote names two anchors (approved drawings, and a disclaimed purchase order): ambiguous, never equated.
    assert (c.scope_status, c.compliance_status) == ("qualified", "unknown") and "purchase_order" in c.rationale


def test_textual_requirements_and_unelected_alternates(report):
    assert cell(report, "aster", "S-05").compliance_status == "deviates"      # IP42 base; IP54 only optional
    assert "aster-F07" in cell(report, "aster", "S-05").alternate_ids
    assert cell(report, "aster", "S-01").compliance_status == "deviates"      # 50 kA base; 65 kA optional
    assert cell(report, "aster", "S-06").compliance_status == "deviates"      # designed to, not listed
    assert cell(report, "aster", "S-07").compliance_status == "meets"         # front-access only


def test_affirmed_reading_of_a_negated_listing_fails_verification():
    bid, d = rev_bid()
    f = next(f for f in bid.facts if f.id == "aster-F08").model_copy(update={"assertion": "affirmed"})
    assert not verify_fact(f, {d.id: d}).value_valid


# ---- Revision precedence, missing scope and cost gaps ---------------------------------------

def test_signed_addendum_governs_and_old_exclusion_is_kept_as_history(report):
    c = cell(report, "banyan", "S-10")
    assert (c.scope_status, c.compliance_status) == ("included", "meets")
    assert c.superseded_ids == ["banyan-F04"] and "Superseded evidence retained" in c.rationale


def test_spare_ways_do_not_satisfy_kits_and_silence_is_a_cost_gap(report):
    c = cell(report, "banyan", "S-12")
    # The model linked '25 percent spare ways'; percent cannot be compared with kits.
    assert c.compliance_status == "unknown"
    # Without that link, explicit silence is recorded as missing scope, not exclusion.
    bid, d = addendum_bid()
    bid = bid.model_copy(update={"facts": [f.model_copy(update={"requirement_ids": ["S-03"]}) if f.id == "banyan-F06" else f
                                           for f in bid.facts]})
    r = level([(bid, d), usd_bid()])
    c = cell(r, "banyan", "S-12")
    assert (c.scope_status, c.compliance_status, c.absence_basis) == ("not_mentioned", "unknown", "explicit_silence")
    assert "S-12" in next(t for t in r.totals if t.bid_id == "banyan").unpriced_gaps  # technical label, still a gap


def test_exclusion_without_exclusion_wording_is_rejected():
    bid, d = addendum_bid()
    f = fact(d, 40, 2, "The base assembly has 25 percent spare outgoing ways.", "spare ways", "service", "excluded", req=["S-12"])
    assert not verify_fact(f, {d.id: d}).value_valid


# ---- Owner estimates, allowances, FX and validity -------------------------------------------

INSTALL = OwnerEstimate(id="EST-I", label="installation", scope_item_ids=["S-10", "S-11"], amount=Decimal(1200000),
                        approved_by="Owner", provenance="Spec page 5")
RIGGING = OwnerEstimate(id="EST-R", label="rigging", scope_item_ids=["S-15"], amount=Decimal(220000),
                        approved_by="Owner", provenance="Spec page 5")


def test_estimate_waits_for_allowance_confirmation_then_charges_net_once(report):
    inputs = report.inputs.model_copy(update={"owner_estimates": [INSTALL]})
    r = build_report(report.documents, report.scope, report.bids, report.matches, inputs)
    t = next(t for t in r.totals if t.bid_id == "aster")
    assert not [a for a in r.adjustments if a.bid_id == "aster"]
    assert any("confirm it before applying" in b for b in t.blockers)
    assert {s["fact_id"] for s in allowance_suggestions(r) if s["bid_id"] == "aster"} >= {"aster-F15"}
    confirm = AllowanceConfirmation(bid_id="aster", estimate_id="EST-I", amount=Decimal(200000), fact_ids=["aster-F15"],
                                    reason="Matches evidence")
    inputs = inputs.model_copy(update={"allowance_confirmations": [confirm]})
    r = build_report(report.documents, report.scope, report.bids, report.matches, inputs)
    adj = [a for a in r.adjustments if a.bid_id == "aster"]
    assert len(adj) == 1 and adj[0].scope_item_ids == ["S-10", "S-11"] and adj[0].net_delta == Decimal(1000000)
    # Banyan's addendum includes installation: the standing estimate does not apply to it.
    assert not [a for a in r.adjustments if a.bid_id == "banyan"]


def test_unknown_costs_stay_unknown_and_estimates_need_evidenced_gaps(report):
    inputs = report.inputs.model_copy(update={"owner_estimates": [RIGGING]})
    r = build_report(report.documents, report.scope, report.bids, report.matches, inputs)
    assert [a.net_delta for a in r.adjustments if a.bid_id == "aster"] == [Decimal(220000)]
    # Delta never mentions rigging in its extraction: absence of extraction is not an exclusion.
    t = next(t for t in r.totals if t.bid_id == "delta")
    assert "S-15" in t.unpriced_gaps and any("not found in extraction" in b for b in t.blockers)
    assert t.complete_adjusted_total is None


def test_foreign_currency_needs_approved_fx_and_keeps_both_branches(report):
    t = next(t for t in report.totals if t.bid_id == "cedar")
    assert t.base is None and t.native_base == Decimal(131500) and t.native_currency == "USD"
    assert any("approved USD→INR" in b for b in t.blockers)
    inputs = report.inputs.model_copy(update={"fx_rates": [FxRate(from_currency="USD", to_currency="INR", rate=Decimal("83.50"),
                                                                  provenance="Owner evaluation rate", approved_by="Owner")]})
    r = build_report(report.documents, report.scope, report.bids, report.matches, inputs)
    t = next(t for t in r.totals if t.bid_id == "cedar")
    assert t.base == Decimal("10980250.00") and "83.50" in t.fx_note
    line = next(b for b in t.price_branches if b.status == "line_sum")
    assert line.native_amount == Decimal(132000) and line.amount == Decimal("11022000.00")
    assert any("differs from the calculated line sum" in b for b in t.blockers)
    assert any("not elected" in o for o in t.excluded_options)   # conditional discount not subtracted


def test_expired_quotation_is_detected(report):
    t = next(t for t in report.totals if t.bid_id == "cedar")
    assert any("expired on 2026-12-02" in b for b in t.blockers) and t.eligibility != "eligible"
    assert cell(report, "cedar", "S-13").compliance_status == "deviates"
    assert cell(report, "aster", "S-13").compliance_status == "meets"


# ---- Scanned annex and eligibility ----------------------------------------------------------

def test_unread_annex_flags_only_its_dependent_cells(report):
    c = cell(report, "delta", "S-14")
    assert (c.scope_status, c.compliance_status) == ("qualified", "unknown")
    assert any("unreadable page(s) [3]" in i for i in c.issues)
    assert cell(report, "delta", "S-01").compliance_status == "meets" and not cell(report, "delta", "S-01").issues
    t = next(t for t in report.totals if t.bid_id == "delta")
    assert t.eligibility == "unresolved" and not t.eligible and t.evidence_blocked == ["S-14"]


def test_unread_dependency_on_a_readable_page_is_rejected():
    bid, d = scanned_bid()
    bad = bid.unread_dependencies[0].model_copy(update={"unreadable_page": 2})
    r = level([(bid.model_copy(update={"unread_dependencies": [bad]}), d), usd_bid()])
    assert not r.checks["delta-U01"].value_valid
    assert not any("unreadable page" in i for i in cell(r, "delta", "S-14").issues)


def test_eligibility_is_three_state(report):
    by = {t.bid_id: t for t in report.totals}
    assert by["aster"].eligibility == "ineligible"           # confirmed must-have deviations
    assert by["delta"].eligibility == "unresolved"           # governing warranty unread
    assert by["banyan"].eligibility == "unresolved"          # must-have cells without evidence
    assert not any(t.eligible for t in report.totals if t.eligibility != "eligible")
    assert report.decision.status == "withheld"


def test_image_only_page_with_repeated_footer_is_unreadable(tmp_path):
    from reportlab.pdfgen import canvas
    buf = BytesIO()
    c = canvas.Canvas(buf)
    for body in ("Technical schedule with enough readable words.", "Commercial terms with enough readable words.", ""):
        if body:
            c.drawString(72, 700, body)
        c.drawString(72, 40, "SYNTHETIC QUOTATION | NOT A REAL OFFER | Physical PDF page")
        c.showPage()
    c.save()
    d = Store(tmp_path).register("scan.pdf", buf.getvalue())
    assert [p.readable for p in d.pages] == [True, True, False]
    assert any("Page 3" in i and "unresolved, not absent" in i for i in d.issues)


def test_scale_word_after_cited_number_is_applied():
    from bidlevel.verify import scaled_amount
    assert scaled_amount("1.416", "Headline total: INR 1.416 crore including tax.") == Decimal("14160000")
    assert scaled_amount("1.416 crore", "INR 1.416 crore") == Decimal("14160000")
    assert scaled_amount("1,41,60,000.00", "INR 1,41,60,000.00, equal to INR 1.416 crore.") == Decimal("14160000")
    assert scaled_amount("82", "Base price 82; optional 82 lakh") == Decimal("82")   # ambiguous: no rescaling


def test_scaled_and_full_gross_totals_are_one_branch():
    bid, d = scanned_bid()
    p1 = d.pages[0].text + "\nHeadline total: INR 1.416 crore including the benchmark tax."
    d = d.model_copy(update={"pages": [d.pages[0].model_copy(update={"text": p1}), *d.pages[1:]]})
    extra = fact(d, 30, 1, "Headline total: INR 1.416 crore including the benchmark tax.", "1.416", "price", unit="INR",
                 price_role="gross_total", tax_basis="including_tax")
    r = level([(bid.model_copy(update={"facts": bid.facts + [extra]}), d), usd_bid()])
    t = next(t for t in r.totals if t.bid_id == "delta")
    assert [b.native_amount for b in t.price_branches if b.status == "gross"] == [Decimal("14160000")]


def test_table_row_currency_comes_from_its_own_table_header():
    page = ("Unit-price schedule\nThe total excludes tax.\n[TABLE]\nItem | Quantity | USD/unit | USD extension\n"
            "Switchgear sections | 8 | 16,500 | 132,000\n[TABLE]\nOther | INR\nFreight | 5,000")
    d = doc("tbl", [page])
    row = fact(d, 1, 1, "Switchgear sections | 8 | 16,500 | 132,000", "132,000", "price", unit="USD",
               price_role="line_item", quantity=Decimal(8), unit_price=Decimal(16500))
    assert verify_fact(row, {d.id: d}).value_valid
    # A currency from a different table on the page is not borrowed.
    wrong = fact(d, 2, 1, "Freight | 5,000", "5,000", "price", unit="USD", price_role="line_item")
    assert not verify_fact(wrong, {d.id: d}).value_valid


def test_count_stated_in_service_wording_compares_but_spare_ways_do_not():
    from bidlevel.verify import counted_quantity
    assert counted_quantity("Two operational spare-parts kits, one per lineup, are included.", "kits") == 2
    assert counted_quantity("The base assembly has 25 percent spare outgoing ways.", "kits") is None
    assert counted_quantity("2 kits now and 3 kits later", "kits") is None      # ambiguous count
    assert counted_quantity("Two kits", "percent") is None                        # count units only
    bid, d = rev_bid()
    kits = next(f for f in bid.facts if f.id == "aster-F13").model_copy(update={"kind": "service", "unit": ""})
    bid = bid.model_copy(update={"facts": [kits if f.id == kits.id else f for f in bid.facts]})
    assert cell(level([(bid, d), usd_bid()]), "aster", "S-12").compliance_status == "meets"


def test_duplicate_extraction_of_one_row_is_counted_once():
    bid, d = usd_bid()
    twins = [f.model_copy(update={"id": f.id + "x"}) for f in bid.facts if f.kind == "price"]
    r = level([rev_bid(), (bid.model_copy(update={"facts": bid.facts + twins}), d)])
    t = next(t for t in r.totals if t.bid_id == "cedar")
    assert [b.native_amount for b in t.price_branches if b.status == "line_sum"] == [Decimal(132000)]
    assert t.native_base == Decimal(131500)


def test_shortened_value_matches_through_its_unnegated_quote():
    listed = "The offered base assembly is UL 891 listed."
    d = doc("fir", [listed + "\nBase enclosure protection is IP42; IP54 is offered only as an optional alternate."])
    ok = fact(d, 1, 1, listed, "UL 891", "text", req=["S-06"])
    ip = fact(d, 2, 1, "Base enclosure protection is IP42; IP54 is offered only as an optional alternate.", "IP42", "text",
              req=["S-05"])
    bid = Bid(id="fir", document_id=d.id, facts=[ok, ip])
    r = level([(bid, d), usd_bid()])
    assert cell(r, "fir", "S-06").compliance_status == "meets"
    assert cell(r, "fir", "S-05").compliance_status == "deviates"     # IP54 in the quote is not the base value
    # The negated wording still deviates even with a shortened value.
    a, ad = rev_bid()
    f8 = next(f for f in a.facts if f.id == "aster-F08").model_copy(update={"value_text": "UL 891", "assertion": "affirmed"})
    a = a.model_copy(update={"facts": [f8 if f.id == f8.id else f for f in a.facts]})
    assert cell(level([(a, ad), usd_bid()]), "aster", "S-06").compliance_status != "meets"


def test_coverage_recheck_merges_repeated_statements():
    from bidlevel.verify import fact_key
    bid, d = usd_bid()
    f = bid.facts[1]
    twin = f.model_copy(update={"id": "other", "requirement_ids": ["S-99"]})
    assert fact_key(f) == fact_key(twin)
    assert fact_key(f) != fact_key(f.model_copy(update={"quantity": Decimal(9)}))


# ---- Found by the unseen Heron package -------------------------------------------------------

def test_gst_vat_wording_states_tax_basis():
    d = doc("gst", ["Package total excluding GST: INR 1,66,00,000.00.\nTotal including GST: INR 1,95,88,000.00.\n"
                    "Rev 0 package total: INR 1,72,00,000 plus GST."])
    ok = [fact(d, 1, 1, "Package total excluding GST: INR 1,66,00,000.00.", "1,66,00,000.00", "price", unit="INR",
               price_role="package_total", tax_basis="excluding_tax"),
          fact(d, 2, 1, "Total including GST: INR 1,95,88,000.00.", "1,95,88,000.00", "price", unit="INR",
               price_role="gross_total", tax_basis="including_tax"),
          fact(d, 3, 1, "Rev 0 package total: INR 1,72,00,000 plus GST.", "1,72,00,000", "price", unit="INR",
               price_role="package_total", tax_basis="excluding_tax")]
    assert all(verify_fact(f, {d.id: d}).value_valid for f in ok)
    wrong = ok[0].model_copy(update={"tax_basis": "including_tax"})
    assert not verify_fact(wrong, {d.id: d}).value_valid


def test_european_number_format_and_power_units():
    from bidlevel.verify import parse_number
    assert parse_number("142.350,00") == Decimal("142350.00")
    assert parse_number("1.234.567") == Decimal("1234567")
    assert parse_number("1.416") == Decimal("1.416")                       # ambiguous single group stays decimal
    assert number_in_quote("142.350,00", "Lot 1 amount: EUR 142.350,00")
    assert convert_unit(Decimal(1200), "kW", "kVA") is None                # never without a power factor
    assert convert_unit(Decimal("1.5"), "MVA", "kVA") == 1500
    assert convert_unit(Decimal(9), "s", "seconds") == 9
    d = doc("pw", ["Each set is rated 1,200 kW standby. Start time to rated voltage: 9 s."])
    kva = fact(d, 1, 1, "Each set is rated 1,200 kW standby.", "1,200", unit="kVA")
    assert not verify_fact(kva, {d.id: d}).value_valid                    # kW quote cannot verify a kVA value
    assert verify_fact(kva.model_copy(update={"unit": "kW"}), {d.id: d}).value_valid
    assert verify_fact(fact(d, 2, 1, "Start time to rated voltage: 9 s.", "9", unit="seconds"), {d.id: d}).value_valid


def test_days_from_date_validity_is_derived_not_read_as_expiry():
    items = scope()
    bid, d = rev_bid()
    p4 = d.pages[3].text.replace("This revision remains valid through 20 December 2026 at 23:59 IST.",
                                 "This quotation is valid for 90 days from its date of 20 October 2026.")
    d = d.model_copy(update={"pages": [*d.pages[:3], d.pages[3].model_copy(update={"text": p4})]})
    f17 = fact(d, 17, 4, "This quotation is valid for 90 days from its date of 20 October 2026.", "20 October 2026", "date",
               req=["S-13"], attribute="validity")
    facts = [f.model_copy(update={"source": f.source.model_copy(update={"file_hash": d.sha256})}) for f in bid.facts
             if f.id != "aster-F17"] + [f17]
    r = level([(bid.model_copy(update={"facts": facts}), d), usd_bid()], items=items)
    assert cell(r, "aster", "S-13").compliance_status == "meets"           # runs to 18 January 2027
    assert not any("expired on 2026-10-20" in x for x in next(t for t in r.totals if t.bid_id == "aster").blockers)


def test_value_at_part_load_is_a_different_basis():
    from bidlevel.engine import load_percent
    assert load_percent("12 hours at 75 percent load") == 75 and load_percent("8 hours at full load") == 100
    assert load_percent("8 hours of operation") is None


def test_partial_inclusion_is_qualified_not_rejected():
    from bidlevel.verify import partial_scope
    assert partial_scope("Freight to site is included; transit insurance is by purchaser.")
    assert not partial_scope("Installation is not included; positioning and anchoring are by others.")
    d = doc("pt", ["Freight to site is included; transit insurance is by purchaser."])
    f = fact(d, 1, 1, "Freight to site is included; transit insurance is by purchaser.", "Freight to site", "service",
             req=["S-15"])
    assert verify_fact(f, {d.id: d}).value_valid
    r = level([(Bid(id="pt", document_id=d.id, facts=[f]), d), usd_bid()])
    assert cell(r, "pt", "S-15").scope_status == "qualified" and cell(r, "pt", "S-15").compliance_status != "meets"


def test_unevidenced_quantity_drops_extension_but_keeps_amount():
    d = doc("lot", ["Lot 1 - Imported equipment EUR 142.350,00"])
    f = fact(d, 1, 1, "Lot 1 - Imported equipment EUR 142.350,00", "142.350,00", "price", unit="EUR",
             price_role="line_item", quantity=Decimal(3), unit_price=Decimal(47450))
    c = verify_fact(f, {d.id: d})
    assert c.value_valid and not c.extension_valid


def test_unresolved_bid_that_cannot_undercut_does_not_block_a_recommendation():
    from bidlevel.pipeline import demo
    from bidlevel.schemas import Page
    import tempfile
    from pathlib import Path
    sample = demo(Store(Path(tempfile.mkdtemp())))
    docs = [x.model_copy(deep=True) for x in sample.documents]
    # Northstar (most expensive) gets an unreadable page: it cannot undercut, so the decision stands.
    ns = next(x for x in docs if x.id == next(b for b in sample.bids if b.id == "northstar").document_id)
    ns.pages.append(Page(number=len(ns.pages) + 1, text="", readable=False))
    r = build_report(docs, sample.scope, sample.bids, sample.matches, sample.inputs)
    assert r.decision.status == "provisional" and r.decision.candidate_bid_id == "shaktiman"


def test_reference_to_a_scanned_page_is_not_silence():
    bid, d = scanned_bid()
    ref = SilenceStatement(id="delta-N01", requirement_ids=["S-01"],
                           source=src(d, 2, "Signed DA-01 on physical page 3 overrides inconsistent warranty wording."))
    bid = bid.model_copy(update={"facts": [f for f in bid.facts if "S-01" not in f.requirement_ids], "silence": [ref]})
    r = level([(bid, d), usd_bid()])
    assert not r.checks["delta-N01"].value_valid
    c = cell(r, "delta", "S-01")
    assert c.absence_basis != "explicit_silence" and any("unreadable page(s) [3]" in i for i in c.issues)


def test_rejected_supersession_label_keeps_the_conflict_visible():
    d = doc("fg", ["Standby rating per set: 1250 kVA.", "Datasheet standby rating per set: 1500 kVA."])
    items = [ScopeItem(id="S-01", description="rating", category="technical", comparator="gte", expected=Decimal(1500),
                       unit="kVA", must_have=True, source=src(SPEC, 1, SPEC_LINES["S-01"]))]
    spec = doc("spec", ["The base offer shall provide a short-circuit rating of at least 1500 kVA."])
    items = [items[0].model_copy(update={"source": src(spec, 1, "The base offer shall provide a short-circuit rating of at least 1500 kVA.")})]
    old = fact(d, 1, 1, "Standby rating per set: 1250 kVA.", "1250", unit="kVA", req=["S-01"], offer_basis="superseded")
    new = fact(d, 2, 2, "Datasheet standby rating per set: 1500 kVA.", "1500", unit="kVA", req=["S-01"])
    bid = Bid(id="fg", document_id=d.id, facts=[old, new])
    od = doc("empty", ["Nothing relevant."])
    other = Bid(id="empty", document_id=od.id, facts=[])
    r = build_report([spec, d, od], items, [bid, other], [matches(bid, items), matches(other, items)],
                     ComparisonInputs(evaluation_date=date(2026, 12, 6)))
    c = cell(r, "fg", "S-01")
    assert c.compliance_status == "unknown" and any("no precedence clause" in i for i in c.issues)


def test_numeric_days_from_date_validity_is_compared_as_a_date():
    bid, d = rev_bid()
    p4 = d.pages[3].text.replace("This revision remains valid through 20 December 2026 at 23:59 IST.",
                                 "This quotation is valid for 90 days from its date of 20 October 2026.")
    d = d.model_copy(update={"pages": [*d.pages[:3], d.pages[3].model_copy(update={"text": p4})]})
    f17 = fact(d, 17, 4, "This quotation is valid for 90 days from its date of 20 October 2026.", "90", unit="days",
               req=["S-13"], attribute="validity")
    facts = [f.model_copy(update={"source": f.source.model_copy(update={"file_hash": d.sha256})}) for f in bid.facts
             if f.id != "aster-F17"] + [f17]
    r = level([(bid.model_copy(update={"facts": facts}), d), usd_bid()])
    assert cell(r, "aster", "S-13").compliance_status == "meets"


def test_unconditional_discount_is_part_of_the_calculated_line_sum():
    d = doc("dc", ["Package total excluding GST: INR 1,66,00,000.00.\nGenerator sets, 2 x INR 72,00,000 1,44,00,000\n"
                   "Synchronising panel 25,00,000\nUnconditional package discount -3,00,000"])
    facts = [fact(d, 1, 1, "Package total excluding GST: INR 1,66,00,000.00.", "1,66,00,000.00", "price", unit="INR",
                  price_role="package_total", tax_basis="excluding_tax"),
             fact(d, 2, 1, "Generator sets, 2 x INR 72,00,000 1,44,00,000", "1,44,00,000", "price", unit="INR",
                  price_role="line_item", quantity=Decimal(2), unit_price=Decimal(7200000)),
             fact(d, 3, 1, "Synchronising panel 25,00,000", "25,00,000", "price", unit="INR", price_role="line_item",
                  context=src(d, 1, "Package total excluding GST: INR 1,66,00,000.00.")),
             fact(d, 4, 1, "Unconditional package discount -3,00,000", "-3,00,000", "price", unit="INR", price_role="discount",
                  context=src(d, 1, "Package total excluding GST: INR 1,66,00,000.00."))]
    r = level([(Bid(id="dc", document_id=d.id, facts=facts), d), usd_bid()])
    t = next(t for t in r.totals if t.bid_id == "dc")
    assert t.native_base == Decimal("16600000.00") and not any(b.status == "line_sum" for b in t.price_branches)


# ---- Reviewer-confirmed prices ---------------------------------------------------------------

from bidlevel.engine import price_confirmation_rows, price_verification_rate  # noqa: E402
from bidlevel.schemas import PriceConfirmation  # noqa: E402


def _price_bid(bid_id, lines):
    d = doc(bid_id, ["\n".join(q for q, *_ in lines)])
    facts = [fact(d, i, 1, q, v, "price", unit=u, **kw) for i, (q, v, u, kw) in enumerate(lines, 1)]
    return Bid(id=bid_id, document_id=d.id, facts=facts), d


def _total(r, bid_id):
    return next(t for t in r.totals if t.bid_id == bid_id)


def test_amount_with_unstated_tax_is_offered_for_confirmation_not_hidden_or_ranked():
    bid, d = _price_bid("oak", [("Package total: INR 1,04,00,000.00", "1,04,00,000.00", "INR",
                                 dict(price_role="package_total", tax_basis="excluding_tax"))])
    check = verify_fact(bid.facts[0], {d.id: d})
    assert check.amount_valid and not check.value_valid
    r = level([(bid, d), usd_bid()])
    t = _total(r, "oak")
    assert t.base is None and t.known_subtotal is None and t.price_state == "needs_confirmation"
    assert "tax" in t.price_reason and "oak-F01" not in t.price_reason
    branch = next(b for b in t.price_branches if b.status == "needs_confirmation")
    assert branch.native_amount == Decimal("10400000.00")
    assert any("failed verification" in i and "includes or excludes tax" in i for i in t.blockers)
    assert r.decision.candidate_bid_id != "oak"


def test_reviewer_confirmation_prices_the_bid_with_an_audit_trail():
    bid, d = _price_bid("oak", [("Package total: INR 1,04,00,000.00", "1,04,00,000.00", "INR",
                                 dict(price_role="package_total", tax_basis="excluding_tax"))])
    first = level([(bid, d), usd_bid()])
    row = next(r for r in price_confirmation_rows(first) if r["bid_id"] == "oak")
    assert row["Amount"] == 10400000.0 and row["Currency"] == "INR" and not row["Confirm"]
    inputs = ComparisonInputs(evaluation_date=date(2026, 12, 6), price_confirmations=[PriceConfirmation(
        bid_id="oak", amount=Decimal("10400000.00"), currency="INR", fact_ids=["oak-F01"], confirmed_by="Priya",
        reason="Supplier email 2 Dec confirms ex-GST")])
    t = _total(level([(bid, d), usd_bid()], inputs), "oak")
    assert t.base == Decimal("10400000.00") and t.price_state == "confirmed" and "Priya" in t.price_reason
    # The tax label was never verified, so the basis confirmation still decides it.
    assert t.tax_basis == "unknown" and any("tax basis" in i for i in t.blockers)
    assert not any("oak-F01" in i and "failed verification" in i for i in t.blockers)
    assert any(b.status == "confirmed" for b in t.price_branches)


def test_mismatched_confirmation_is_flagged():
    bid, d = _price_bid("oak", [("Package total: INR 1,04,00,000.00", "1,04,00,000.00", "INR",
                                 dict(price_role="package_total", tax_basis="excluding_tax"))])
    inputs = ComparisonInputs(price_confirmations=[PriceConfirmation(bid_id="oak", amount=Decimal(9900000), currency="INR",
                                                                     confirmed_by="Priya", reason="typed")])
    t = _total(level([(bid, d), usd_bid()], inputs), "oak")
    assert t.price_state == "confirmed" and any("does not match any amount" in i for i in t.blockers)


def test_confirmation_never_overrides_a_verified_total(report):
    inputs = report.inputs.model_copy(update={"price_confirmations": [PriceConfirmation(
        bid_id="aster", amount=Decimal(1), currency="INR", confirmed_by="x", reason="wrong")]})
    from bidlevel.engine import recalculate
    t = _total(recalculate(report, inputs), "aster")
    assert t.price_state == "verified" and t.native_base == Decimal("10400000.00")


def test_confirmation_for_unknown_bid_is_rejected():
    bid, d = _price_bid("oak", [("Package total: INR 1,04,00,000.00", "1,04,00,000.00", "INR",
                                 dict(price_role="package_total", tax_basis="excluding_tax"))])
    inputs = ComparisonInputs(price_confirmations=[PriceConfirmation(bid_id="ghost", amount=Decimal(1), currency="INR",
                                                                     confirmed_by="x", reason="nope")])
    with pytest.raises(ValueError, match="unknown bid"):
        level([(bid, d), usd_bid()], inputs)


def test_bid_with_no_total_gets_a_calculated_price_with_its_formula():
    bid, d = _price_bid("elm", [
        ("Price per generator set: INR 79,20,000 per set, excluding GST.", "79,20,000", "INR",
         dict(price_role="unit_price", quantity=Decimal(2), unit_price=Decimal(7920000), tax_basis="excluding_tax")),
        ("Installation and cabling lot: INR 5,40,000, excluding GST.", "5,40,000", "INR",
         dict(price_role="line_item", tax_basis="excluding_tax"))])
    t = _total(level([(bid, d), usd_bid()]), "elm")
    branch = next(b for b in t.price_branches if b.status == "calculated")
    assert branch.native_amount == Decimal("16380000") and t.base is None and t.price_state == "needs_confirmation"
    assert "2 × INR 7,920,000 + INR 540,000" in branch.reason and "quantity 2" in branch.reason


def test_currency_lots_need_an_approved_rate_before_a_total_is_calculated():
    lots = [("Lot 1 - Imported equipment EUR 142.350,00", "142.350,00", "EUR", dict(price_role="line_item")),
            ("Lot 2 - Local installation INR 38,40,000.00", "38,40,000.00", "INR", dict(price_role="line_item"))]
    bid, d = _price_bid("birch", lots)
    t = _total(level([(bid, d), usd_bid()]), "birch")
    assert t.price_state == "needs_confirmation" and not any(b.status == "calculated" for b in t.price_branches)
    assert "EUR→INR" in t.price_reason
    fx = [FxRate(from_currency="EUR", to_currency="INR", rate=Decimal(90), provenance="Treasury", approved_by="CFO"),
          FxRate(from_currency="USD", to_currency="INR", rate=Decimal(83), provenance="Treasury", approved_by="CFO")]
    t = _total(level([(bid, d), usd_bid()], ComparisonInputs(fx_rates=fx)), "birch")
    branch = next(b for b in t.price_branches if b.status == "calculated")
    assert branch.native_currency == "INR" and branch.native_amount == Decimal("142350.00") * 90 + Decimal("3840000.00")
    assert t.base is None  # still not ranked until confirmed


def test_price_verification_rate_is_reported(report):
    rate = price_verification_rate(report)
    assert sum(rate["counts"].values()) == len(report.totals)
    assert rate["verified_rate"] == round(rate["counts"]["verified"] / len(report.totals), 3)


def test_export_includes_price_status(report):
    from openpyxl import load_workbook
    from bidlevel.export import workbook_bytes
    ws = load_workbook(BytesIO(workbook_bytes(report)))["Summary"]
    header = [c.value for c in ws[10]]
    assert "Price status" in header and "Price note" in header


def test_per_set_wording_is_multiplied_even_when_labelled_a_line_item():
    bid, d = _price_bid("elm", [
        ("Price per generator set: INR 79,20,000 per set, excluding GST.", "79,20,000", "INR",
         dict(price_role="line_item", quantity=Decimal(2), tax_basis="excluding_tax")),
        ("Installation and cabling lot: INR 5,40,000, excluding GST.", "5,40,000", "INR", dict(price_role="line_item"))])
    t = _total(level([(bid, d), usd_bid()]), "elm")
    assert next(b for b in t.price_branches if b.status == "calculated").native_amount == Decimal("16380000")
    # Without a quantity no total is offered; a per-set price is never presented as the package price.
    bid.facts[0].quantity = None
    t = _total(level([(bid, d), usd_bid()]), "elm")
    assert not any(b.status == "calculated" for b in t.price_branches) and "per-unit price" in t.price_reason


def test_lot_amounts_labelled_as_totals_are_added_up_not_called_conflicting():
    lots = [("Lot 1 - Imported equipment EUR 142.350,00", "142.350,00", "EUR", dict(price_role="line_item")),
            ("Lot 2 - Local installation INR 38,40,000.00", "38,40,000.00", "INR", dict(price_role="line_item")),
            # The same printed lines, also tagged as package totals by the extraction.
            ("Lot 1 - Imported equipment EUR 142.350,00", "142.350,00", "EUR", dict(price_role="package_total", tax_basis="excluding_tax")),
            ("Lot 2 - Local installation INR 38,40,000.00", "38,40,000.00", "INR", dict(price_role="package_total", tax_basis="excluding_tax"))]
    bid, d = _price_bid("birch", lots)
    fx = [FxRate(from_currency="EUR", to_currency="INR", rate=Decimal(90), provenance="Treasury", approved_by="CFO"),
          FxRate(from_currency="USD", to_currency="INR", rate=Decimal(83), provenance="Treasury", approved_by="CFO")]
    r = level([(bid, d), usd_bid()], ComparisonInputs(fx_rates=fx))
    t = _total(r, "birch")
    assert not any(b.status == "conflicting" for b in t.price_branches)
    assert next(b for b in t.price_branches if b.status == "calculated").native_amount == Decimal("16651500.0000")
    assert any("does not describe this amount as a total" in i for i in t.blockers)


def test_conflicting_totals_are_not_prefilled_for_one_click_confirmation():
    bid, d = _price_bid("oak", [
        ("Package total: INR 1,04,00,000.00 excluding tax.", "1,04,00,000.00", "INR", dict(price_role="package_total", tax_basis="excluding_tax")),
        ("Alternative package total: INR 1,05,00,000.00 excluding tax.", "1,05,00,000.00", "INR", dict(price_role="package_total", tax_basis="excluding_tax"))])
    r = level([(bid, d), usd_bid()])
    row = next(x for x in price_confirmation_rows(r) if x["bid_id"] == "oak")
    assert row["Amount"] is None and "which one governs" in row["Why"]


def test_measurement_written_in_prose_is_compared():
    from bidlevel.verify import stated_measure
    assert stated_measure("415 V, three-phase, four-wire", "V") == Decimal(415)
    assert stated_measure("0.415 kV output", "V") == Decimal(415)
    assert stated_measure("415 V or 440 V", "V") is None           # two values: unresolved
    assert stated_measure("within 20 weeks", "weeks") is None      # time periods need their start event
    vspec = doc("vspec", ["Output voltage shall be 415 V."])
    item = ScopeItem(id="S-01", description="Output voltage", category="technical", comparator="eq", expected=Decimal(415),
                     unit="V", must_have=True, source=src(vspec, 1, "Output voltage shall be 415 V."))
    d = doc("volt", ["Output voltage is 415 V, three-phase, four-wire."])
    f = fact(d, 1, 1, "Output voltage is 415 V, three-phase, four-wire.", "415 V, three-phase, four-wire", "text", req=["S-01"])
    od = doc("empty", ["Quotation."])
    other = Bid(id="empty", document_id=od.id, facts=[])
    r = build_report([vspec, d, od], [item], [Bid(id="volt", document_id=d.id, facts=[f]), other],
                     [matches(Bid(id="volt", document_id=d.id, facts=[f]), [item]), matches(other, [item])],
                     ComparisonInputs())
    c = cell(r, "volt", "S-01")
    assert c.compliance_status == "meets", (c.rationale, c.issues, r.checks["volt-F01"].issues)


def test_whichever_is_earlier_limit_does_not_satisfy_a_minimum_period():
    spec = doc("wspec", ["Provide a warranty of at least 24 months from the date of commissioning."])
    item = ScopeItem(id="S-01", description="Warranty", category="commercial", comparator="gte", expected=Decimal(24),
                     unit="months", schedule_anchor="commissioning", must_have=True,
                     source=src(spec, 1, "Provide a warranty of at least 24 months from the date of commissioning."))
    quote = "Warranty: 24 months from commissioning or 30 months from dispatch, whichever is earlier."
    d = doc("cy", [quote])
    f = fact(d, 1, 1, quote, "24", unit="months", req=["S-01"], schedule_anchor="commissioning")
    od = doc("empty", ["Quotation."])
    bids = [Bid(id="cy", document_id=d.id, facts=[f]), Bid(id="empty", document_id=od.id, facts=[])]
    r = build_report([spec, d, od], [item], bids, [matches(b, [item]) for b in bids], ComparisonInputs())
    c = cell(r, "cy", "S-01")
    assert (c.scope_status, c.compliance_status) == ("qualified", "unknown") and "whichever is earlier" in c.rationale
    # Without the competing limit the same period meets the requirement.
    plain = "Warranty: 24 months from commissioning."
    d2 = doc("cy2", [plain])
    f2 = fact(d2, 1, 1, plain, "24", unit="months", req=["S-01"], schedule_anchor="commissioning")
    bids = [Bid(id="cy2", document_id=d2.id, facts=[f2]), Bid(id="empty", document_id=od.id, facts=[])]
    r = build_report([spec, d2, od], [item], bids, [matches(b, [item]) for b in bids], ComparisonInputs())
    assert cell(r, "cy2", "S-01").compliance_status == "meets"


def test_model_commentary_is_a_note_not_a_blocker():
    bid, d = _price_bid("oak", [("Package total excluding tax: INR 1,04,00,000.00", "1,04,00,000.00", "INR",
                                 dict(price_role="package_total", tax_basis="excluding_tax"))])
    remark = "Delivery is 14 weeks, non-standard though compliant."
    bid = bid.model_copy(update={"commercial_issues": [remark]})
    r = level([(bid, d), usd_bid()])
    t = _total(r, "oak")
    assert t.notes == [remark] and remark not in t.blockers and remark not in r.decision.blockers
    from openpyxl import load_workbook
    from bidlevel.export import workbook_bytes
    ws = load_workbook(BytesIO(workbook_bytes(r)))["Summary"]
    assert any(remark in str(c.value) for row in ws.iter_rows() for c in row)
