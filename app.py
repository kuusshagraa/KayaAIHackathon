from __future__ import annotations

import html
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from bidlevel.engine import recalculate
from bidlevel.evidence import page_image
from bidlevel.export import workbook_bytes
from bidlevel.ingest import Store
from bidlevel.pipeline import analyze_registered, demo
from bidlevel.provider import create_provider, default_model, configured_provider
from bidlevel.schemas import AdjustmentInput, ComparisonInputs, Override
from bidlevel.verify import usable

load_dotenv()
st.set_page_config(page_title="BidLevel · Procurement workspace",page_icon="◈",layout="wide",initial_sidebar_state="expanded")
st.markdown("""<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&display=swap');
html,body,[class*="css"]{font-family:'DM Sans',sans-serif}
.block-container{padding-top:4.5rem;max-width:1500px;padding-bottom:3rem}
[data-testid="stSidebar"]{background:#152c42;color:#e5edf5}
[data-testid="stSidebar"] h1,[data-testid="stSidebar"] h2,[data-testid="stSidebar"] h3,[data-testid="stSidebar"] p,
[data-testid="stSidebar"] label,[data-testid="stSidebar"] .stCaption{color:#e5edf5!important}
[data-testid="stSidebar"] [data-testid="stRadio"] label p{color:#e5edf5!important}
[data-testid="stSidebar"] button{background:#eef5f8;border:1px solid #c4d3dc;color:#172c43!important}
[data-testid="stSidebar"] button p{color:#172c43!important}
[data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] p{color:#172c43!important}
.brand{font-size:28px;font-weight:700;letter-spacing:-1px;color:white}.brand span{color:#65d4b7}
.eyebrow{font-size:11px;font-weight:700;letter-spacing:1.8px;color:#648090;text-transform:uppercase;margin-bottom:9px}
.hero-title{font-size:34px;font-weight:700;letter-spacing:-1.2px;color:#172c43;margin:0 0 7px}
.subtle{font-size:14px;color:#698091;line-height:1.6}
.decision{border:1px solid #d8e4e3;border-left:5px solid #199781;border-radius:12px;background:#fff;padding:24px 27px;margin:20px 0}
.decision.amber{border-left-color:#cf952e}.decision.red{border-left-color:#b26762}
.decision .label{font-size:11px;letter-spacing:1.5px;text-transform:uppercase;font-weight:700;color:#7b8390}
.decision h2{font-size:25px;margin:8px 0;color:#172c43;font-weight:600}
.decision p{font-size:14px;color:#627586;margin:0;line-height:1.6}
.pill{display:inline-block;padding:5px 11px;font-size:11px;letter-spacing:.5px;border-radius:30px;background:#e8f2ef;color:#147d73;font-weight:700}
.pill.amber{background:#fff1d4;color:#936215}.pill.red{background:#f9e7e5;color:#a54e46}
.vendor{background:#fff;border:1px solid #dfe6eb;border-radius:12px;padding:20px;min-height:222px;margin-bottom:14px}
.vendor h3{font-size:16px;margin:10px 0 15px;font-weight:600;color:#172c43}
.vendor .amount{font-size:27px;font-weight:700;letter-spacing:-.8px;color:#172c43;margin:2px 0}
.vendor .label{font-size:11px;text-transform:uppercase;letter-spacing:1px;color:#7a8d9d}
.vendor .detail{font-size:12px;color:#75899b;margin-top:11px;line-height:1.8}
[data-testid="stMetric"]{background:#fff;border:1px solid #e0e7ec;border-radius:10px;padding:15px 19px}
[data-testid="stMetricValue"]{font-size:25px}
.stTabs [data-baseweb="tab-list"]{gap:28px;background:transparent;border-bottom:1px solid #dfe6ec}
.stTabs [data-baseweb="tab"]{font-weight:600;font-size:13px;padding-top:12px;padding-bottom:12px}
div[data-testid="stVerticalBlockBorderWrapper"]{border-radius:12px}
#MainMenu,footer{visibility:hidden}
</style>""",unsafe_allow_html=True)


def esc(value): return html.escape(str(value))


def money(value, currency="INR"):
    if value is None:return "Unknown"
    if currency=="INR":return f"₹{Decimal(value)/Decimal(100000):,.2f} L"
    return f"{currency} {Decimal(value):,.2f}"


store=Store()
if "report" not in st.session_state:
    st.session_state.report=demo(store)
report=st.session_state.report

