from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from .schemas import (Adjustment, AuditEvent, Bid, BidMatches, BidTotal, Cell, ComparisonInputs, Decision,
                      Document, EvidenceCheck, Fact, Match, PriceBranch, Report, ScopeItem)
from .verify import (NOT_A_TOTAL, stated_measure, partial_scope, validity_date, EXCLUSION_CUE, anchor_from_text, negated_in_quote, counted_quantity, scaled_amount, convert_unit, dates_in, normalize, parse_date, parse_number,
                     requirement_day_basis, silence_like, text_matches, unit_in_quote, usable, verify_fact, verify_source,
                     words, working_day_basis, _contains_sequence)
from .gates import (TOPIC_MISMATCH, comparator_conflict, denies_value, limited_service, missing_subjects, numeric_property,
                    precedence_covers, precedence_record, scope_fingerprint, subject_overlap, uncovered_clauses,
                    unread_spec_pages)


def cost_bearing(s: ScopeItem) -> bool:
    """Whether a missing/qualified requirement is a priceable scope gap.

    An explicit flag wins (model-proposed or reviewer-set); otherwise service
    scope and presence-type deliverables are priceable. Category alone is not
    trusted: a supply item labelled 'technical' is still a scope/cost gap."""
    return s.cost_bearing if s.cost_bearing is not None else (s.category == "service" or s.comparator == "present")


def criterion(s: ScopeItem) -> str:
    if s.comparator == "present" and s.expected is None:
        return "present"  # A deliverable: descriptive text is not a matching criterion.
    if s.expected is not None:
        return "numeric"
    if s.expected_date is not None:
        return "date"
    if s.expected_text:
        return "text"
    return "present" if s.comparator == "present" else "unstructured"


def check_scope(s: ScopeItem, docs: dict[str, Document]) -> EvidenceCheck:
    mode = criterion(s)
    c = verify_source(s.source, docs, str(s.expected) if mode == "numeric" else None, numeric=True)
    if mode == "numeric" and s.unit and not unit_in_quote(s.unit, s.source.quote):
        c.value_valid = False
        c.issues.append("Requirement unit is not present in its source quote.")
    if mode == "text" and not _contains_sequence(words(s.source.quote), words(s.expected_text)):
        c.value_valid = False
        c.issues.append("Required text is not present in its source quote.")
    if mode == "date" and s.expected_date not in dates_in(s.source.quote):
        c.value_valid = False
        c.issues.append("Required date is not present in its source quote.")
    conflict = comparator_conflict(s)
    if conflict:
        # The quote is genuine, but the typed reading of it is inverted.
        c.value_valid = False
        c.issues.append(conflict)
    return c


def codes(text: str) -> list[str]:
    """Code-like tokens: acronyms (TCP, CAD) and alphanumerics (IP54)."""
    return re.findall(r"\b(?:[A-Z]{2,}|[A-Za-z]*\d[\w.]*)\b", text)


def _family(text: str) -> set[str]:
    return {re.sub(r"\d", "", w) for w in words(text)} - {""}


def load_percent(text: str) -> Decimal | None:
    """Load at which a value is stated: 'full load' = 100; '75 percent load' = 75; None if not stated."""
    t = normalize(text)
    if re.search(r"\bfull[- ]load\b", t):
        return Decimal(100)
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)\s+(?:of\s+(?:rated\s+)?)?load\b", t)
    return Decimal(m.group(1)) if m else None


def _anchor(item_anchor: str, quote: str, trigger: str = "") -> str:
    return item_anchor or anchor_from_text(trigger) or anchor_from_text(quote)


