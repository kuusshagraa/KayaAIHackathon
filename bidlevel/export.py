from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from .engine import PRICE_STATE_LABELS
from .schemas import Report


def literal(value):
    text = str(value) if value is not None else "Unknown"
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def workbook_bytes(report: Report) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    vendors = {t.bid_id: t.vendor for t in report.totals}
    spec = {s.id: s.description for s in report.scope}
    summary = wb.create_sheet("Summary")
    for row in [["BidLevel reviewed snapshot", report.project], ["Mode",report.mode], ["Run ID",report.run_id],
                ["Report version",report.report_version], ["Decision",report.decision.status],
                ["Candidate", vendors.get(report.decision.candidate_bid_id, "Withheld")],
                ["Coverage & review completion (not a correctness probability)",report.decision.score],
                ["Important", "Estimates are not supplier quotations. Recalculate in the app after edits."],
                [], ["Supplier","Base","Known adjustments","Known subtotal","Complete total","Scenario total","Unpriced gaps","Eligibility",
                      "Quoted currency","Quoted base","FX basis","Tax basis","Preserved price branches","Unelected options","Unread governing terms",
                      "Price status","Price note","AI notes (unverified, not blocking)"]]:
        summary.append([literal(x) for x in row])
    for t in report.totals:
        summary.append([literal(t.vendor),literal(t.base),literal(t.known_adjustments),literal(t.known_subtotal),
                        literal(t.complete_adjusted_total),literal(t.scenario_total),literal(", ".join(t.unpriced_gaps)),t.eligibility,
                        literal(t.native_currency),literal(t.native_base),literal(t.fx_note),t.tax_basis,
                        literal("; ".join(f"{b.status}: {b.native_currency} {b.native_amount} -> {b.amount} (subtotal {b.subtotal}; {', '.join(b.fact_ids)})" for b in t.price_branches)),
                        literal("; ".join(t.excluded_options)),literal(", ".join(t.evidence_blocked)),
                        PRICE_STATE_LABELS[t.price_state],literal(t.price_reason),literal("; ".join(t.notes))])
    approval = report.inputs.baseline_approval
    summary.append(["Requirement baseline", literal("Approved by " + approval.approved_by)
                    if approval and approval.scope_fingerprint == report.decision.scope_fingerprint else "NOT APPROVED"])
    for gate in report.decision.review_gates:
        summary.append(["Review gate",literal(gate)])
    for issue in report.decision.blockers:
        summary.append(["Review",literal(issue)])
    grid=wb.create_sheet("Leveling Grid")
    grid.append(["Requirement","Description","Supplier","Scope","Compliance","Evidence IDs","Rationale","Issues","Absence basis","Superseded evidence","Unelected alternates","Evidence support"])
    colors={"meets":"D9F0E8","deviates":"F9D9D9","unknown":"FFF0C9","not_applicable":"E9EDF2"}
    for c in report.matrix:
        grid.append([literal(c.scope_item_id),literal(spec[c.scope_item_id]),literal(vendors[c.bid_id]),c.scope_status,c.compliance_status,
                     literal(", ".join(c.evidence_ids)),literal(c.rationale),literal("; ".join(c.issues)),c.absence_basis,
                     literal(", ".join(c.superseded_ids)),literal(", ".join(c.alternate_ids)),c.support])
        grid.cell(grid.max_row,5).fill=PatternFill("solid",fgColor=colors[c.compliance_status])
    evidence=wb.create_sheet("Evidence")
    evidence.append(["ID","Document","SHA-256","Physical page","Exact quote","Location check","Value check","Issues"])
    docs={d.id:d for d in report.documents}
    items=[(s.id,s.source) for s in report.scope]+[(f.id,f.source) for b in report.bids for f in b.facts]
    items+=[(x.id,x.source) for b in report.bids for x in (*b.precedence,*b.unread_dependencies,*b.silence)]
    for identifier,source in items:
        check=report.checks[identifier]
        evidence.append([literal(identifier),literal(docs[source.document_id].name),source.file_hash,source.page_index,literal(source.quote),
                         check.location,check.value_valid,literal("; ".join(check.issues))])
    ledger=wb.create_sheet("Adjustments")
    ledger.append(["Adjustment","Supplier","Scope IDs","Economic group","User estimate","Included allowance","Net delta","Currency","Reason","Actor"])
    for r in report.inputs.fx_rates:
        ledger.append(["FX",literal(f"{r.from_currency}->{r.to_currency}"),"","",literal(r.rate),"","",r.to_currency,literal(r.provenance),literal(r.approved_by)])
    for a in report.adjustments:
        ledger.append([literal(a.id),literal(vendors[a.bid_id]),literal(", ".join(a.scope_item_ids)),literal(a.pricing_group),
                       literal(a.amount),literal(a.included_allowance),literal(a.net_delta),report.inputs.currency,literal(a.reason),literal(a.actor)])
    questions=wb.create_sheet("Clarifications")
    questions.append(["Supplier","Requirement","Question","Evidence IDs","Spec page"])
    for q in report.clarifications:
        questions.append([literal(vendors[q["bid_id"]]),q["scope_item_id"],literal(q["question"]),literal(q["evidence_ids"]),q["spec_page"]])
    info=wb.create_sheet("Run and Audit")
    info.append(["Key","Value"])
    for k,v in report.run_stats.items():info.append([literal(k),literal(v)])
    for d in report.documents:
        info.append([literal(d.name),literal("; ".join(d.issues) or "All pages have extractable text; completeness not guaranteed.")])
    for event in report.audit_events:
        info.append([literal(event.timestamp),literal(f"{event.actor}: {event.action}")])
        info.append(["Before",literal(event.before)])
        info.append(["After",literal(event.after)])
    for ws in wb:
        ws.freeze_panes="A2"
        ws.auto_filter.ref=ws.dimensions
        for cell in ws[1]:
            cell.fill=PatternFill("solid",fgColor="172C43")
            cell.font=Font(color="FFFFFF",bold=True)
        for col in ws.columns:
            letter=col[0].column_letter
            ws.column_dimensions[letter].width=min(65,max(16,max(len(str(c.value or "")) for c in col)+2))
        for row in ws.iter_rows():
            for cell in row:cell.alignment=Alignment(vertical="top",wrap_text=True)
    result=BytesIO();wb.save(result);return result.getvalue()