with st.sidebar:
    st.markdown('<div class="brand">◈ Bid<span>Level</span></div><p style="color:#a1b4c6;font-size:12px;margin-top:5px">PROCUREMENT INTELLIGENCE</p>',unsafe_allow_html=True)
    st.divider()
    workspace=st.radio("Workspace",["Sample comparison","Analyze your PDFs"],label_visibility="collapsed")
    if workspace=="Sample comparison":
        st.markdown("### Data Center Alpha")
        st.caption("480 V switchgear · 3 suppliers")
        st.caption("Fictional PDFs with fixture extraction. No AI calls or real supplier data.")
        if st.button("↻ Reset sample comparison",width="stretch"):
            st.session_state.report=demo(store)
            st.rerun()
        if st.button("Try an unpriced warranty gap",width="stretch"):
            st.session_state.report=demo(store,priced_warranty=False)
            st.rerun()
        with st.expander("Download sample PDFs"):
            for p in sorted((Path(__file__).parent/"data/demo").glob("*.pdf")):
                st.download_button(p.stem.replace("-"," ").title(),p.read_bytes(),file_name=p.name,mime="application/pdf",key=f"sample-{p.name}")
    else:
        st.markdown("### New comparison")
        st.caption("Digital PDFs · one package · 2–8 bids")
        spec_file=st.file_uploader("Project specification",type="pdf",key="spec-upload")
        bid_files=st.file_uploader("Supplier bids",type="pdf",accept_multiple_files=True,key="bid-upload")
        provider_name=st.selectbox("AI provider",["gemini","claude"],index=0 if configured_provider()=="gemini" else 1,
                                   format_func=lambda x:"Google Gemini" if x=="gemini" else "Anthropic Claude")
        model=st.text_input("Model",default_model(provider_name),key=f"model-{provider_name}")
        key_env="GEMINI_API_KEY" if provider_name=="gemini" else "ANTHROPIC_API_KEY"
        api_key=st.text_input(f"{'Gemini' if provider_name=='gemini' else 'Claude'} API key (this session only)",type="password",
                              help=f"Or set {key_env} in .env. Keys are not saved in reports.",key=f"api-key-{provider_name}")
        if provider_name=="gemini":
            st.link_button("Get a Gemini API key", "https://aistudio.google.com/apikey")
            st.caption("For zero-cost testing, use an eligible free-tier project/model without paid billing. Quotas apply; the app cannot detect your billing tier. Free-tier data may be used to improve Google's products.")
        currency=st.selectbox("Comparison currency",["INR","USD","EUR","GBP"])
        basis=st.checkbox("I confirm the same quantity, tax and freight basis",help="Check the uploaded terms first. Unresolved extracted commercial issues still require review.")
        st.caption(f"Live extraction sends PDF text to {'Google' if provider_name=='gemini' else 'Anthropic'}. Scanned pages are flagged; OCR is not included. No automatic provider/model fallback.")
        if st.button("Analyze bids",type="primary",width="stretch",disabled=not(spec_file and 2<=len(bid_files)<=8)):
            try:
                with create_provider(provider_name,api_key or None,model) as provider, st.status("Preparing comparison…",expanded=True) as status:
                    spec_doc=store.register(spec_file.name,spec_file.getvalue())
                    docs=[store.register(f.name,f.getvalue()) for f in bid_files]
                    def progress(message):
                        status.update(label=message)
                        st.write(message)
                    new_report=analyze_registered(spec_doc.id,[d.id for d in docs],ComparisonInputs(currency=currency,basis_confirmed=basis),provider,store,progress)
                    st.session_state.report=new_report
                    status.update(label="Comparison ready for review",state="complete",expanded=False)
                st.rerun()
            except Exception as exc:
                st.error(f"Analysis could not finish ({type(exc).__name__}). Completed extraction stages are retained locally. Check the model, API access and PDF text.")
                # SDK errors can contain request details; expose only our safe validation errors.
                if isinstance(exc,ValueError):st.caption(str(exc))
    st.divider()
    st.caption("LOCAL PROTOTYPE · v0.1")
    st.caption("A reviewed comparison. Every decision keeps its assumptions and sources.")

header_left,header_right=st.columns([4,1])
with header_left:
    st.markdown('<div class="eyebrow">Workspace / Bid comparisons</div>',unsafe_allow_html=True)
    st.markdown('<div class="hero-title">See what every bid really buys.</div>',unsafe_allow_html=True)
    st.markdown(f'<div class="subtle">{esc(report.project)} &nbsp; · &nbsp; Report v{report.report_version}</div>',unsafe_allow_html=True)