def evaluate_cell(s: ScopeItem, b: Bid, ids: list[str], checks: dict[str, EvidenceCheck], spec_ok: bool,
                  doc: Document) -> Cell:
    linked = [f for f in b.facts if f.id in ids]
    # An "exclusion" that only says nothing is stated/committed is supplier silence.
    silent_facts = [f for f in linked if f.kind == "service" and f.scope_status == "excluded" and silence_like(f.source.quote)
                    and usable(checks[f.id])]
    facts = [f for f in linked if f not in silent_facts]
    issues: list[str] = []
    side = lambda f: f.offer_basis in ("optional_alternate", "conditional", "superseded") or \
        f.price_role in ("optional_alternate", "discount", "tax", "line_item", "gross_total")
    failed = [f for f in facts if not usable(checks[f.id])]
    if any(not side(f) for f in failed):
        issues.append("Matched evidence failed a source/value check.")
    if any(f.offer_basis == "superseded" and any(i.startswith("Marked superseded without a precedence clause covering")
                                                 for i in checks[f.id].issues) for f in failed):
        issues.append("A statement labelled superseded is outside the scope of the bid's revision clause; it may still "
                      "govern and conflict with the other evidence.")
    elif any(f.offer_basis == "superseded" and any(i.startswith("Marked superseded without") for i in checks[f.id].issues)
             for f in failed):
        # Without a precedence clause the "older" statement still stands and may contradict the others.
        issues.append("A statement labelled superseded has no precedence clause in this bid; it may still govern and "
                      "conflict with the other evidence.")
    good = [f for f in facts if usable(checks[f.id])]
    superseded = [f for f in good if f.offer_basis == "superseded"]
    alternates = [f for f in good if f.offer_basis in ("optional_alternate", "conditional")
                  or f.price_role in ("optional_alternate", "discount")]
    governing = [f for f in good if f not in superseded and f not in alternates
                 and (f.kind != "price" or f.price_role == "allowance" or f.offer_basis == "allowance")
                 and f.kind != "vendor"]
    notes = []
    if superseded:
        notes.append("Superseded evidence retained: " + ", ".join(
            f"{f.id} (p{f.source.page_index}{'; ' + f.governing_note if f.governing_note else ''})" for f in superseded) + ".")
    if failed and not issues:
        notes.append("Unverified side evidence (alternates/superseded/price rows) ignored: " + ", ".join(f.id for f in failed) + ".")
    if alternates:
        notes.append("Unelected alternates/conditions not counted: " + ", ".join(f"{f.id} (p{f.source.page_index})" for f in alternates) + ".")

    conditional = any(f.scope_status == "qualified" and f.qualification == "condition" and f.kind in ("numeric", "date")
                      for f in good if f.offer_basis not in ("superseded", "optional_alternate", "conditional"))

    def cell(status, compliance, rationale, absence="", support=None):
        if conditional and status == "included" and compliance == "meets":
            # A condition can only weaken a passing value; a failing value still fails.
            status, compliance = "qualified", "unknown"
            rationale += " The offered value is subject to a stated condition; confirm it."
        if not spec_ok:
            compliance = "unknown"
            issues.append("Specification evidence is unresolved.")
        if issues:
            compliance = "unknown"  # Fail closed on conflicting/invalid evidence.
        if support is None:
            support = {"meets": "supported", "deviates": "contradicted"}.get(compliance) or                 ("partial" if status == "qualified" else "insufficient")
        elif support == "supported" and compliance != "meets":
            support = "partial" if status == "qualified" else "insufficient"
        return Cell(scope_item_id=s.id, bid_id=b.id, scope_status=status, compliance_status=compliance, support=support,
                    evidence_ids=ids, rationale=" ".join([rationale, *notes]).strip(), issues=list(dict.fromkeys(issues)),
                    absence_basis=absence, superseded_ids=[f.id for f in superseded],
                    alternate_ids=[f.id for f in alternates])

    unread = [u for u in b.unread_dependencies if s.id in u.requirement_ids and usable(checks[u.id])]
    if unread:
        pages = sorted({u.unreadable_page for u in unread})
        issues.append(f"Governing terms are on unreadable page(s) {pages} (referenced on page "
                      f"{unread[0].source.page_index}); OCR or manual review required. Readable wording elsewhere "
                      "is not certified and the unread terms are not claimed.")
        return cell("qualified", "unknown", "A governing clause for this requirement is in an image-only/unreadable "
                    "part of the bid.")

    if not governing:
        unreadable = [p.number for p in doc.pages if not p.readable]
        tail = f" Pages {unreadable} could not be read." if unreadable else ""
        silent = [n for n in b.silence if s.id in n.requirement_ids and usable(checks[n.id])] + silent_facts
        if unreadable and not silent:
            # Absent from the readable text of a partly unreadable bid: it may be stated on those pages.
            issues.append(f"Not found in readable text; this bid has unreadable page(s) {unreadable} that may state it. "
                          "OCR or manual review required.")
        if superseded and not silent:
            return cell("not_mentioned", "unknown", "Only superseded statements address this; the governing text is silent." + tail,
                        "not_extracted")
        if silent:
            return cell("not_mentioned", "unknown", f"Supplier states no commitment (p{silent[0].source.page_index}: "
                        f"\"{silent[0].source.quote[:160]}\"). Missing scope, not an exclusion." + tail, "explicit_silence")
        if failed and not superseded:
            return cell("not_mentioned", "unknown", "Statements were linked to this requirement but failed source/value "
                        "verification, so none can be relied on." + tail, "not_extracted")
        if s.id in b.not_found_after_recheck:
            return cell("not_mentioned", "unknown", "No statement found after a targeted second read of all readable "
                        "pages; this is not proof of absence." + tail, "not_found_after_recheck")
        return cell("not_mentioned", "unknown", "No supporting statement was extracted for this requirement." + tail,
                    "not_extracted")

    mode = criterion(s)
    if mode == "present":
        # A located quote about a different service must not satisfy this requirement.
        off_topic = [f for f in governing if not subject_overlap(s, f)]
        if off_topic and len(off_topic) == len(governing):
            issues.append(f"{TOPIC_MISMATCH} ({', '.join(f.id for f in off_topic)}); confirm the match or correct it.")
            return cell("qualified", "unknown", "The linked statement is about a different subject, so it does not "
                        "establish this requirement.", "not_extracted", support="insufficient")
        if off_topic:
            notes.append("Linked evidence about a different subject ignored: " + ", ".join(f.id for f in off_topic) + ".")
            governing = [f for f in governing if f not in off_topic]

    def status_of(f: Fact) -> str:
        if f.kind == "price" or f.offer_basis == "allowance":
            return "qualified"
        if f.kind == "service" and f.scope_status == "included" and partial_scope(f.source.quote):
            return "qualified"
        # A statement about a property (rating, code, date) of the offered item is
        # not a scope exclusion; the deterministic comparison decides compliance.
        if mode in ("numeric", "text", "date") and f.kind in ("numeric", "text", "date") and f.scope_status == "excluded":
            return "included"
        # Unit, start-event and working-day differences are checked below by the
        # engine itself, so a model "different basis" label does not pre-empt them.
        if mode in ("numeric", "date") and f.kind in ("numeric", "date") and f.scope_status == "qualified" \
                and f.qualification in ("different_basis", "", "condition"):
            return "included"
        return f.scope_status
    kinds = {status_of(f) for f in governing}
    if len(kinds) > 1:
        issues.append("Conflicting inclusion/exclusion or qualification evidence; no precedence clause resolves it.")
        return cell("qualified", "unknown", "Governing statements conflict.")
    status = next(iter(kinds))
    if status == "excluded":
        return cell("excluded", "deviates", "Supplier explicitly excludes this scope.")
    if status == "qualified":
        quals = {f.qualification for f in governing}
        if "partial_exclusion" in quals or any(f.kind == "service" and partial_scope(f.source.quote) for f in governing):
            return cell("qualified", "deviates", "Part of the required scope is explicitly excluded.")
        if any(f.kind == "price" or f.offer_basis == "allowance" or f.qualification == "allowance" for f in governing):
            return cell("qualified", "unknown", "Covered only by an allowance/limited sum; final cost and scope need review.")
        return cell("qualified", "unknown", "Offer has a condition or different basis requiring review.")

    if mode == "present":
        limited = [(f, cue) for f in governing for cue in [limited_service(s, f.source.quote)] if cue]
        if limited:
            f, cue = limited[0]
            return cell("qualified", "unknown", f"The offer is narrower than the requirement (\"{cue}\", {f.id} "
                        f"p{f.source.page_index}): it may cover only part of this scope. Confirm what is included.",
                        support="partial")
        missing = missing_subjects(s, governing)
        if missing:
            # "Installation is included" does not establish "installation and commissioning".
            return cell("qualified", "unknown", "The quoted evidence does not mention " + ", ".join(missing)
                        + "; only part of this requirement is supported. Confirm the rest.", support="partial")
        return cell("included", "meets", "The quoted evidence states this scope is included.")
    if mode == "unstructured":
        issues.append("Requirement has no structured criterion; compare manually.")
        return cell("included", "unknown", "Included, but the requirement has no machine-comparable criterion.")
    if mode == "date":
        offered = [d for f in governing if f.kind in ("date", "numeric", "text") for d in [validity_date(f)] if d]
        if not offered:
            return cell("included", "unknown", "No offered date to compare.")
        if len(set(offered)) > 1:
            issues.append("Contradictory offered dates.")
            return cell("included", "unknown", "Offered dates conflict.")
        d = offered[0]
        ok = {"gte": d >= s.expected_date, "lte": d <= s.expected_date, "eq": d == s.expected_date}.get(s.comparator)
        if ok is None:
            return cell("included", "unknown", "Date comparator is not defined.")
        return cell("included", "meets" if ok else "deviates", f"Offered {d.isoformat()}; required {s.comparator} {s.expected_date.isoformat()}.")
    if mode == "text":
        candidates = [f for f in governing if f.kind in ("text", "service", "numeric")]
        matches = [f for f in candidates if text_matches(s.expected_text, f.value_text)]
        if not matches:
            # A shortened copied value ('UL 891') may still cite a quote stating the full requirement
            # ('is UL 891 listed'). Use the quote only when the value is part of the required phrase
            # and the quote does not negate it; alternates were already removed from 'governing'.
            matches = [f for f in candidates if f.value_text.strip() and f.assertion != "negated"
                       and text_matches(f.value_text, s.expected_text)
                       and text_matches(s.expected_text, f.source.quote)
                       and not negated_in_quote(s.expected_text, f.source.quote)]
        if any(f.assertion == "negated" for f in matches):
            return cell("included", "deviates", f"Supplier states the offer is NOT '{s.expected_text}'.")
        if matches:
            return cell("included", "meets", f"Offered '{matches[0].value_text}' states required '{s.expected_text}'.")
        # Deviates only when the same kind of value is stated with a different code
        # (IP42 vs IP54, Modbus RTU vs TCP); paraphrases stay unresolved for review.
        missing_codes = lambda f: [c for c in codes(s.expected_text) if normalize(c) not in words(f.value_text)]
        related = [f for f in candidates if _family(f.value_text) & _family(s.expected_text) and missing_codes(f)]
        if related:
            return cell("included", "deviates", f"Base offer states '{related[0].value_text}', not required '{s.expected_text}'.")
        return cell("included", "unknown", f"Offered wording cannot be compared safely with '{s.expected_text}'.")

    # Numeric, with unit conversion, day-basis and schedule-anchor checks.
    numeric = [f for f in governing if f.kind in ("numeric",)]
    # A value counts only if the quote affirms it and describes the required quantity.
    denied = [f for f in numeric if denies_value(f)]
    metric = {f.id: numeric_property(s, f) for f in numeric if f not in denied}
    wrong = [f for f in numeric if metric.get(f.id) == "mismatch"]
    unsure = [f for f in numeric if metric.get(f.id) == "uncertain"]
    numeric = [f for f in numeric if metric.get(f.id) == "match"]
    if denied:
        issues.append(f"The quote denies the offered value ({', '.join(f.id for f in denied)}: "
                      f"\"{denied[0].source.quote[:120]}\"); a denied value is not an offer.")
        return cell("included", "unknown", "The supplier's statement denies this value, so it cannot establish compliance.",
                    support="contradicted")
    if wrong or unsure:
        what = (f"describes a different quantity ({', '.join(f.id for f in wrong)})" if wrong
                else f"does not say which quantity it is ({', '.join(f.id for f in unsure)})")
        if not numeric:
            issues.append(f"The linked value {what}; same units are not the same property. Confirm the mapping.")
            return cell("included", "unknown", f"The quoted value {what}, so it does not establish this requirement.",
                        support="insufficient")
        notes.append(f"Linked value that {what} was not compared.")
    if not numeric:
        measures = {n for f in governing if f.kind in ("text", "service") and f.assertion != "negated"
                    and not denies_value(f) and numeric_property(s, f) == "match"
                    and (load_percent(s.source.quote) is None or load_percent(f.source.quote) in (None, load_percent(s.source.quote)))
                    for n in [stated_measure(f.value_text, s.unit)] if n is not None}
        if len(measures) == 1 and s.expected is not None:
            n = measures.pop()
            comparator = "eq" if s.comparator == "present" else s.comparator
            ok = {"gte": n >= s.expected, "lte": n <= s.expected, "eq": n == s.expected}.get(comparator)
            if ok is not None:
                return cell("included", "meets" if ok else "deviates",
                            f"Quote states {n:f} {s.unit}; required {comparator} {s.expected} {s.unit}.")
        if len(measures) > 1:
            issues.append("Contradictory offered numeric values.")
            return cell("included", "unknown", "Offered values conflict.")
        counts = {n for f in governing for n in [counted_quantity(f.source.quote, s.unit)] if n is not None}
        if len(counts) == 1 and s.expected is not None:
            n = counts.pop()
            ok = {"gte": n >= s.expected, "lte": n <= s.expected, "eq": n == s.expected}.get(s.comparator)
            if ok is not None:
                return cell("included", "meets" if ok else "deviates",
                            f"Quote states {n.normalize():f} {s.unit}; required {s.comparator} {s.expected} {s.unit}.")
        return cell("included", "unknown", "No offered value to compare.")
    s_anchor = _anchor(s.schedule_anchor, s.source.quote, s.trigger)
    s_basis = s.day_basis or requirement_day_basis(s.source.quote)
    values, basis, incomparable = [], [], []
    comparator = "eq" if s.comparator == "present" else s.comparator
    for f in numeric:
        try:
            n = convert_unit(parse_number(f.value_text), f.unit, s.unit)
        except ValueError:
            n = None
        if n is None:
            incomparable.append(f)
            continue
        if s_anchor:
            f_anchor = _anchor(f.schedule_anchor, f.source.quote, f.trigger)
            if f_anchor != s_anchor:
                basis.append(f"start event '{f_anchor or 'not stated'}' differs from required '{s_anchor}'")
                continue
        # "24 months from commissioning or 30 months from dispatch, whichever is earlier": the other
        # limit can cut a minimum short (or, with "later", stretch a maximum), so the stated value is not the commitment.
        competing = WHICHEVER.search(normalize(f.source.quote))
        if competing and ((comparator == "gte" and competing.group(1) in ("earlier", "sooner", "first", "earliest"))
                          or (comparator == "lte" and competing.group(1) in ("later", "last", "latest"))):
            basis.append(f"the quote sets a second limit and applies whichever is {competing.group(1)}, "
                         "which can override the stated value")
            continue
        f_load, s_load = load_percent(f.source.quote), load_percent(s.source.quote)
        if s_load is not None and f_load is not None and f_load != s_load:
            basis.append(f"stated at {f_load} percent load, required at {s_load} percent load")
            continue
        f_working = working_day_basis(f.source.quote)
        if (f_working and s_basis != "working") or (s_basis == "working" and not f_working):
            basis.append("working days are not calendar days and no working calendar is supplied")
            continue
        values.append(n)
    if basis:
        return cell("qualified", "unknown", "Offered commitment is on a different basis: " + "; ".join(dict.fromkeys(basis)) + ".")
    if not values:
        issues.append("Offered value/unit cannot be compared safely.")
        return cell("included", "unknown", "Offered value cannot be compared.")
    if incomparable:
        # Related quantities in other units (e.g. sections per lineup) are context, not contradictions.
        notes.append("Related values in other units not compared: " + ", ".join(f"{f.value_text} {f.unit}" for f in incomparable) + ".")
    if len(set(values)) > 1:
        issues.append("Contradictory offered numeric values.")
        return cell("included", "unknown", "Offered values conflict.")
    n = values[0]
    ok = {"gte": n >= s.expected, "lte": n <= s.expected, "eq": n == s.expected}.get(comparator)
    if ok is None:
        return cell("included", "unknown", "Comparator is not numeric.")
    return cell("included", "meets" if ok else "deviates", f"Offered {n.normalize():f} {s.unit}; required {comparator} {s.expected} {s.unit}.")


