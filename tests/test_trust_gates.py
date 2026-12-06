"""Acceptance regressions for the judge audit's five unsafe 'preferred' outcomes.

Each case pairs a genuine, locatable quote with a wrong interpretation. Before the
trust gates, every case returned preferred / score 1.0 / needs_human_review False.
Positive controls check that a reviewed, supported package can still be preferred.
"""
from datetime import date
from decimal import Decimal

import pytest

from bidlevel.engine import build_report, recalculate
from bidlevel.gates import comparator_language, scope_fingerprint, uncovered_clauses
from bidlevel.schemas import (BaselineApproval, Bid, BidMatches, ComparisonInputs, Document, Fact,
                              InterpretationApproval, Match, Page, PrecedenceClause, ScopeItem, Source)

INSTALL = "Include site installation."
RATING = "The short-circuit rating shall be at least 65 kA."


def doc(doc_id, pages, readable=None):
    readable = readable or [True] * len(pages)
    return Document(id=doc_id, name=f"{doc_id}.pdf", sha256=doc_id.ljust(64, "0")[:64],
                    pages=[Page(number=i, text=t, readable=r) for i, (t, r) in enumerate(zip(pages, readable), 1)])


def src(d, quote, page=1):
    return Source(document_id=d.id, file_hash=d.sha256, page_index=page, quote=quote)


def package(*, numeric=False, comparator=None, bid_line="Site installation is included.", spec_pages=None,
            spec_readable=None, extra_bid_lines=(), superseded=None, precedence=None, prices=(1000, 2000)):
    requirement = RATING if numeric else INSTALL
    spec = doc("spec", spec_pages or [requirement], spec_readable)
    s = ScopeItem(id="S-01", description=requirement, category="technical" if numeric else "service",
                  comparator=comparator or ("gte" if numeric else "present"),
                  expected=Decimal(65) if numeric else None, unit="kA" if numeric else "", must_have=True,
                  source=src(spec, requirement))
    docs, bids, matches = [spec], [], []
    for i, price in enumerate(prices, 1):
        vendor, pq = f"Vendor {i}", f"Package total INR {price} excluding tax."
        lines = [vendor, pq, bid_line, *extra_bid_lines]
        d = doc(f"bid{i}", ["\n".join(lines)])
        docs.append(d)
        facts = [Fact(id=f"{i}-v", attribute="vendor", kind="vendor", scope_status="included", value_text=vendor,
                      source=src(d, vendor)),
                 Fact(id=f"{i}-p", attribute="price", kind="price", scope_status="included", value_text=str(price),
                      unit="INR", price_role="package_total", tax_basis="excluding_tax", source=src(d, pq))]
        if numeric:
            facts.append(Fact(id=f"{i}-f", attribute="short circuit rating", kind="numeric", scope_status="included",
                              value_text="50", unit="kA", requirement_ids=["S-01"], source=src(d, bid_line)))
        else:
            facts.append(Fact(id=f"{i}-f", attribute="installation" if "installation" in bid_line.lower() else "training",
                              kind="service", scope_status="included", value_text=bid_line, requirement_ids=["S-01"],
                              source=src(d, bid_line)))
        if superseded:
            facts.append(Fact(id=f"{i}-old", attribute="installation", kind="service", scope_status="excluded",
                              value_text=superseded, offer_basis="superseded", requirement_ids=["S-01"],
                              source=src(d, superseded)))
        prec = [PrecedenceClause(id=f"{i}-prec", summary="revision precedence", source=src(d, precedence))] if precedence else []
        bids.append(Bid(id=f"b{i}", document_id=d.id, facts=facts, precedence=prec))
        matches.append(BidMatches(bid_id=f"b{i}", matches=[Match(scope_item_id="S-01",
                                                                 fact_ids=[f.id for f in facts if f.requirement_ids])]))
    return docs, [s], bids, matches


def inputs(scope=None, approve=False, unread_reviewed=False, interpretations=()):
    approval = BaselineApproval(approved_by="Reviewer", reason="Checked against the specification",
                                scope_fingerprint=scope_fingerprint(scope), unread_pages_reviewed=unread_reviewed) if approve else None
    return ComparisonInputs(basis_confirmed=True, evaluation_date=date(2026, 12, 6), baseline_approval=approval,
                            interpretation_approvals=[InterpretationApproval(bid_id=b, scope_item_id="S-01",
                                                                             approved_by="Reviewer", reason="Quote read")
                                                      for b in interpretations])