with header_right:
    st.markdown(f'<div style="text-align:right;margin-top:14px"><span class="pill">{"FICTIONAL SAMPLE" if report.mode=="demo" else "LIVE EXTRACTION"}</span></div>',unsafe_allow_html=True)
if report.mode=="demo" and workspace=="Analyze your PDFs":
    st.info("The dashboard below still shows the fictional sample. Upload your specification and bids in the sidebar, then select Analyze bids.")

totals={t.bid_id:t for t in report.totals}
decision=report.decision
candidate=totals.get(decision.candidate_bid_id)
tone="" if decision.status=="preferred" else "amber" if decision.status=="provisional" else "red"
headline=f"{candidate.vendor} · {money(candidate.known_subtotal,report.inputs.currency)}" if candidate else "Resolve the gaps before choosing a supplier"
st.markdown(f'<div class="decision {tone}"><div class="label">Comparison decision &nbsp; <span class="pill {tone}">{esc(decision.status.upper())}</span></div><h2>{esc(headline)}</h2><p>{esc(" ".join(decision.reasons))}</p></div>',unsafe_allow_html=True)

cols=st.columns(4)
cols[0].metric("SUPPLIERS",str(len(report.bids)))
cols[1].metric("REQUIREMENTS",str(len(report.scope)))
cols[2].metric("UNPRICED GAPS",str(sum(len(t.unpriced_gaps) for t in report.totals)))
cols[3].metric("EVIDENCE READINESS",f"{decision.score:.0%}",help="Uncalibrated indicator: mean of source/value pass rate and resolved matrix-cell rate. This is not a probability of correctness.")
st.caption("Evidence readiness is an uncalibrated check-coverage indicator, not a probability that the recommendation is correct.")

overview,review,evidence,exports=st.tabs(["Comparison overview","Review & recalculate","Source evidence","Exports & run details"])

def matrix_rows():
    rows=[]
    for s in report.scope:
        row={"ID":s.id,"Requirement":s.description}
        for t in report.totals:
            c=next(c for c in report.matrix if c.scope_item_id==s.id and c.bid_id==t.bid_id)
            row[t.vendor]=f"{c.scope_status.replace('_',' ')} · {c.compliance_status}"
        rows.append(row)
    return rows

with overview:
    st.write("")
    cards=st.columns(min(4,len(report.totals)))
    for i,t in enumerate(report.totals):
        badge="MUST-HAVE DEVIATION" if not t.eligible else "UNPRICED SCOPE" if t.unpriced_gaps else "ESTIMATED SCENARIO" if t.scenario_total is not None else "COMPLETE" if t.complete_adjusted_total is not None else "NEEDS REVIEW"
        color="red" if not t.eligible else "amber" if t.blockers else ""
        with cards[i%len(cards)]:
            st.markdown(f'<div class="vendor"><span class="pill {color}">{esc(badge)}</span><h3>{esc(t.vendor)}</h3><div class="label">{"Scenario total" if t.scenario_total is not None else "Known subtotal"}</div><div class="amount">{esc(money(t.known_subtotal,t.currency))}</div><div class="detail">Base {esc(money(t.base,t.currency))} &nbsp; + &nbsp; {esc(money(t.known_adjustments,t.currency))} adjustments<br>{esc(str(len(t.unpriced_gaps))+" unpriced gap(s)" if t.unpriced_gaps else "Amounts include only known adjustments")}</div></div>',unsafe_allow_html=True)
    st.markdown("#### Scope & compliance matrix")
    st.caption("Scope tells you what is offered. Compliance tells you whether it meets the specification.")
    st.dataframe(pd.DataFrame(matrix_rows()),hide_index=True,width="stretch")
    left,right=st.columns([1.4,1])
    with left:
        st.markdown("#### Check before award")
        issues=list(dict.fromkeys(issue for t in report.totals for issue in t.blockers))
        if not issues:st.success("No unresolved comparison blockers. A person still makes the award decision.")
        for issue in issues[:12]:st.markdown(f"- {issue}")
        if len(issues)>12:st.caption(f"{len(issues)-12} more issues are included in the exported report.")
    with right:
        st.markdown("#### Questions to move this forward")
        for q in report.clarifications[:4]:
            with st.container(border=True):
                st.caption(f"{totals[q['bid_id']].vendor} · {q['scope_item_id']}")
                st.write(q["question"])