def price_view(b: Bid, checks, inputs: ComparisonInputs):
    """Package base and preserved branches. Never treat every price as a competing total."""
    prices = [f for f in b.facts if f.kind == "price" and usable(checks[f.id])]
    issues, branches, options = [], [], []
    def amount(f):
        return scaled_amount(f.value_text, f.source.quote)
    typed = any(f.price_role for f in prices)
    def is_total(f):
        # Untyped prices count as totals only in legacy extractions with no price roles.
        return (f.price_role == "package_total" or (not typed and f.scope_status == "included")) \
            and f.offer_basis == "base" and f.tax_basis != "including_tax"
    current = [f for f in prices if is_total(f)]
    gross = [f for f in prices if f.offer_basis != "superseded" and (f.price_role == "gross_total" or
             (f.price_role == "package_total" and f.tax_basis == "including_tax"))]
    old = [f for f in prices if f.offer_basis == "superseded" and f.price_role in ("package_total", "gross_total", "")]
    for f in prices:
        if f.price_role in ("optional_alternate", "discount") and f.offer_basis != "base" or f.offer_basis in ("optional_alternate", "conditional"):
            options.append(f"{f.attribute}: {f.unit} {amount(f):,} ({f.id}, p{f.source.page_index}) not elected; excluded from the base.")
    distinct: dict[tuple, list[Fact]] = {}
    for f in current:
        distinct.setdefault((amount(f), f.unit.upper()), []).append(f)
    for (value, cur), fs in distinct.items():
        branches.append(dict(label="Stated package total", status="current" if len(distinct) == 1 else "conflicting",
                             native_amount=value, native_currency=cur, fact_ids=[f.id for f in fs]))
    for f in old:
        branches.append(dict(label=f"Superseded total{' — ' + f.governing_note if f.governing_note else ''}", status="superseded",
                             native_amount=amount(f), native_currency=f.unit.upper(), fact_ids=[f.id]))
    seen_gross: dict[tuple, dict] = {}
    for f in gross:
        k = (amount(f), f.unit.upper())
        if k in seen_gross:
            seen_gross[k]["fact_ids"].append(f.id)
            continue
        seen_gross[k] = dict(label="Tax-inclusive (gross) total; not an ex-tax base", status="gross",
                             native_amount=amount(f), native_currency=f.unit.upper(), fact_ids=[f.id])
        branches.append(seen_gross[k])
    if old and not any(usable(checks[p.id]) for p in b.precedence):
        issues.append("A total is marked superseded, but no verified precedence clause supports that.")
    base_native = cur = None
    tax = "unknown"
    if len(distinct) == 1:
        (base_native, cur), fs = next(iter(distinct.items()))
        tax = next((f.tax_basis for f in fs if f.tax_basis != "unknown"), "unknown")
    elif len(distinct) > 1:
        issues.append("Conflicting stated package totals: " + "; ".join(f"{c} {v:,}" for v, c in distinct)
                      + ". Preserved until the supplier reconciles them.")
    elif gross:
        issues.append("Only a tax-inclusive (gross) total is verified; an ex-tax package base is unavailable.")
    else:
        issues.append("No verified package total is available.")
    # Unit-price arithmetic and line-item sums are checked; differences are preserved, not silently fixed.
    once: dict[tuple, Fact] = {}
    for f in prices:
        once.setdefault((f.source.page_index, normalize(f.source.quote), amount(f), f.quantity, f.unit_price, f.price_role), f)
    unique = list(once.values())
    lines = [f for f in unique if f.price_role == "line_item" and f.offer_basis == "base"]
    for f in lines:
        if checks[f.id].extension_valid and f.quantity is not None and f.unit_price is not None \
                and f.quantity * f.unit_price != amount(f):
            issues.append(f"{f.id}: {f.quantity} × {f.unit_price:,} ≠ stated extension {amount(f):,}.")
    extensions = [f for f in unique if f.quantity is not None and f.unit_price is not None and f.offer_basis == "base"
                  and checks[f.id].extension_valid]
    computed = None
    if base_native is not None:
        if extensions:
            computed = sum((f.quantity * f.unit_price for f in extensions), Decimal(0))
            computed += sum((amount(f) for f in lines if f not in extensions), Decimal(0))
            computed -= sum((abs(amount(f)) for f in unique if f.price_role == "discount" and f.offer_basis == "base"), Decimal(0))
        elif lines:
            # Lump-sum breakdowns: one missed row would fake a discrepancy, so a
            # mismatch is a review note, not a competing price branch.
            rows = sum((amount(f) for f in unique if f.offer_basis in ("base", "allowance")
                        and f.price_role in ("line_item", "allowance", "discount")
                        and not (f.price_role == "discount" and amount(f) > 0)), Decimal(0))
            if rows != base_native:
                issues.append(f"Extracted breakdown rows sum to {cur} {rows:,}, not the stated total {cur} {base_native:,}; "
                              "check the breakdown before relying on line items.")
        if computed is not None and computed != base_native:
            ids = [f.id for f in (extensions or lines)]
            branches.append(dict(label="Independently calculated line-item sum", status="line_sum",
                                 native_amount=computed, native_currency=cur, fact_ids=ids))
            issues.append(f"Stated total {cur} {base_native:,} differs from the calculated line sum {cur} {computed:,} "
                          f"by {cur} {abs(computed - base_native):,}; both branches preserved; reconciliation required.")
    if base_native is None and not distinct:
        unconfirmed_prices(b, checks, inputs, branches, issues, amount)
    return base_native, cur, tax, branches, options, issues


