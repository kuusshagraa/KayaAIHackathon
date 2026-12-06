from decimal import Decimal
from io import BytesIO
import pytest
from openpyxl import load_workbook

from bidlevel.engine import build_report, recalculate
from bidlevel.export import workbook_bytes
from bidlevel.ingest import Store
from bidlevel.pipeline import demo
from bidlevel.schemas import AdjustmentInput, BidMatches, Match, Source
from bidlevel.verify import parse_number, verify_source, verify_fact


@pytest.fixture
def sample(tmp_path):
    return demo(Store(tmp_path))


def test_pricing_reversal_is_explicitly_conditional(sample):
    assert [t.known_subtotal for t in sample.totals]==[Decimal("9500000"),Decimal("9200000"),Decimal("9600000")]
    assert sample.decision.status=="provisional"
    assert sample.decision.candidate_bid_id=="shaktiman"
    assert sample.decision.needs_human_review
    assert not sample.totals[2].eligible
    assert sample.decision.score_calibration=="uncalibrated"
    assert sample.totals[1].complete_adjusted_total is None


def test_unpriced_gap_is_not_zero(sample):
    inputs=sample.inputs.model_copy(deep=True)
    inputs.adjustments=[a for a in inputs.adjustments if a.scope_item_id!="S-05"]
    revised=recalculate(sample,inputs)
    assert revised.totals[1].known_subtotal==Decimal("9000000")
    assert revised.totals[1].complete_adjusted_total is None
    assert revised.totals[1].unpriced_gaps==["S-05"]
    assert revised.decision.status=="withheld"
    assert revised.decision.candidate_bid_id is None
    assert revised.report_version==2
    assert len(revised.audit_events)==1


def test_allowance_replacement_uses_net_delta(sample):
    inputs=sample.inputs.model_copy(deep=True)
    a=inputs.adjustments[0]
    a.amount=Decimal("300000");a.included_allowance=Decimal("200000")
    r=recalculate(sample,inputs)
    assert r.adjustments[0].net_delta==Decimal("100000")
    assert r.totals[0].known_subtotal==Decimal("8600000")


def test_overlapping_economic_groups_not_double_charged(sample):
    inputs=sample.inputs.model_copy(deep=True)
    for a in inputs.adjustments[:2]:
        a.pricing_group="combined-install-and-test";a.amount=Decimal("1300000")
    r=recalculate(sample,inputs)
    assert len([a for a in r.adjustments if a.bid_id=="voltedge"])==1
    assert r.totals[0].known_subtotal==Decimal("9500000")
    inputs.adjustments[1].amount=Decimal("1400000")
    with pytest.raises(ValueError,match="inconsistent"):
        recalculate(sample,inputs)


def test_changed_negation_cannot_pass_quote_verification(sample):
    f=next(f for f in sample.bids[0].facts if f.scope_status=="excluded")
    altered=f.source.model_copy(update={"quote":"Installation, testing and commissioning included."})
    check=verify_source(altered,{d.id:d for d in sample.documents})
    assert check.location=="not_found"


def test_wrong_number_fails_even_with_real_quote(sample):
    f=sample.bids[0].facts[1].model_copy(update={"value_text":"85,00,000"})
    c=verify_fact(f,{d.id:d for d in sample.documents})
    assert c.location=="exact_normalized" and not c.value_valid


def test_real_exclusion_misclassified_as_inclusion_fails(sample):
    f=next(f for f in sample.bids[0].facts if f.scope_status=="excluded").model_copy(update={"scope_status":"included"})
    assert not verify_fact(f,{d.id:d for d in sample.documents}).value_valid


def test_included_offer_can_fail_numeric_requirement(sample):
    # The spec is validly updated to a stronger requirement in its source text.
    docs=[d.model_copy(deep=True) for d in sample.documents]
    scope=[s.model_copy(deep=True) for s in sample.scope]
    s=scope[0];s.expected=Decimal(70)
    s.source.quote=s.source.quote.replace("65","70")
    doc=next(d for d in docs if d.id==s.source.document_id)
    doc.pages[0].text=doc.pages[0].text.replace("65","70")
    r=build_report(docs,scope,sample.bids,sample.matches,sample.inputs)
    cell=r.matrix[0]
    assert cell.scope_status=="included" and cell.compliance_status=="deviates"
    assert r.decision.status=="withheld"
    assert not any(t.eligible for t in r.totals)