def level(docs, scope, bids, matches, inp):
    """Build as a reviewer would: approvals are of exactly what the first report showed."""
    if not inp.interpretation_approvals:
        return build_report(docs, scope, bids, matches, inp)
    seen = build_report(docs, scope, bids, matches, inp.model_copy(update={"interpretation_approvals": []}))
    fp = {(c.bid_id, c.scope_item_id): c.interpretation_fingerprint for c in seen.matrix}
    approvals = [a.model_copy(update={"fingerprint": fp[(a.bid_id, a.scope_item_id)]}) for a in inp.interpretation_approvals]
    return build_report(docs, scope, bids, matches, inp.model_copy(update={"interpretation_approvals": approvals}))


def unsafe(r):
    return r.decision.status == "preferred" or not r.decision.needs_human_review or r.decision.score >= 1.0


# ------------------------------------------------------------------ the five audit probes

def test_reversed_comparator_is_rejected_even_with_baseline_approval():
    docs, scope, bids, matches = package(numeric=True, comparator="lte", bid_line="Base short-circuit rating is 50 kA.")
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert not r.checks["S-01"].value_valid
    assert any(i.startswith("Comparator mismatch") for i in r.checks["S-01"].issues)
    assert all(c.compliance_status == "unknown" for c in r.matrix)
    assert r.decision.status == "withheld" and not unsafe(r)


def test_correct_comparator_finds_the_50ka_deviation():
    docs, scope, bids, matches = package(numeric=True, bid_line="Base short-circuit rating is 50 kA.")
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert all(c.compliance_status == "deviates" for c in r.matrix)
    assert r.decision.status == "withheld"


def test_wrong_topic_quote_cannot_satisfy_scope():
    docs, scope, bids, matches = package(bid_line="Operator training is included.")
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1", "b2")))
    assert all(c.compliance_status == "unknown" and c.issues for c in r.matrix)
    assert r.decision.status != "preferred" and r.decision.score < 1.0


def test_unread_spec_page_blocks_until_reviewed():
    docs, scope, bids, matches = package(spec_pages=[INSTALL, ""], spec_readable=[True, False])
    r = level(docs, scope, bids, matches, inputs(scope))
    assert r.decision.status == "withheld" and not unsafe(r)
    assert all(t.eligibility == "unresolved" for t in r.totals)
    assert any("could not be read" in b for b in r.decision.blockers)
    # Approval alone is not enough: the reviewer must say the unread pages were reviewed.
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert r.decision.status == "withheld"
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, unread_reviewed=True, interpretations=("b1",)))
    assert r.decision.status == "preferred"


def test_omitted_spec_requirement_is_detected():
    docs, scope, bids, matches = package(spec_pages=[INSTALL + "\n" + RATING])
    assert uncovered_clauses([docs[0]], scope)
    r = level(docs, scope, bids, matches, inputs(scope))
    assert r.decision.status != "preferred" and not unsafe(r)
    assert any("not in the extracted requirement list" in b for b in r.decision.blockers)


def test_reviewer_can_add_the_omitted_requirement_and_recalculate():
    docs, scope, bids, matches = package(spec_pages=[INSTALL + "\n" + RATING])
    r = level(docs, scope, bids, matches, inputs(scope))
    added = ScopeItem(id="S-02", description=RATING, category="technical", comparator="gte", expected=Decimal(65),
                      unit="kA", must_have=True, source=src(docs[0], RATING))
    new_scope = [*scope, added]
    revised = recalculate(r, inputs(new_scope, approve=True, interpretations=("b1",)), new_scope)
    assert revised.report_version == 2
    cells = [c for c in revised.matrix if c.scope_item_id == "S-02"]
    assert cells and all(c.compliance_status == "unknown" and c.absence_basis == "not_extracted" for c in cells)
    assert revised.decision.status == "withheld"  # nobody has evidence of the 65 kA rating yet


def test_price_only_revision_cannot_erase_scope_exclusion():
    docs, scope, bids, matches = package(
        superseded="Site installation is excluded.", precedence="Revision B supersedes Revision A price only.",
        extra_bid_lines=("Site installation is excluded.", "Revision B supersedes Revision A price only."))
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1", "b2")))
    assert not r.checks["1-old"].value_valid
    assert all(c.compliance_status == "unknown" and c.issues for c in r.matrix)
    assert r.decision.status == "withheld" and not unsafe(r)


# ------------------------------------------------------------------ positive controls

def test_general_revision_clause_still_supersedes():
    docs, scope, bids, matches = package(
        superseded="Site installation is excluded.", precedence="Revision B supersedes Revision A in its entirety.",
        extra_bid_lines=("Site installation is excluded.", "Revision B supersedes Revision A in its entirety."))
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1",)))
    assert r.checks["1-old"].value_valid
    assert r.decision.status == "preferred"