WHICHEVER = re.compile(r"\bwhichever\s+(?:is|occurs|comes|falls|happens)?\s*(earlier|earliest|sooner|first|later|latest|last)\b")
CONFIRMABLE = ("needs_confirmation", "calculated", "conflicting")
PER_UNIT = re.compile(r"\b(?:per|each)\s+(?:\w+\s+)?(?:set|unit|piece|pc|no|item)s?\b|\beach\b|/\s*(?:set|unit|pc)\b")
RECURRING = re.compile(r"\b(?:per|a|each)\s+(?:year|annum|month|quarter)\b|\bp\.?\s?a\.?\b|\bannual(?:ly)?\b|\bmonthly\b")
NO_TOTAL = ("No verified package total", "Conflicting stated package totals", "Only a tax-inclusive (gross) total")


def plain_issue(issue: str) -> str:
    """Reviewer-facing wording for a verification issue."""
    table = [("Tax basis", "the quote does not say whether this amount includes or excludes tax"),
             ("Unit/currency", "the currency or unit is not stated beside the amount"),
             ("Marked superseded without a precedence clause covering", "it is labelled as an older revision, but the bid's revision clause is limited to other terms"),
             ("Marked superseded without", "it is labelled as an older revision, but the bid never says which revision governs"),
             ("Comparator mismatch", "the typed comparator contradicts the requirement wording"),
             ("Schedule start event", "the event the period is counted from is not stated"),
             ("Context (table header", "the table heading it was read under could not be found on the page"),
             ("Numeric value cannot", "the number could not be read safely"),
             ("Document hash/page mismatch", "the cited page could not be found"),
             ("Source page is not readable", "the cited page is a scan with no readable text"),
             ("Exact normalized quote not found", "the quoted words are not on the cited page"),
             ("Copied value is not present", "the value is not in the quoted text"),
             ("Date value cannot", "the date is not in the quoted text"),
             ("Textual value is not present", "the value is not in the quoted text"),
             ("Exclusion wording is absent", "the quote does not actually exclude it"),
             ("The quote negates", "the quote says the opposite"),
             ("An inclusion conflicts", "the quote both includes and excludes it")]
    return next((text for key, text in table if issue.startswith(key)), issue.rstrip(".").lower())


def unconfirmed_prices(b: Bid, checks, inputs: ComparisonInputs, branches: list, issues: list, amount) -> None:
    """No verified package total. Offer what the bid does state, for a reviewer to confirm; never rank it."""
    found = [f for f in b.facts if f.kind == "price" and checks[f.id].amount_valid]
    typed = any(f.price_role for f in b.facts if f.kind == "price")
    not_total = lambda f: NOT_A_TOTAL in checks[f.id].issues
    stated: dict[tuple, list[Fact]] = {}
    for f in found:
        # A tax-inclusive total whose label failed its check is still the stated amount: offer it for
        # confirmation (it never ranks unconfirmed, and the common-basis confirmation covers tax).
        if usable(checks[f.id]) or f.offer_basis != "base" or not_total(f):
            continue
        if f.price_role in ("package_total", "gross_total") or (not typed and f.scope_status == "included"):
            stated.setdefault((amount(f), f.unit.upper()), []).append(f)
    for (value, cur), fs in stated.items():
        why = list(dict.fromkeys(plain_issue(i) for f in fs for i in checks[f.id].issues))
        gross = any(f.tax_basis == "including_tax" or f.price_role == "gross_total" for f in fs)
        branches.append(dict(label="Stated package total — needs confirmation", status="needs_confirmation",
                             native_amount=value, native_currency=cur, fact_ids=[f.id for f in fs],
                             reason=f"Amount found on page {fs[0].source.page_index}, but {'; '.join(why) or 'a label check failed'}. "
                                    + ("It is read as tax-inclusive: compare it only with other bids on the same tax basis. "
                                       if gross else "") + "Confirm it against the quote."))
    if stated:
        return
    once: dict[tuple, Fact] = {}
    for f in found:
        if f.offer_basis in ("base", "allowance"):
            # One printed line is counted once, whatever roles the extraction gave its copies.
            once.setdefault((f.source.page_index, normalize(f.source.quote), amount(f)), f)
    sums: dict[str, Decimal] = {}
    ids, notes, parts = [], [], []
    for f in once.values():
        cur, value = f.unit.upper(), amount(f)
        quote = normalize(f.source.quote)
        if RECURRING.search(quote):
            notes.append(f"the price on page {f.source.page_index} is a recurring (periodic) amount; check the term it covers")
        # The quote's own wording decides whether an amount is per unit, whatever role it was given.
        per_unit = f.price_role == "unit_price" or (f.price_role == "line_item" and PER_UNIT.search(quote)
                                                     and not (f.quantity is not None and f.unit_price is not None
                                                              and checks[f.id].extension_valid))
        if (f.price_role in ("line_item", "allowance") or (f.price_role == "package_total" and not_total(f))) and not per_unit:
            pass
        elif per_unit:
            if f.quantity is None:
                issues.append(f"{f.attribute} is a per-unit price with no quantity; a total cannot be calculated.")
                return
            if not checks[f.id].extension_valid:
                notes.append(f"the quantity {f.quantity:g} for the per-unit price on page {f.source.page_index} "
                             "is not stated beside that price; check it")
            parts.append(("+", f"{f.quantity:g} × {cur} {value:,}"))
            value = f.quantity * value
            sums[cur] = sums.get(cur, Decimal(0)) + value
            ids.append(f.id)
            continue
        elif f.price_role == "discount" and f.offer_basis == "base":
            value = -abs(value)
        else:
            continue
        sums[cur] = sums.get(cur, Decimal(0)) + value
        parts.append(("−" if value < 0 else "+", f"{cur} {abs(value):,}"))
        ids.append(f.id)
    if not sums:
        return
    formula = ("− " if parts[0][0] == "−" else "") + parts[0][1] + "".join(f" {sign} {text}" for sign, text in parts[1:])
    caveat = ("; " + "; ".join(notes)) if notes else ""
    if len(sums) == 1:
        (cur, total), = sums.items()
        branches.append(dict(label="Calculated from the bid's price lines — no total is stated", status="calculated",
                             native_amount=total, native_currency=cur, fact_ids=ids,
                             reason=f"The quote states no package total. {formula} = {cur} {total:,}{caveat}. "
                                    "Confirm that these lines are the whole offer."))
        return
    converted = {c: convert(v, c, inputs)[0] for c, v in sums.items()}
    lots = " and ".join(f"{c} {v:,}" for c, v in sums.items())
    if any(v is None for v in converted.values()):
        need = ", ".join(f"{c}→{inputs.currency}" for c, v in converted.items() if v is None)
        issues.append(f"Priced in separate currency lots ({lots}) with no combined total; approve a {need} rate "
                      "to calculate one.")
        return
    total = sum(converted.values(), Decimal(0))
    branches.append(dict(label="Calculated total of currency lots — no total is stated", status="calculated",
                         native_amount=total, native_currency=inputs.currency, fact_ids=ids,
                         reason=f"The quote prices separate lots ({lots}) and states no combined total; converted at the "
                                f"approved rate{'s' if len(sums) > 2 else ''} = {inputs.currency} {total:,}{caveat}. "
                                "Confirm that these lots are the whole offer."))