with review:
    st.write("")
    st.markdown("#### Review the assumptions, then recalculate")
    st.caption("These edits update the ledger, decision and exports without new AI calls. Source quotes and original extraction remain unchanged.")
    scope_by_id={s.id:s for s in report.scope}
    old_adj={(a.bid_id,a.scope_item_id):a for a in report.inputs.adjustments}
    edit_rows=[]
    for c in report.matrix:
        if scope_by_id[c.scope_item_id].category in ("service","commercial") and c.scope_status!="included":
            a=old_adj.get((c.bid_id,c.scope_item_id))
            edit_rows.append({"bid_id":c.bid_id,"scope_item_id":c.scope_item_id,"Supplier":totals[c.bid_id].vendor,
                              "Scope":scope_by_id[c.scope_item_id].description,"Estimate":float(a.amount) if a else None,
                              "Included allowance":float(a.included_allowance) if a else 0.0,
                              "Economic group":a.pricing_group if a else c.scope_item_id,
                              "Reason":a.reason if a else ""})
    with st.form(f"review-{report.run_id}-{report.report_version}"):
        actor=st.text_input("Reviewer",report.inputs.actor)
        confirmed=st.checkbox("Common quantity, tax, freight and currency basis confirmed",value=report.inputs.basis_confirmed)
        if edit_rows:
            edited=st.data_editor(pd.DataFrame(edit_rows),hide_index=True,width="stretch",
                                  disabled=["bid_id","scope_item_id","Supplier","Scope"],
                                  column_config={"bid_id":None,"scope_item_id":None,"Estimate":st.column_config.NumberColumn(f"Estimate ({report.inputs.currency})",min_value=0,format="%.2f"),
                                                 "Included allowance":st.column_config.NumberColumn("Already in base",min_value=0,format="%.2f")},key=f"costs-{report.report_version}")
            st.caption("Leave Estimate blank for unknown costs. Shared economic groups are charged once; use the same combined estimate on linked rows. An included allowance is subtracted from the replacement estimate.")
        else:
            edited=pd.DataFrame()
            st.info("No missing or qualified service/commercial scope to price.")
        with st.expander("Requirement criticality"):
            criticality=st.data_editor(pd.DataFrame([{"ID":s.id,"Requirement":s.description,"Must have":s.must_have} for s in report.scope]),
                                       hide_index=True,width="stretch",disabled=["ID","Requirement"],key=f"criticality-{report.report_version}")
            criticality_reason=st.text_input("Reason if changing a must-have flag",help="Changing this policy is audited. It does not change a supplier's offered value.")
        with st.expander("Correct a scope/compliance classification"):
            st.caption("A human correction is logged; failed evidence and unread-page blockers remain visible. This is not an automatic waiver.")
            edit_options=[f"{c.bid_id} / {c.scope_item_id}" for c in report.matrix]
            selected=st.selectbox("Cell to review",["No correction",*edit_options])
            override_scope=st.selectbox("Correct scope",["included","excluded","qualified","not_mentioned"])
            override_compliance=st.selectbox("Correct compliance",["meets","deviates","unknown","not_applicable"])
            override_reason=st.text_input("Correction reason")
        submitted=st.form_submit_button("Apply review & recalculate",type="primary")
    if submitted:
        try:
            adjustment_inputs=[]
            for row in edited.to_dict("records"):
                if pd.notna(row["Estimate"]):
                    adjustment_inputs.append(AdjustmentInput(bid_id=row["bid_id"],scope_item_id=row["scope_item_id"],amount=Decimal(str(row["Estimate"])),
                                                             included_allowance=Decimal(str(row["Included allowance"] or 0)),
                                                             pricing_group=row["Economic group"],reason=row["Reason"]))
            overrides=list(report.inputs.overrides)
            if selected!="No correction":
                bid_id,scope_id=selected.split(" / ")
                overrides=[o for o in overrides if (o.bid_id,o.scope_item_id)!=(bid_id,scope_id)]
                overrides.append(Override(bid_id=bid_id,scope_item_id=scope_id,scope_status=override_scope,compliance_status=override_compliance,reason=override_reason))
            musts={r["ID"]:bool(r["Must have"]) for r in criticality.to_dict("records")}
            changed=any(musts[s.id]!=s.must_have for s in report.scope)
            if changed and len(criticality_reason.strip())<3:raise ValueError("Add a reason for changing requirement criticality.")
            scope=[s.model_copy(update={"must_have":musts[s.id]}) for s in report.scope]
            inputs=ComparisonInputs(currency=report.inputs.currency,basis_confirmed=confirmed,actor=actor,adjustments=adjustment_inputs,overrides=overrides)
            revised=recalculate(report,inputs,scope)
            if changed:revised.audit_events[-1].after["criticality_reason"]=criticality_reason
            store.save(revised)
            st.session_state.report=revised
            st.rerun()
        except (ValueError,InvalidOperation) as exc:st.error(str(exc))
    if report.audit_events:
        st.caption(f"{len(report.audit_events)} review event(s) saved. Latest: {report.audit_events[-1].timestamp} · {report.audit_events[-1].actor}")