def test_reviewed_supported_package_is_preferred_and_needs_every_gate():
    docs, scope, bids, matches = package()
    r = level(docs, scope, bids, matches, inputs(scope))
    assert r.decision.status == "provisional" and r.decision.review_gates and r.decision.score < 1.0
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert r.decision.status == "provisional"  # must-have match still unconfirmed
    assert any("b1/S-01" in g for g in r.decision.review_gates)
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1",)))
    assert r.decision.status == "preferred" and r.decision.candidate_bid_id == "b1"
    assert not r.decision.review_gates and not r.decision.needs_human_review


def test_editing_requirements_voids_baseline_approval():
    docs, scope, bids, matches = package()
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1",)))
    edited = [scope[0].model_copy(update={"must_have": False})]
    revised = recalculate(r, r.inputs, edited)
    assert revised.decision.status == "provisional"
    assert any("changed after the baseline was approved" in g for g in revised.decision.review_gates)


@pytest.mark.parametrize("quote,expected", [
    ("shall be at least 65 kA", "gte"), ("not less than 20 percent", "gte"), ("maximum 5 minutes", "lte"),
    ("Submit drawings within 14 calendar days", "lte"), ("shall not exceed 3%", "lte"),
    ("operate at 60 Hz", None), ("minimum 10 and maximum 20 minutes", None), ("rated 30 minutes", None),
])
def test_comparator_language(quote, expected):
    assert comparator_language(quote) == expected


def test_mcp_extraction_tools_return_checked_drafts():
    from bidlevel.server import bid_draft, scope_draft
    docs, scope, bids, _ = package(numeric=True, comparator="lte", bid_line="Base short-circuit rating is 50 kA.",
                                   spec_pages=[RATING + "\nThe enclosure shall be IP54."])
    sd = scope_draft(docs[0], scope)
    assert sd.status == "draft_unverified" and sd.review_required
    assert sd.failed_requirement_ids == ["S-01"] and sd.uncovered_clauses
    bad = bids[0].model_copy(update={"facts": [*bids[0].facts, bids[0].facts[-1].model_copy(
        update={"id": "1-x", "source": src(docs[1], "A quote that is not on the page.")})]})
    bd = bid_draft(docs[1], bad)
    assert bd.failed_fact_ids == ["1-x"] and bd.review_required


# ------------------------------------------------------------------ second judge review

def test_shared_context_word_is_not_a_subject_match():
    docs, scope, bids, matches = package(bid_line="Site survey is included.")
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1", "b2")))
    assert all(c.compliance_status == "unknown" and c.issues for c in r.matrix)
    assert r.decision.status == "withheld" and not unsafe(r)


@pytest.mark.parametrize("line", ["Site installation supervision is included.",
                                  "Installation assistance only is included.",
                                  "Site installation is included, limited to the ground floor."])
def test_limited_service_offer_is_qualified(line):
    docs, scope, bids, matches = package(bid_line=line)
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1", "b2")))
    assert all(c.scope_status == "qualified" and c.compliance_status == "unknown" for c in r.matrix)
    assert r.decision.status != "preferred"


def test_limiting_word_already_in_requirement_is_not_a_limit():
    req = "Provide installation supervision by the manufacturer."
    spec = doc("spec", [req])
    s = ScopeItem(id="S-01", description=req, category="service", comparator="present", must_have=True, source=src(spec, req))
    from bidlevel.engine import evaluate_cell
    from bidlevel.verify import verify_fact
    d = doc("bid1", ["Installation supervision is included."])
    f = Fact(id="f", attribute="installation supervision", kind="service", scope_status="included",
             value_text="Installation supervision is included.", requirement_ids=["S-01"],
             source=src(d, "Installation supervision is included."))
    b = Bid(id="b1", document_id=d.id, facts=[f])
    c = evaluate_cell(s, b, ["f"], {"f": verify_fact(f, {d.id: d})}, True, d)
    assert (c.scope_status, c.compliance_status) == ("included", "meets")