def convert(amount: Decimal | None, cur: str | None, inputs: ComparisonInputs):
    if amount is None or cur is None:
        return None, ""
    if cur == inputs.currency:
        return amount, ""
    rate = next((r for r in inputs.fx_rates if r.from_currency == cur and r.to_currency == inputs.currency), None)
    if rate is None:
        return None, ""
    return amount * rate.rate, (f"{cur}→{inputs.currency} at {rate.rate} (approved by {rate.approved_by}; {rate.provenance})")


def build_report(documents: list[Document], scope: list[ScopeItem], bids: list[Bid], matches: list[BidMatches],
                 inputs: ComparisonInputs, *, project="Bid comparison", mode="live", previous: Report | None = None,
                 stats: dict | None = None) -> Report:
    if not 2 <= len(bids) <= 8:
        raise ValueError("Provide between 2 and 8 bids.")
    if not scope:
        raise ValueError("The specification contains no extracted requirements.")
    docs = {d.id: d for d in documents}
    scope_ids = {s.id for s in scope}
    if len({b.id for b in bids}) != len(bids) or len(scope_ids) != len(scope):
        raise ValueError("Bid and scope IDs must be unique.")
    all_ids = [f.id for b in bids for f in b.facts] + [x.id for b in bids for x in (*b.precedence, *b.unread_dependencies, *b.silence)]
    if len(set(all_ids)) != len(all_ids):
        raise ValueError("Fact IDs must be unique across bids.")
    checks: dict[str, EvidenceCheck] = {}
    scope_issues = []
    must_scope_issue = set()
    for s in scope:
        c = check_scope(s, docs)
        checks[s.id] = c
        if not usable(c):
            scope_issues.append(f"{s.id}: requirement evidence/value needs review.")
            if s.must_have:
                must_scope_issue.add(s.id)
        if criterion(s) == "unstructured":
            scope_issues.append(f"{s.id}: requirement has no structured numeric, date or text criterion.")
    for b in bids:
        if b.document_id not in docs:
            raise ValueError("Bid refers to an unavailable registered document.")
        doc = docs[b.document_id]
        for item in (*b.facts, *b.precedence, *b.unread_dependencies, *b.silence):
            if item.source.document_id != b.document_id:
                raise ValueError("A bid fact cites a different bid document.")
        for ref in [r for f in b.facts for r in f.requirement_ids] + [r for x in (*b.unread_dependencies, *b.silence) for r in x.requirement_ids]:
            if ref not in scope_ids:
                raise ValueError("Bid evidence references an unknown requirement ID.")
        for f in b.facts:
            checks[f.id] = verify_fact(f, docs)
        for p in b.precedence:
            c = verify_source(p.source, docs)
            record = precedence_record(p)
            if not record["binding"]:
                # e.g. "Revision B is an unsigned draft for discussion": located, but it governs nothing.
                c.value_valid = False
                c.issues.append(f"Not a binding precedence clause: {record['reason']}.")
            checks[p.id] = c
        for n in b.silence:
            c = verify_source(n.source, docs)
            if not silence_like(n.source.quote):
                # e.g. "the datasheet on page 2 is a scanned image" points at unread terms; it is not silence.
                c.value_valid = False
                c.issues.append("The quote does not say that nothing is stated or offered; it is not supplier silence.")
            checks[n.id] = c
        for u in b.unread_dependencies:
            c = verify_source(u.source, docs)
            if u.unreadable_page > len(doc.pages) or doc.pages[u.unreadable_page - 1].readable:
                c.value_valid = False
                c.issues.append("The cited page is readable; an unread-page dependency is unsupported.")
            checks[u.id] = c
        verified_precedence = [p for p in b.precedence if usable(checks[p.id])]
        for f in b.facts:
            if f.offer_basis != "superseded":
                continue
            if not verified_precedence:
                checks[f.id].value_valid = False
                checks[f.id].issues.append("Marked superseded without a verified precedence clause in this bid.")
            elif not any(precedence_covers(p, f) for p in verified_precedence):
                # "... price only" or "... except installation" cannot erase an installation exclusion.
                checks[f.id].value_valid = False
                checks[f.id].issues.append("Marked superseded without a precedence clause covering this subject: "
                                           + "; ".join(describe_precedence(p) for p in verified_precedence) + ".")
    match_map = {}
    for bm in matches:
        if bm.bid_id in match_map or bm.bid_id not in {b.id for b in bids}:
            raise ValueError("Duplicate or unknown bid matching record.")
        mm = {}
        bid = next(b for b in bids if b.id == bm.bid_id)
        fact_ids = {f.id for f in bid.facts}
        for m in bm.matches:
            if m.scope_item_id in mm or m.scope_item_id not in scope_ids or not set(m.fact_ids) <= fact_ids:
                raise ValueError("Duplicate/unknown requirement or cross-bid evidence ID in matching.")
            mm[m.scope_item_id] = m.fact_ids
        if set(mm) != scope_ids:
            raise ValueError("Matching must account for every requirement, including empty evidence lists.")
        match_map[bm.bid_id] = mm
    if set(match_map) != {b.id for b in bids}:
        raise ValueError("Every bid needs its own complete matching record.")
    matrix = [evaluate_cell(s, b, match_map[b.id][s.id], checks, usable(checks[s.id]), docs[b.document_id])
              for b in bids for s in scope]
    bid_by_id, scope_by_id = {b.id: b for b in bids}, {s.id: s for s in scope}
    for c in matrix:
        b = bid_by_id[c.bid_id]
        c.interpretation_fingerprint = interpretation_fingerprint(scope_by_id[c.scope_item_id], b, docs[b.document_id], c)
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
        cell.issues = [i for i in cell.issues if not i.startswith(TOPIC_MISMATCH)]
        # Preserve evidence problems: a manual override does not certify source truth.
    by_id = {s.id: s for s in scope}
    adjustment_lookup = {}
    for a in inputs.adjustments:
        key = (a.bid_id, a.scope_item_id)
        if key not in pairs or key in adjustment_lookup:
            raise ValueError("Adjustment references an unknown or duplicate scope/bid pair.")
        adjustment_lookup[key] = a
    estimate_ids = set()
    for e in inputs.owner_estimates:
        if e.id in estimate_ids or not set(e.scope_item_ids) <= scope_ids:
            raise ValueError("Owner estimate IDs must be unique and map to generated requirement IDs.")
        if e.currency != inputs.currency:
            raise ValueError(f"Owner estimate {e.id} must be in the comparison currency {inputs.currency}.")
        estimate_ids.add(e.id)
    for a in inputs.allowance_confirmations:
        if a.estimate_id not in estimate_ids or a.bid_id not in match_map:
            raise ValueError("Allowance confirmation references an unknown bid or owner estimate.")
    for c in inputs.price_confirmations:
        if c.bid_id not in match_map:
            raise ValueError("Price confirmation references an unknown bid.")
    seen_approval, approved_cells, stale_approvals = set(), set(), []
    for a in inputs.interpretation_approvals:
        key = (a.bid_id, a.scope_item_id)
        if key not in pairs or key in seen_approval:
            raise ValueError("Interpretation approval references an unknown or duplicate cell.")
        seen_approval.add(key)
        # Valid only for exactly what the reviewer saw; otherwise the evidence must be reviewed again.
        if a.fingerprint and a.fingerprint == pairs[key].interpretation_fingerprint:
            approved_cells.add(key)
        else:
            stale_approvals.append(f"{a.bid_id}/{a.scope_item_id}")
    # Specification coverage: the baseline the bids are compared against.
    bid_doc_ids = {b.document_id for b in bids}
    spec_docs = [d for d in documents if d.id not in bid_doc_ids]
    fingerprint = scope_fingerprint(scope)
    approval = inputs.baseline_approval
    baseline_ok = approval is not None and approval.scope_fingerprint == fingerprint
    unread_spec = unread_spec_pages(spec_docs)
    missing_clauses = uncovered_clauses(spec_docs, scope)
    spec_blockers, spec_unresolved = [], False
    if unread_spec and not (baseline_ok and approval.unread_pages_reviewed):
        spec_unresolved = True
        spec_blockers.append(f"Specification page(s) {', '.join(unread_spec)} could not be read; requirements on them "
                             "may be missing from the comparison. Review them (OCR/manual) and approve the baseline.")
    if missing_clauses and not baseline_ok:
        spec_blockers.append(f"{len(missing_clauses)} requirement-like specification clause(s) are not in the extracted "
                             "requirement list (e.g. " + missing_clauses[0] + "). Add them or approve the baseline as complete.")
    eval_date = inputs.evaluation_date
    adjustments = []
    totals = []
    for b in bids:
        doc = docs[b.document_id]
        vendor_facts = [f for f in b.facts if f.kind == "vendor" and usable(checks[f.id])]
        vendor = vendor_facts[0].value_text if vendor_facts else f"Unverified vendor ({b.id})"
        blockers = list(b.issues) + list(doc.issues) + list(scope_issues) + spec_blockers
        blockers += [f"{u.id}: unread-page dependency failed verification." for u in b.unread_dependencies if not usable(checks[u.id])]
        native, cur, tax, raw_branches, options, price_issues = price_view(b, checks, inputs)
        price_state, price_reason, settled = "verified" if native is not None else "missing", "", set()
        facts_by_id = {f.id: f for f in b.facts}
        confirmation = next((c for c in reversed(inputs.price_confirmations) if c.bid_id == b.id), None)
        if native is None and confirmation is not None:
            match = next((br for br in raw_branches if br["status"] in CONFIRMABLE and br["native_amount"] == confirmation.amount
                          and br["native_currency"] == confirmation.currency), None)
            native, cur, price_state = confirmation.amount, confirmation.currency, "confirmed"
            price_issues = [i for i in price_issues if not i.startswith(NO_TOTAL)]
            price_reason = f"Confirmed by {confirmation.confirmed_by}: {confirmation.reason}"
            tax = "unknown"
            if match is not None:
                settled = set(match["fact_ids"])
                # A tax label is trusted only where its own check passed; otherwise the basis confirmation decides.
                labels = {facts_by_id[i].tax_basis for i in settled if i in facts_by_id}
                if len(labels) == 1 and all(usable(checks[i]) for i in settled if i in facts_by_id):
                    tax = labels.pop()
            else:
                price_issues.append(f"Reviewer-entered price {cur} {native:,} does not match any amount extracted from this "
                                    "bid; check it against the quote.")
            raw_branches.append(dict(label="Reviewer-confirmed price", status="confirmed", native_amount=native,
                                     native_currency=cur, fact_ids=list(confirmation.fact_ids or settled), reason=price_reason))
        elif native is None:
            open_branch = next((br for br in raw_branches if br["status"] in CONFIRMABLE), None)
            gross_only = any(br["status"] == "gross" for br in raw_branches)
            if open_branch is not None or gross_only or any(checks[f.id].amount_valid for f in b.facts):
                price_state = "needs_confirmation"
            if open_branch is not None and open_branch["status"] == "conflicting":
                price_reason = "The bid states different totals; ask the supplier which one governs, then confirm it."
            elif open_branch is not None:
                price_reason = open_branch["reason"]
            elif gross_only:
                price_reason = "Only a tax-inclusive total is stated; enter the ex-tax amount after checking with the supplier."
            else:
                price_reason = next((i for i in price_issues if not i.startswith(NO_TOTAL)),
                                    "No package total or price lines were found in this bid.")
        else:
            page = next((facts_by_id[i].source.page_index for br in raw_branches if br["status"] == "current"
                         for i in br["fact_ids"] if i in facts_by_id), None)
            price_reason = (f"Stated total on page {page}; amount, currency and tax wording checked against the quote."
                            if page else "Stated total checked against the quote.")
        blockers += [f"{f.id} (page {f.source.page_index}) failed verification: "
                     f"{plain_issue(checks[f.id].issues[0]) if checks[f.id].issues else 'check failed'}."
                     for f in b.facts if not usable(checks[f.id]) and f.id not in settled]
        blockers += price_issues
        base, fx_note = convert(native, cur, inputs)
        if native is not None and base is None:
            blockers.append(f"Quoted in {cur}; an explicitly approved {cur}→{inputs.currency} rate is required.")
            price_reason += f" Approve a {cur}→{inputs.currency} rate to compare it."
        if base is not None and base < 0:
            base = None
        if base is None:
            blockers.append("A unique verified package total in the comparison currency is unavailable.")
        if tax == "unknown" and base is not None and not inputs.basis_confirmed:
            blockers.append("The tax basis of the package total is not stated in the evidence.")
        if not vendor_facts:
            blockers.append("Vendor name needs source verification.")
        if not inputs.basis_confirmed:
            blockers.append("Confirm a common quantity, tax, freight and currency basis.")
        eligibility = "eligible"
        if any(not p.readable for p in doc.pages):
            eligibility = "unresolved"
        if must_scope_issue or spec_unresolved:
            eligibility = "unresolved"
        # Validity/expiry as of the recorded evaluation date.
        if eval_date is not None:
            for f in b.facts:
                if f.kind not in ("date", "numeric", "text") or not usable(checks[f.id]) or f.offer_basis == "superseded":
                    continue
                linked = [by_id[r] for r in f.requirement_ids if by_id[r].expected_date is not None]
                if linked or re.search(r"valid|expir", normalize(f.attribute + " " + f.source.quote)):
                    d = validity_date(f)
                    if d is not None and d < eval_date:
                        blockers.append(f"Quotation expired on {d.isoformat()} (evaluation date {eval_date.isoformat()}); "
                                        "renewal is required before award.")
                        eligibility = "unresolved"
        groups, gaps, evidence_blocked = {}, [], []
        assumption = False
        need = {}
        for s in scope:
            c = pairs[b.id, s.id]
            if c.issues:
                blockers.extend(f"{s.id}: {i}" for i in c.issues)
            if s.must_have and c.compliance_status == "deviates" and not c.issues:
                eligibility = "ineligible"
                blockers.append(f"{s.id}: fails a must-have requirement.")
            elif s.must_have and (c.compliance_status == "unknown" or c.issues) and eligibility != "ineligible":
                eligibility = "unresolved"
            unread = any(i.startswith("Governing terms are on unreadable page") for i in c.issues) and not c.human_reviewed
            needs_cost = cost_bearing(s) and c.scope_status != "included" and not unread
            if unread:
                evidence_blocked.append(s.id)
            if c.compliance_status == "unknown" and not needs_cost:
                blockers.append(f"{s.id}: compliance is unresolved.")
            if c.compliance_status == "deviates" and c.scope_status == "included":
                blockers.append(f"{s.id}: offered value deviates; a price adjustment cannot repair compliance.")
            if c.compliance_status == "deviates" and not cost_bearing(s) and not s.must_have and c.scope_status != "included":
                blockers.append(f"{s.id}: commercial/technical deviation; not repairable by a price estimate.")
            need[s.id] = needs_cost
            if (b.id, s.id) in adjustment_lookup and not needs_cost:
                raise ValueError(f"{s.id}: adjustments apply only to missing, excluded or qualified cost-bearing scope.")
        covered = set()
        for e in inputs.owner_estimates:
            affected = [sid for sid in e.scope_item_ids if need[sid]]
            if not affected:
                continue
            # Evidence must establish the gap. "Not found in extraction" is not an
            # exclusion, so a standing owner estimate is not applied to it.
            unproven = [sid for sid in affected if pairs[b.id, sid].absence_basis == "not_extracted"
                        and not pairs[b.id, sid].human_reviewed]
            if unproven:
                blockers.append(f"{e.id}: {', '.join(unproven)} not found in extraction; verify the bid before applying "
                                f"the {e.label} estimate.")
                continue
            if any((b.id, sid) in adjustment_lookup for sid in affected):
                raise ValueError(f"{e.id}: a direct adjustment and an owner estimate both price the same {b.id} scope.")
            confirmed = next((a for a in inputs.allowance_confirmations if a.bid_id == b.id and a.estimate_id == e.id), None)
            evidence = [f for f in b.facts if usable(checks[f.id]) and is_allowance(f)
                        and set(f.requirement_ids) & set(e.scope_item_ids)]
            if evidence and confirmed is None:
                shown = ", ".join(f"{allowance_amount(f) or 'amount in quote'} ({f.id}, p{f.source.page_index})" for f in evidence)
                blockers.append(f"{e.id}: evidence shows an included allowance ({shown}); confirm it before applying "
                                f"the {e.label} estimate.")
                continue
            included = confirmed.amount if confirmed else Decimal(0)
            assumption = True
            covered.update(affected)
            groups[e.id] = Adjustment(id=f"adj_{b.id}_{e.id}", bid_id=b.id, scope_item_ids=affected, pricing_group=e.id,
                                      amount=e.amount, included_allowance=included, net_delta=e.amount - included,
                                      reason=f"{e.label}: owner estimate {e.id} ({e.provenance}; approved by {e.approved_by})"
                                             + (f"; included allowance confirmed: {confirmed.reason}" if confirmed else ""),
                                      actor=inputs.actor)
        for s in scope:
            if not need[s.id] or s.id in covered:
                continue
            a = adjustment_lookup.get((b.id, s.id))
            if a is None:
                gaps.append(s.id)
                continue
            assumption = True
            if a.pricing_group in groups:
                prior = groups[a.pricing_group]
                if prior.amount != a.amount or prior.included_allowance != a.included_allowance:
                    raise ValueError("Overlapping pricing groups have inconsistent amounts; review the allocation.")
                prior.scope_item_ids.append(s.id)
            else:
                groups[a.pricing_group] = Adjustment(id=f"adj_{b.id}_{len(groups)+1}", bid_id=b.id, scope_item_ids=[s.id],
                                                     pricing_group=a.pricing_group, amount=a.amount,
                                                     included_allowance=a.included_allowance,
                                                     net_delta=a.amount - a.included_allowance, reason=a.reason, actor=inputs.actor)
        adjustments.extend(groups.values())
        net = sum((a.net_delta for a in groups.values()), Decimal(0))
        subtotal = base + net if base is not None else None
        if subtotal is not None and subtotal < 0:
            raise ValueError("Adjustments cannot create a negative comparison total.")
        if gaps:
            blockers.append("Unpriced scope gaps: " + ", ".join(gaps))
        if evidence_blocked:
            blockers.append("Unread governing terms (OCR/manual review) for: " + ", ".join(evidence_blocked))
        if assumption:
            blockers.append("Comparison uses user estimates; confirm scope and replacement assumptions.")
        if eligibility == "unresolved":
            blockers.append("Eligibility is unresolved: a must-have requirement, unreadable page or validity issue needs review.")
        branches = []
        for br in raw_branches:
            amt, _ = convert(br["native_amount"], br["native_currency"], inputs)
            branches.append(PriceBranch(**br, amount=amt,
                                        subtotal=(amt + net) if amt is not None and br["status"] in ("current", "conflicting", "line_sum", "confirmed") else None))
        complete = subtotal if not blockers and not gaps else None
        scenario = subtotal if assumption and not gaps and base is not None and inputs.basis_confirmed else None
        totals.append(BidTotal(bid_id=b.id, vendor=vendor, currency=inputs.currency, base=base, known_adjustments=net,
                               known_subtotal=subtotal, complete_adjusted_total=complete, scenario_total=scenario,
                               unpriced_gaps=gaps, eligible=eligibility == "eligible", blockers=list(dict.fromkeys(blockers)),
                               eligibility=eligibility, native_currency=cur or "", native_base=native, fx_note=fx_note,
                               tax_basis=tax, price_branches=branches, excluded_options=options,
                               evidence_blocked=evidence_blocked, price_state=price_state,
                               price_reason=price_reason.strip(), notes=list(dict.fromkeys(b.commercial_issues))))
    open_totals = [t for t in totals if t.eligibility != "ineligible"]
    eligible_totals = [t for t in totals if t.eligibility == "eligible"]
    open_ids = {t.bid_id for t in open_totals}
    unresolved = any(t.eligibility == "unresolved" for t in totals) or \
        any(t.known_subtotal is None or t.unpriced_gaps for t in open_totals)
    critical_unknown = any(c.bid_id in open_ids and (c.issues or (c.compliance_status == "unknown"
                           and by_id[c.scope_item_id].category in ("technical", "schedule"))) for c in matrix)
    candidates = sorted((t for t in eligible_totals if t.known_subtotal is not None and not t.unpriced_gaps), key=lambda t: t.known_subtotal)
    blockers = list(dict.fromkeys(i for t in open_totals for i in t.blockers))
    candidate = None
    status = "withheld"
    reasons = ["No defensible ordering: resolve missing costs, evidence or eligibility first."]
    threats, own_unknown = [], False
    if candidates:
        best = candidates[0]
        crit = lambda c: c.issues or (c.compliance_status == "unknown"
                                       and (by_id[c.scope_item_id].must_have
                                            or by_id[c.scope_item_id].category in ("technical", "schedule")))
        own_unknown = any(c.bid_id == best.bid_id and crit(c) for c in matrix)
        # Unknown costs only add to a bid, so an open bid whose verified known subtotal is already
        # above the candidate cannot undercut it. Any other unresolved or unpriced open bid might.
        threats = [t for t in open_totals if t.bid_id != best.bid_id
                   and (t.eligibility == "unresolved" or t.unpriced_gaps or t.known_subtotal is None
                        or any(c.bid_id == t.bid_id and crit(c) for c in matrix))
                   and (t.known_subtotal is None or t.known_subtotal < best.known_subtotal)]
    if candidates and own_unknown:
        reasons = [f"{candidates[0].vendor} is the lowest complete eligible bid, but it still has unresolved "
                   "technical/schedule evidence."]
    elif candidates and threats:
        reasons = ["No defensible ordering: these open bids could still be lower once resolved: "
                   + ", ".join(t.vendor for t in threats) + "."]
    elif candidates:
        candidate = candidates[0]
        status = "preferred" if inputs.basis_confirmed and all(not t.blockers for t in eligible_totals) else "provisional"
        reasons = [f"{candidate.vendor} has the lowest known comparison total among eligible complete bids on the stated basis."]
        others = [t for t in open_totals if t.bid_id != candidate.bid_id and t.eligibility != "eligible"]
        if others:
            reasons.append("Unresolved bids whose known subtotal already exceeds this candidate: "
                           + ", ".join(t.vendor for t in others) + ".")
        if not inputs.basis_confirmed:
            reasons.append("The common quantity, tax, freight and currency basis is not yet confirmed by a reviewer.")
        if len(candidates) > 1 and candidate.known_subtotal is not None:
            margin = candidates[1].known_subtotal - candidate.known_subtotal
            if margin <= max(Decimal(1), candidate.known_subtotal * Decimal("0.03")):
                status = "provisional"
                blockers.append("Top eligible comparison totals are within 3%; review estimate sensitivity.")
        if status == "provisional":
            reasons.append("This candidate is conditional on the listed assumptions and confirmations.")
    elif not open_totals:
        reasons = ["Every bid fails at least one must-have requirement."]
    # Review gates: located quotes alone never clear a preferred outcome.
    gates = []
    if approval is None:
        gates.append("Approve the requirement baseline: check each requirement's comparator, value and unit "
                     "against the specification, and that no requirement is missing.")
    elif not baseline_ok:
        gates.append("The requirement list changed after the baseline was approved; approve it again.")
    review_cells = critical_semantic_cells(scope, matrix, candidate.bid_id if candidate else None)
    pending_cells = [c for c in review_cells if not c.human_reviewed and (c.bid_id, c.scope_item_id) not in approved_cells]
    if pending_cells:
        stale = [f"{c.bid_id}/{c.scope_item_id}" for c in pending_cells if f"{c.bid_id}/{c.scope_item_id}" in stale_approvals]
        gates.append("Confirm that the evidence supports these material matches (quote located, meaning not machine-"
                     "checked): " + ", ".join(f"{c.bid_id}/{c.scope_item_id}" for c in pending_cells) + "."
                     + (f" Earlier approval no longer matches the requirement or evidence for: {', '.join(stale)}." if stale else ""))
    if status == "preferred" and gates:
        status = "provisional"
        reasons.append("Not preferred until a reviewer clears the open review gates.")
    all_checks = list(checks.values())
    evidence_rate = sum(usable(c) for c in all_checks) / max(1, len(all_checks))
    resolved_rate = sum(c.compliance_status != "unknown" and not c.issues for c in matrix) / len(matrix)
    review_total = 1 + len(review_cells)
    review_rate = (int(baseline_ok) + len(review_cells) - len(pending_cells)) / review_total
    # An evidence readiness indicator, deliberately not a calibrated probability. It cannot reach 1.0
    # while the baseline or critical interpretations are unreviewed.
    score = round((evidence_rate + resolved_rate + review_rate) / 3, 3)
    decision = Decision(status=status, candidate_bid_id=candidate.bid_id if candidate else None, reasons=reasons,
                        blockers=blockers, score=score, needs_human_review=status != "preferred" or bool(gates),
                        review_gates=gates, scope_fingerprint=fingerprint)
    questions = []
    for c in matrix:
        if c.scope_status != "included" or c.compliance_status != "meets" or c.issues:
            s = by_id[c.scope_item_id]
            questions.append({"bid_id": c.bid_id, "scope_item_id": s.id,
                              "question": f"Please confirm {s.description}; our comparison shows {c.scope_status} / {c.compliance_status}. Provide the governing clause and any price or schedule impact.",
                              "evidence_ids": ", ".join(c.evidence_ids), "spec_page": str(s.source.page_index)})
    for t in totals:
        if any(br.status in ("conflicting", "line_sum") for br in t.price_branches):
            questions.append({"bid_id": t.bid_id, "scope_item_id": "PRICE",
                              "question": "Please reconcile your package price: " + "; ".join(
                                  f"{br.label} {br.native_currency} {br.native_amount:,}" for br in t.price_branches
                                  if br.status in ("current", "conflicting", "line_sum")) + ". Confirm the binding ex-tax total.",
                              "evidence_ids": ", ".join(i for br in t.price_branches for i in br.fact_ids), "spec_page": ""})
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