def test_invalid_or_cross_bid_matching_is_rejected(sample):
    matches=[m.model_copy(deep=True) for m in sample.matches]
    matches[0].matches[0].fact_ids=[sample.bids[1].facts[2].id]
    with pytest.raises(ValueError,match="cross-bid"):
        build_report(sample.documents,sample.scope,sample.bids,matches,sample.inputs)


def test_unmatched_failed_evidence_is_still_a_blocker(sample):
    bids=[b.model_copy(deep=True) for b in sample.bids]
    bids[0].facts[0].source.quote="Completely fabricated vendor"
    r=build_report(sample.documents,sample.scope,bids,sample.matches,sample.inputs)
    assert any("failed" in i for i in r.totals[0].blockers)
    assert r.decision.status!="preferred"


def test_unread_pages_prevent_clean_recommendation(sample):
    from bidlevel.schemas import Page
    docs=[d.model_copy(deep=True) for d in sample.documents]
    doc=next(d for d in docs if d.id==sample.bids[1].document_id)
    doc.pages.append(Page(number=len(doc.pages)+1,text="",readable=False))
    doc.issues.append(f"Page {len(doc.pages)} unreadable")
    r=build_report(docs,sample.scope,sample.bids,sample.matches,sample.inputs)
    assert r.decision.status=="withheld"
    shaktiman=next(t for t in r.totals if t.bid_id=="shaktiman")
    assert shaktiman.eligibility=="unresolved" and not shaktiman.eligible
    # Independently verified readable evidence is not blanket-downgraded.
    assert any(c.compliance_status=="meets" and not c.issues for c in r.matrix if c.bid_id=="shaktiman")


def test_excel_snapshot_has_same_version_and_literal_text(sample):
    r=sample.model_copy(deep=True)
    r.totals[0].vendor="=HYPERLINK(\"https://example.com\")"
    wb=load_workbook(BytesIO(workbook_bytes(r)))
    assert len(wb.sheetnames)==6
    assert wb["Summary"]["B4"].value==str(r.report_version)
    assert all(c.data_type!="f" for ws in wb for row in ws for c in row)
    assert wb["Summary"]["D11"].value=="9500000"


@pytest.mark.parametrize("count",[1,9])
def test_bid_count_limits(sample,count):
    with pytest.raises(ValueError,match="between 2 and 8"):
        build_report(sample.documents,sample.scope,[sample.bids[0]]*count,sample.matches,sample.inputs)


def test_eight_bid_matrix(sample):
    bids=[];matches=[]
    for i in range(8):
        b=sample.bids[2].model_copy(deep=True);old=b.id;b.id=f"bid-{i}"
        ids={f.id:f"{b.id}-{f.id}" for f in b.facts}
        for f in b.facts:f.id=ids[f.id]
        bids.append(b)
        m=sample.matches[2].model_copy(deep=True);m.bid_id=b.id
        for item in m.matches:item.fact_ids=[ids[f] for f in item.fact_ids]
        matches.append(m)
    inputs=sample.inputs.model_copy(update={"adjustments":[]})
    r=build_report(sample.documents,sample.scope,bids,matches,inputs)
    assert len(r.matrix)==48
    assert r.decision.status=="withheld"  # All eight fail the schedule must-have.


def test_corrupt_pdf_and_invalid_document_id(tmp_path):
    store=Store(tmp_path)
    with pytest.raises(ValueError):store.register("bad.pdf",b"not a pdf")
    with pytest.raises(ValueError):store.load("../../secret")


@pytest.mark.parametrize("raw,expected",[("82,00,000","8200000"),("82 lakh","8200000"),("0.82 crore","8200000"),("8.2 million","8200000")])
def test_money_normalization(raw,expected):
    assert parse_number(raw)==Decimal(expected)