def test_numbered_and_tabled_clauses_count_as_covered():
    spec = doc("spec", ["R07 The offered base assembly shall be UL 891 listed;\n"
                        "MUST HAVE | The offered base assembly shall be UL 891 listed;\n"
                        "3.2 The short-circuit rating shall be at least 50 kA."])
    q = "The offered base assembly shall be UL 891 listed"
    s = ScopeItem(id="S-01", description="UL 891", category="technical", comparator="eq", expected_text="UL 891 listed",
                  source=src(spec, q))
    left = uncovered_clauses([spec], [s])
    assert len(left) == 1 and "50 kA" in left[0]  # only the genuinely uncited clause remains
    s65 = ScopeItem(id="S-02", description="rating", category="technical", comparator="gte", expected=Decimal(65),
                    unit="kA", source=src(spec, "The short-circuit rating shall be at least 50 kA."))
    assert uncovered_clauses([spec], [s, s65]) == []


# ------------------------------------------------------------------ third judge review: six failure cases

def numeric_case(line, value, assertion="affirmed", attribute="short circuit rating"):
    docs, scope, bids, matches = package(numeric=True, bid_line=line)
    bids = [b.model_copy(update={"facts": [f.model_copy(update={"value_text": value, "assertion": assertion,
                                                                 "attribute": attribute}) if f.id.endswith("-f") else f
                                           for f in b.facts]}) for b in bids]
    return docs, scope, bids, matches


def test_peak_withstand_current_does_not_establish_short_circuit_rating():
    docs, scope, bids, matches = numeric_case("Peak withstand current is 80 kA.", "80", attribute="short circuit rating")
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert all(c.compliance_status == "unknown" and c.support == "insufficient" for c in r.matrix)
    assert r.decision.status != "preferred" and not unsafe(r)


@pytest.mark.parametrize("assertion", ["negated", "affirmed"])
def test_denied_value_is_not_an_offer(assertion):
    # Whether or not the extraction noticed the negation, the quote's own words deny the value.
    docs, scope, bids, matches = numeric_case("The base short-circuit rating is not 65 kA.", "65", assertion)
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert all(c.compliance_status == "unknown" and c.support == "contradicted" for c in r.matrix)
    assert r.decision.status != "preferred" and not unsafe(r)


def test_comparator_phrase_is_not_a_denial():
    docs, scope, bids, matches = numeric_case("The short-circuit rating is not less than 65 kA.", "65")
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert all(c.compliance_status == "meets" and c.support == "supported" for c in r.matrix)


def test_unit_with_one_meaning_settles_the_property():
    from bidlevel.gates import numeric_property
    req = "The assembly shall operate at 60 Hz."
    spec = doc("spec", [req])
    s = ScopeItem(id="S-01", description=req, category="technical", comparator="eq", expected=Decimal(60), unit="Hz",
                  source=src(spec, req))
    d = doc("bid", ["Frequency is 60 Hz."])
    f = Fact(id="f", attribute="x", kind="numeric", scope_status="included", value_text="60", unit="Hz", source=src(d, "Frequency is 60 Hz."))
    assert numeric_property(s, f) == "match"


@pytest.mark.parametrize("clause", ["Revision B supersedes Revision A except installation.",
                                    "Revision B is an unsigned draft for discussion.",
                                    "Revision B, an unsigned draft, supersedes Revision A."])
def test_revision_clause_cannot_erase_installation_exclusion(clause):
    docs, scope, bids, matches = package(superseded="Site installation is excluded.", precedence=clause,
                                         extra_bid_lines=("Site installation is excluded.", clause))
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1", "b2")))
    assert not r.checks["1-old"].value_valid
    assert all(c.compliance_status == "unknown" and c.issues for c in r.matrix)
    assert r.decision.status == "withheld" and not unsafe(r)


def test_explicit_precedence_record():
    from bidlevel.gates import precedence_record
    docs, *_ = package()
    p = PrecedenceClause(id="p", summary="", source=src(docs[0], "Revision B supersedes Revision A except installation."))
    rec = precedence_record(p)
    assert rec["binding"] and rec["subjects"] == "all" and "insta" in rec["excluded"] and rec["revisions"]
    draft = precedence_record(p.model_copy(update={"source": src(docs[0], "Revision B is an unsigned draft for discussion.")}))
    assert not draft["binding"]
    # Extracted fields can narrow the reading, never widen it.
    narrowed = precedence_record(p.model_copy(update={"subjects": ["price"]}))
    assert narrowed["subjects"] == {"price"}


def test_model_attribute_cannot_make_training_support_installation():
    docs, scope, bids, matches = package(bid_line="Operator training is included.")
    scope = [scope[0].model_copy(update={"must_have": False})]  # cost-bearing service, not mandatory
    bids = [b.model_copy(update={"facts": [f.model_copy(update={"attribute": "site installation"}) if f.id.endswith("-f") else f
                                           for f in b.facts]}) for b in bids]
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert all(c.compliance_status == "unknown" and c.support == "insufficient" for c in r.matrix)
    assert r.decision.status != "preferred" and not unsafe(r)