def describe_precedence(p) -> str:
    r = precedence_record(p)
    scope = "all terms" if r["subjects"] == "all" else ("only " + ", ".join(sorted(r["subjects"])) if r["subjects"]
                                                          else "nothing identifiable")
    exempt = f", except {', '.join(sorted(r['excluded']))}" if r["excluded"] else ""
    return f'{p.id} replaces {scope}{exempt} ("{p.source.quote[:100]}")'


def interpretation_fingerprint(s: ScopeItem, b: Bid, doc: Document, c: Cell) -> str:
    """What a reviewer approved: requirement content, supplier document, linked evidence and copied
    values, and the scope/compliance reading. Any change reopens review."""
    linked = sorted((f.id, f.source.quote, f.source.page_index, f.value_text, f.unit, f.scope_status, f.offer_basis,
                     f.assertion, f.context.quote if f.context else "") for f in b.facts if f.id in c.evidence_ids)
    payload = {"requirement": s.model_dump(mode="json"), "document": doc.sha256, "evidence": linked,
               "interpretation": [c.scope_status, c.compliance_status, c.support]}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def interpretation_approval(report: Report, bid_id: str, scope_item_id: str, approved_by: str, reason: str):
    """An approval of exactly what the report currently shows for this cell."""
    from .schemas import InterpretationApproval
    c = next(c for c in report.matrix if c.bid_id == bid_id and c.scope_item_id == scope_item_id)
    return InterpretationApproval(bid_id=bid_id, scope_item_id=scope_item_id, approved_by=approved_by, reason=reason,
                                  fingerprint=c.interpretation_fingerprint)