with evidence:
    st.write("")
    st.markdown("#### Open the source. Check the interpretation.")
    c1,c2=st.columns(2)
    bid_id=c1.selectbox("Supplier",[b.id for b in report.bids],format_func=lambda x:totals[x].vendor)
    scope_id=c2.selectbox("Requirement",[s.id for s in report.scope],format_func=lambda x:f"{x} · {scope_by_id[x].description}")
    cell=next(c for c in report.matrix if c.bid_id==bid_id and c.scope_item_id==scope_id)
    st.write(f"**{cell.scope_status.replace('_',' ').title()} · Compliance: {cell.compliance_status}**")
    st.caption(cell.rationale)
    sources=[("Specification",scope_by_id[scope_id].source,report.checks[scope_id])]
    facts={f.id:f for b in report.bids for f in b.facts}
    sources += [(fid,facts[fid].source,report.checks[fid]) for fid in cell.evidence_ids]
    if not cell.evidence_ids:
        doc=next(d for d in report.documents if d.id==next(b.document_id for b in report.bids if b.id==bid_id))
        st.warning(f"No supporting statement found in {sum(p.readable for p in doc.pages)} of {len(doc.pages)} extractable pages. This is not proof of absence in unread material.")
    for label,source,check in sources:
        with st.expander(f"{label} · page {source.page_index} · {check.location.replace('_',' ')}",expanded=True):
            doc=next(d for d in report.documents if d.id==source.document_id)
            st.caption(f"{doc.name} · SHA-256 {doc.sha256[:16]}… · Copied value check: {'pass' if check.value_valid else 'review'}")
            st.text(source.quote)
            if check.issues:st.warning("; ".join(check.issues))
            if st.checkbox("Show original PDF page",key=f"page-{report.run_id}-{source.document_id}-{label}-{source.page_index}"):
                png,highlighted=page_image(store.pdf_bytes(source.document_id),source.page_index,source.quote if usable(check) else None)
                st.image(png,caption="Exact source words highlighted" if highlighted else "Original page; no reliable highlight located",width="stretch")

with exports:
    st.write("")
    st.markdown("#### Take the reviewed comparison with you")
    st.caption(f"Both exports are snapshots of run {report.run_id[:8]} · version {report.report_version} · {report.mode} mode.")
    c1,c2,c3=st.columns(3)
    c1.download_button("↓ Excel leveling workbook",workbook_bytes(report),file_name=f"bidlevel-v{report.report_version}.xlsx",mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",width="stretch")
    c2.download_button("↓ Full JSON report",report.model_dump_json(indent=2),file_name=f"bidlevel-v{report.report_version}.json",mime="application/json",width="stretch")
    questions="\n\n".join(f"{totals[q['bid_id']].vendor} / {q['scope_item_id']}\n{q['question']}" for q in report.clarifications)
    c3.download_button("↓ Supplier questions",questions,file_name="supplier-clarifications.txt",width="stretch")
    st.markdown("#### Run details")
    st.json(report.run_stats,expanded=True)
    st.markdown("#### Document coverage")
    st.dataframe(pd.DataFrame([{"Document":d.name,"Pages":len(d.pages),"Extractable pages":sum(p.readable for p in d.pages),
                                "Warnings":"; ".join(d.issues) or "Text extracted; completeness still needs evaluation","SHA-256":d.sha256} for d in report.documents]),hide_index=True,width="stretch")
    st.caption("Prototype limits: no OCR, automatic FX conversion, revision bundles, automatic waiver approval, independent second extraction or calibrated probabilities. Live model interpretation requires review. Fixture results are not accuracy benchmarks.")