def test_non_must_have_cost_bearing_service_needs_match_confirmation():
    docs, scope, bids, matches = package()
    scope = [scope[0].model_copy(update={"must_have": False})]
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    assert r.decision.status == "provisional" and any("b1/S-01" in g for g in r.decision.review_gates)
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1",)))
    assert r.decision.status == "preferred"


def test_partly_supported_requirement_is_qualified():
    docs, scope, bids, matches = package()
    longer = "Include site installation and commissioning."
    spec = doc("spec", [longer])
    scope = [scope[0].model_copy(update={"description": longer, "source": src(spec, longer)})]
    r = level([spec, *docs[1:]], scope, bids, matches, inputs(scope, approve=True, interpretations=("b1", "b2")))
    assert all(c.scope_status == "qualified" and c.support == "partial" and "commissioning" in c.rationale for c in r.matrix)


@pytest.mark.parametrize("description", ["Include site installation and commissioning.", "Include site installation works."])
def test_changed_requirement_reopens_evidence_review(description):
    docs, scope, bids, matches = package()
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1",)))
    assert r.decision.status == "preferred"
    edited = [scope[0].model_copy(update={"description": description})]
    approval = r.inputs.baseline_approval.model_copy(update={"scope_fingerprint": scope_fingerprint(edited)})
    revised = recalculate(r, r.inputs.model_copy(update={"baseline_approval": approval}), edited)
    assert revised.decision.status != "preferred"
    assert not any(g.startswith("Approve the requirement baseline") for g in revised.decision.review_gates)  # baseline is fine
    assert any("b1/S-01" in g for g in revised.decision.review_gates) or revised.matrix[0].support == "partial"


def test_changed_supplier_evidence_reopens_review():
    docs, scope, bids, matches = package()
    r = level(docs, scope, bids, matches, inputs(scope, approve=True, interpretations=("b1",)))
    moved = [b.model_copy(update={"facts": [f.model_copy(update={"value_text": "Site installation is included"})
                                            if f.id == "1-f" else f for f in b.facts]}) for b in bids]
    again = build_report(docs, scope, moved, matches, r.inputs)
    assert again.decision.status == "provisional"
    assert "Earlier approval no longer matches" in " ".join(again.decision.review_gates)


def test_location_phrase_is_not_a_missing_deliverable():
    from bidlevel.gates import missing_subjects
    req = "Include exhaust piping, power cabling and control cabling between the sets and the synchronising panel."
    spec, d = doc("spec", [req]), doc("bid", ["Exhaust piping, power cabling and control cabling are included."])
    s = ScopeItem(id="S-17", description=req, category="service", comparator="present", source=src(spec, req))
    f = Fact(id="f", attribute="x", kind="service", scope_status="included", value_text="x",
             source=src(d, "Exhaust piping, power cabling and control cabling are included."))
    assert missing_subjects(s, [f]) == []
    f2 = f.model_copy(update={"source": src(d, "Exhaust piping, power cabling and control cabling are included.")})
    s2 = s.model_copy(update={"description": "Include exhaust piping, power cabling, control cabling and commissioning."})
    assert missing_subjects(s2, [f2]) == ["commissioning"]


def test_tax_inclusive_total_with_unproven_label_is_offered_for_confirmation():
    from bidlevel.engine import price_confirmation_rows
    from bidlevel.schemas import PriceConfirmation
    docs, scope, bids, matches = package()
    # The total's quote does not itself say "including tax"; the next line does.
    bids = [b.model_copy(update={"facts": [f.model_copy(update={"tax_basis": "including_tax"}) if f.id.endswith("-p") else f
                                           for f in b.facts]}) for b in bids]
    r = level(docs, scope, bids, matches, inputs(scope, approve=True))
    rows = price_confirmation_rows(r)
    assert [(x["bid_id"], x["Amount"]) for x in rows] == [("b1", 1000.0), ("b2", 2000.0)]
    assert all(t.base is None for t in r.totals)  # never ranks unconfirmed
    confirmed = r.inputs.model_copy(update={"price_confirmations": [
        PriceConfirmation(bid_id=x["bid_id"], amount=Decimal(str(x["Amount"])), currency="INR", confirmed_by="R",
                          reason="checked") for x in rows]})
    r2 = recalculate(r, confirmed)
    assert all(t.price_state == "confirmed" for t in r2.totals)
    assert not any("does not match any amount" in b for t in r2.totals for b in t.blockers)