def critical_semantic_cells(scope: list[ScopeItem], matrix: list[Cell], bid_id: str | None) -> list[Cell]:
    """Must-have or cost-bearing presence requirements a bid 'meets' only through a semantic match of evidence."""
    if bid_id is None:
        return []
    by_id = {s.id: s for s in scope}
    # Financially material scope needs the same review as must-haves: missing installation changes the comparison.
    return [c for c in matrix if c.bid_id == bid_id and (by_id[c.scope_item_id].must_have or cost_bearing(by_id[c.scope_item_id]))
            and criterion(by_id[c.scope_item_id]) == "present" and c.compliance_status == "meets"]


def recalculate(report: Report, inputs: ComparisonInputs, scope: list[ScopeItem] | None = None) -> Report:
    scope = scope or report.scope
    ids = {s.id for s in scope}
    removed = {s.id for s in report.scope} - ids
    if removed and any(set(f.requirement_ids) & removed for b in report.bids for f in b.facts):
        raise ValueError(f"Requirements {sorted(removed)} have linked supplier evidence; mark them not must-have "
                         "instead of deleting them.")
    # Reviewer-added requirements start with no linked evidence in every bid (not_extracted, never 'excluded').
    matches = [BidMatches(bid_id=bm.bid_id, matches=[m for m in bm.matches if m.scope_item_id in ids]
                          + [Match(scope_item_id=s.id, fact_ids=[]) for s in scope
                             if s.id not in {m.scope_item_id for m in bm.matches}])
               for bm in report.matches]
    return build_report(report.documents, scope, report.bids, matches, inputs,
                        project=report.project, mode=report.mode, previous=report)


