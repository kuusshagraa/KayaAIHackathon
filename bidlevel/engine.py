from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from .schemas import (Adjustment, AuditEvent, Bid, BidMatches, BidTotal, Cell, ComparisonInputs,
                      Decision, Document, Report, ScopeItem)
from .verify import convert_unit, normalize, parse_number, usable, verify_fact, verify_source, unit_in_quote


def build_report(documents: list[Document], scope: list[ScopeItem], bids: list[Bid], matches: list[BidMatches],
                 inputs: ComparisonInputs, *, project="Bid comparison", mode="live", previous: Report | None = None,
                 stats: dict | None = None) -> Report:
    if not 2 <= len(bids) <= 8:
        raise ValueError("Provide between 2 and 8 bids.")
    if not scope:
        raise ValueError("The specification contains no extracted requirements.")
    docs = {d.id: d for d in documents}
    if len({b.id for b in bids}) != len(bids) or len({s.id for s in scope}) != len(scope):
        raise ValueError("Bid and scope IDs must be unique.")
    all_fact_ids = [f.id for b in bids for f in b.facts]
    if len(set(all_fact_ids)) != len(all_fact_ids):
        raise ValueError("Fact IDs must be unique across bids.")
    checks = {}
    scope_issues = []
    for s in scope:
        c = verify_source(s.source, docs, str(s.expected) if s.expected is not None else None)
        if s.expected is not None and not unit_in_quote(s.unit,s.source.quote):
            c.value_valid=False
            c.issues.append("Requirement unit is not present in its source quote.")
        checks[s.id] = c
        if not usable(c):
            scope_issues.append(f"{s.id}: requirement evidence/value needs review.")
        if s.comparator != "present" and s.expected is None:
            scope_issues.append(f"{s.id}: missing numeric requirement.")
    for b in bids:
        if b.document_id not in docs:
            raise ValueError("Bid refers to an unavailable registered document.")
        for f in b.facts:
            if f.source.document_id != b.document_id:
                raise ValueError("A bid fact cites a different bid document.")
            checks[f.id] = verify_fact(f, docs)
    match_map = {}
    for bm in matches:
        if bm.bid_id in match_map or bm.bid_id not in {b.id for b in bids}:
            raise ValueError("Duplicate or unknown bid matching record.")
        mm = {}
        bid = next(b for b in bids if b.id == bm.bid_id)
        fact_ids = {f.id for f in bid.facts}
        for m in bm.matches:
            if m.scope_item_id in mm or m.scope_item_id not in {s.id for s in scope} or not set(m.fact_ids) <= fact_ids:
                raise ValueError("Duplicate/unknown requirement or cross-bid evidence ID in matching.")
            mm[m.scope_item_id] = m.fact_ids
        if set(mm) != {s.id for s in scope}:
            raise ValueError("Matching must account for every requirement, including empty evidence lists.")
        match_map[bm.bid_id] = mm
    if set(match_map) != {b.id for b in bids}:
        raise ValueError("Every bid needs its own complete matching record.")
    matrix = []
    for b in bids:
        for s in scope:
            ids = match_map[b.id][s.id]
            facts = [f for f in b.facts if f.id in ids]
            issues = []
            if any(not usable(checks[f.id]) for f in facts):
                issues.append("Matched evidence failed a source/value check.")
            good = [f for f in facts if usable(checks[f.id])]
            kinds = {f.scope_status for f in good}
            status = "not_mentioned" if not good else (next(iter(kinds)) if len(kinds) == 1 else "qualified")
            compliance = "unknown"
            rationale = "No supporting statement found in the extracted pages."
            if len(kinds) > 1:
                issues.append("Conflicting inclusion/exclusion or qualification evidence.")
            elif status == "excluded":
                compliance, rationale = "deviates", "Supplier explicitly excludes this scope."
            elif status == "qualified":
                rationale = "Offer has a condition requiring review."
            elif status == "included" and s.comparator == "present":
                compliance, rationale = "meets", "Matched evidence states this scope is included."
            elif status == "included" and s.expected is not None:
                values = []
                for f in good:
                    try:
                        n = convert_unit(parse_number(f.value_text), f.unit, s.unit)
                    except ValueError:
                        n = None
                    if n is None:
                        issues.append("Offered value/unit cannot be compared safely.")
                    elif s.category == "schedule" and normalize(f.trigger) != normalize(s.trigger):
                        issues.append("Lead-time trigger differs or is unknown.")
                    else:
                        values.append(n)
                if values and len(set(values)) == 1 and not issues:
                    n = values[0]
                    ok = {"gte": n >= s.expected, "lte": n <= s.expected, "eq": n == s.expected}[s.comparator]
                    compliance = "meets" if ok else "deviates"
                    rationale = f"Offered {n} {s.unit}; required {s.comparator} {s.expected} {s.unit}."
                elif len(set(values)) > 1:
                    issues.append("Contradictory offered numeric values.")
            if docs[b.document_id].issues:
                issues.append("Document extraction coverage requires review.")
            if not usable(checks[s.id]):
                compliance = "unknown"
                issues.append("Specification evidence is unresolved.")
            if issues:
                compliance = "unknown"  # Fail closed on conflicting/invalid evidence.
            matrix.append(Cell(scope_item_id=s.id, bid_id=b.id, scope_status=status, compliance_status=compliance,
                               evidence_ids=ids, rationale=rationale, issues=list(dict.fromkeys(issues))))
    pairs = {(c.bid_id, c.scope_item_id): c for c in matrix}
    overridden = set()
    for o in inputs.overrides:
        key = (o.bid_id, o.scope_item_id)
        if key not in pairs or key in overridden:
            raise ValueError("Override references an unknown or duplicate cell.")
        overridden.add(key)
        cell = pairs[key]
        cell.scope_status, cell.compliance_status = o.scope_status, o.compliance_status
        cell.rationale = f"Human classification: {o.reason}"
        cell.human_reviewed = True
        # Preserve evidence problems: a manual override does not certify source truth.
    adjustment_lookup = {}
    for a in inputs.adjustments:
        key = (a.bid_id, a.scope_item_id)
        if key not in pairs or key in adjustment_lookup:
            raise ValueError("Adjustment references an unknown or duplicate scope/bid pair.")
        adjustment_lookup[key] = a
    adjustments = []
    totals = []
    for b in bids:
        doc = docs[b.document_id]
        prices = [f for f in b.facts if f.kind == "price" and usable(checks[f.id])]
        vendor_facts = [f for f in b.facts if f.kind == "vendor" and usable(checks[f.id])]
        vendor = vendor_facts[0].value_text if vendor_facts else f"Unverified vendor ({b.id})"
        blockers = list(b.issues) + list(b.commercial_issues) + list(doc.issues) + list(scope_issues)
        blockers += [f"{f.id}: source/value check failed." for f in b.facts if not usable(checks[f.id])]
        base = None
        if len(prices) == 1 and prices[0].unit.upper() == inputs.currency:
            base = parse_number(prices[0].value_text)
            if base < 0:
                base = None
        if base is None:
            blockers.append("A unique verified package total in the comparison currency is unavailable.")
        if not vendor_facts:
            blockers.append("Vendor name needs source verification.")
        if not inputs.basis_confirmed:
            blockers.append("Confirm a common quantity, tax, freight and currency basis.")
        groups = {}
        gaps = []
        eligible = True
        assumption = False
        for s in scope:
            c = pairs[b.id, s.id]
            if c.issues:
                blockers.extend(f"{s.id}: {i}" for i in c.issues)
            if c.compliance_status == "deviates" and s.must_have:
                eligible = False
                blockers.append(f"{s.id}: fails a must-have requirement.")
            needs_cost = s.category in ("service", "commercial") and c.scope_status != "included"
            if c.compliance_status == "unknown" and not needs_cost:
                blockers.append(f"{s.id}: compliance is unresolved.")
            if c.compliance_status == "deviates" and c.scope_status == "included":
                blockers.append(f"{s.id}: offered value deviates; a price adjustment cannot repair compliance.")
            if needs_cost:
                a = adjustment_lookup.get((b.id, s.id))
                if a is None:
                    gaps.append(s.id)
                else:
                    assumption = True
                    if a.pricing_group in groups:
                        prior = groups[a.pricing_group]
                        if prior.amount != a.amount or prior.included_allowance != a.included_allowance:
                            raise ValueError("Overlapping pricing groups have inconsistent amounts; review the allocation.")
                        prior.scope_item_ids.append(s.id)
                    else:
                        delta = a.amount - a.included_allowance
                        adj = Adjustment(id=f"adj_{b.id}_{len(groups)+1}", bid_id=b.id, scope_item_ids=[s.id],
                                         pricing_group=a.pricing_group, amount=a.amount, included_allowance=a.included_allowance,
                                         net_delta=delta, reason=a.reason, actor=inputs.actor)
                        groups[a.pricing_group] = adj
            elif (b.id, s.id) in adjustment_lookup:
                raise ValueError(f"{s.id}: adjustments apply only to missing/qualified service or commercial scope.")
        adjustments.extend(groups.values())
        net = sum((a.net_delta for a in groups.values()), Decimal(0))
        subtotal = base + net if base is not None else None
        if subtotal is not None and subtotal < 0:
            raise ValueError("Adjustments cannot create a negative comparison total.")
        if gaps:
            blockers.append("Unpriced scope gaps: " + ", ".join(gaps))
        if assumption:
            blockers.append("Comparison uses user estimates; confirm scope and replacement assumptions.")
        # Complete means no unresolved cost/basis/evidence issue. Estimates are scenario totals.
        complete = subtotal if not blockers and not gaps else None
        scenario = subtotal if assumption and not gaps and base is not None and inputs.basis_confirmed else None
        totals.append(BidTotal(bid_id=b.id, vendor=vendor, currency=inputs.currency, base=base, known_adjustments=net,
                               known_subtotal=subtotal, complete_adjusted_total=complete, scenario_total=scenario,
                               unpriced_gaps=gaps, eligible=eligible, blockers=list(dict.fromkeys(blockers))))
    eligible_totals = [t for t in totals if t.eligible]
    unresolved = any(t.known_subtotal is None or t.unpriced_gaps for t in eligible_totals)
    critical_unknown = any(c.issues or (c.compliance_status == "unknown" and next(s for s in scope if s.id == c.scope_item_id).category in ("technical", "schedule")) for c in matrix)
    candidates = sorted((t for t in eligible_totals if t.known_subtotal is not None and not t.unpriced_gaps), key=lambda t: t.known_subtotal)
    blockers = list(dict.fromkeys(i for t in eligible_totals for i in t.blockers))
    candidate = None
    status = "withheld"
    reasons = ["No defensible ordering: resolve missing costs, evidence or eligibility first."]
    if candidates and not unresolved and not critical_unknown and inputs.basis_confirmed:
        candidate = candidates[0]
        status = "preferred" if all(not t.blockers for t in eligible_totals) else "provisional"
        reasons = [f"{candidate.vendor} has the lowest known comparison total among eligible bids on the stated basis."]
        if len(candidates) > 1 and candidate.known_subtotal is not None:
            margin = candidates[1].known_subtotal - candidate.known_subtotal
            if margin <= max(Decimal(1), candidate.known_subtotal * Decimal("0.03")):
                status = "provisional"
                blockers.append("Top eligible comparison totals are within 3%; review estimate sensitivity.")
        if status == "provisional":
            reasons.append("This candidate is conditional on the listed assumptions and confirmations.")
    all_checks = list(checks.values())
    evidence_rate = sum(usable(c) for c in all_checks) / max(1, len(all_checks))
    resolved_rate = sum(c.compliance_status != "unknown" and not c.issues for c in matrix) / len(matrix)
    # An evidence readiness indicator, deliberately not a calibrated probability.
    score = round((evidence_rate + resolved_rate) / 2, 3)
    decision = Decision(status=status, candidate_bid_id=candidate.bid_id if candidate else None, reasons=reasons,
                        blockers=blockers, score=score, needs_human_review=status != "preferred")
    questions = []
    for c in matrix:
        if c.scope_status != "included" or c.compliance_status != "meets" or c.issues:
            s = next(s for s in scope if s.id == c.scope_item_id)
            questions.append({"bid_id": c.bid_id, "scope_item_id": s.id,
                              "question": f"Please confirm {s.description}; our comparison shows {c.scope_status} / {c.compliance_status}. Provide the governing clause and any price or schedule impact.",
                              "evidence_ids": ", ".join(c.evidence_ids), "spec_page": str(s.source.page_index)})
    audit = list(previous.audit_events) if previous else []
    if previous:
        audit.append(AuditEvent(timestamp=datetime.now(timezone.utc).isoformat(), actor=inputs.actor,
                                action="Reviewed inputs / deterministic recalculation",
                                before={"inputs": previous.inputs.model_dump(mode="json"), "scope": [s.model_dump(mode="json") for s in previous.scope]},
                                after={"inputs": inputs.model_dump(mode="json"), "scope": [s.model_dump(mode="json") for s in scope]}))
    return Report(run_id=previous.run_id if previous else uuid4().hex, report_version=previous.report_version+1 if previous else 1,
                  mode=mode, project=project, documents=documents, scope=scope, bids=bids, matches=matches, checks=checks,
                  matrix=matrix, adjustments=adjustments, inputs=inputs, totals=totals, decision=decision, clarifications=questions,
                  audit_events=audit, run_stats=stats or (previous.run_stats if previous else {}))


def recalculate(report: Report, inputs: ComparisonInputs, scope: list[ScopeItem] | None = None) -> Report:
    return build_report(report.documents, scope or report.scope, report.bids, report.matches, inputs,
                        project=report.project, mode=report.mode, previous=report)