def is_allowance(f: Fact) -> bool:
    return f.offer_basis != "superseded" and (f.price_role == "allowance" or f.offer_basis == "allowance"
                                              or f.qualification == "allowance")


_MONEY = re.compile(r"(inr|usd|eur|gbp|₹|€|£)\s*(-?[\d,]+(?:\.\d+)?(?:\s*(?:lakh|crore|million))?)")


def allowance_amount(f: Fact) -> str | None:
    """'INR 200,000' from a price fact, or the first currency amount in an allowance quote."""
    if f.kind == "price":
        try:
            return f"{f.unit.upper()} {parse_number(f.value_text):,}"
        except ValueError:
            return None
    m = _MONEY.search(normalize(f.source.quote))
    if not m:
        return None
    try:
        code = {"₹": "INR", "€": "EUR", "£": "GBP"}.get(m.group(1), m.group(1).upper())
        return f"{code} {parse_number(m.group(2)):,}"
    except ValueError:
        return None


def allowance_suggestions(report: Report) -> list[dict]:
    """Evidence-backed allowances a reviewer may confirm. Never applied automatically."""
    out = []
    for b in report.bids:
        for f in b.facts:
            if is_allowance(f) and usable(report.checks[f.id]):
                text = allowance_amount(f)
                out.append({"bid_id": b.id, "fact_id": f.id, "scope_item_ids": list(f.requirement_ids),
                            "amount": Decimal(text.split(" ", 1)[1].replace(",", "")) if text else None,
                            "currency": text.split(" ")[0] if text else "",
                            "page": f.source.page_index, "quote": f.source.quote})
    return out


PRICE_STATE_LABELS = {"verified": "Price verified", "confirmed": "Price confirmed by reviewer",
                      "needs_confirmation": "Price needs your confirmation", "missing": "No price found"}


def price_confirmation_rows(report: Report) -> list[dict]:
    """Bids whose price a reviewer can confirm, prefilled with the amount the bid states or implies."""
    prior = {c.bid_id: c for c in report.inputs.price_confirmations}
    rows = []
    for t in report.totals:
        if t.price_state not in ("needs_confirmation", "confirmed"):
            continue
        branch = next((b for b in t.price_branches if b.status in CONFIRMABLE), None)
        done = prior.get(t.bid_id)
        rows.append({"bid_id": t.bid_id,
                     "fact_ids": ",".join(done.fact_ids if done else branch.fact_ids if branch else []),
                     "Supplier": t.vendor,
                     "Status": "Confirmed" if done else "Needs confirmation",
                     "Why": (branch.reason if branch and branch.reason else t.price_reason) if done else t.price_reason,
                     # With conflicting totals the reviewer types the governing amount; nothing is pre-picked.
                     "Amount": float(done.amount) if done else float(branch.native_amount)
                     if branch and branch.status != "conflicting" else None,
                     "Currency": done.currency if done else branch.native_currency if branch else (t.native_currency or report.inputs.currency),
                     "Confirm": done is not None,
                     "Note": done.reason if done else ""})
    return rows


def price_verification_rate(report: Report) -> dict:
    """Share of bids whose comparison price is verified (or reviewer-confirmed); a regression metric."""
    states = [t.price_state for t in report.totals]
    counts = {s: states.count(s) for s in PRICE_STATE_LABELS}
    n = max(1, len(states))
    return {"counts": counts, "verified_rate": round(counts["verified"] / n, 3),
            "priced_rate": round((counts["verified"] + counts["confirmed"]) / n, 3)}
