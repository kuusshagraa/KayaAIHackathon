from __future__ import annotations

import html
import os
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from bidlevel.engine import (PRICE_STATE_LABELS, allowance_suggestions, cost_bearing, critical_semantic_cells,
                             price_confirmation_rows, recalculate)
from bidlevel.gates import scope_fingerprint, unread_spec_pages
from bidlevel.evidence import page_image
from bidlevel.export import workbook_bytes
from bidlevel.ingest import Store
from bidlevel.pipeline import analyze_registered, demo
from bidlevel.provider import create_provider, default_model, configured_provider
from bidlevel.schemas import (AdjustmentInput, AllowanceConfirmation, BaselineApproval, ComparisonInputs, FxRate,
                              InterpretationApproval, OwnerEstimate, Override, PriceConfirmation, ScopeItem, Source)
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
[data-testid="stSidebar"] [data-testid="stAlert"] p{color:#172c43!important}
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
        if st.button("Open latest completed analysis",width="stretch"):
            try:
                st.session_state.report=store.latest_live_report()
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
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
        eval_day=st.date_input("Evaluation date",date.today(),help="Quotation validity/expiry is judged on this date.")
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
                    new_report=analyze_registered(spec_doc.id,[d.id for d in docs],ComparisonInputs(currency=currency,basis_confirmed=basis,evaluation_date=eval_day),provider,store,progress)
                    st.session_state.report=new_report
                    status.update(label="Comparison ready for review",state="complete",expanded=False)
                st.rerun()
            except Exception as exc:
                # SDK errors can contain request details; expose only our safe validation errors.
                if isinstance(exc,ValueError):
                    st.error(f"Analysis could not finish. {exc}")
                else:
                    st.error(f"Analysis could not finish ({type(exc).__name__}). Check the model, API access and PDF text.")
                st.caption("Any completed bid extraction stages are saved locally. Selecting Analyze bids again starts a new analysis.")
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
cols[3].metric("COVERAGE & REVIEW",f"{decision.score:.0%}",help="Mean of source/value check pass rate, resolved matrix-cell rate and completed review gates (baseline approval, material match confirmations). It measures coverage and review completion, not whether the recommendation is correct.")
st.caption("Coverage & review measures how much was checked and reviewed. It is not a probability that the recommendation is correct.")

def scope_from_rows(rows,original,spec_docs):
    """Typed requirement list from the review editor. Existing rows keep their other fields; new rows need a spec quote."""
    blank=lambda v: v is None or (isinstance(v,float) and pd.isna(v)) or str(v).strip()==""
    old={s.id:s for s in original}
    out,seen=[],set()
    for i,r in enumerate(rows,1):
        if all(blank(r.get(k)) for k in ("ID","Requirement","Spec quote")):continue
        rid=str(r.get("ID") or "").strip() or f"S-R{i:02d}"
        if rid in seen:raise ValueError(f"Requirement ID {rid} is used twice.")
        seen.add(rid)
        if blank(r.get("Requirement")) or blank(r.get("Spec quote")) or blank(r.get("Spec page")):
            raise ValueError(f"{rid}: enter the requirement, its spec page and the exact spec quote.")
        prior=old.get(rid)
        doc=next((d for d in spec_docs if prior and d.id==prior.source.document_id),spec_docs[0] if spec_docs else None)
        if doc is None:raise ValueError("No specification document is registered for this report.")
        value=None if blank(r.get("Value")) else Decimal(str(r["Value"]))
        if prior and prior.expected is not None and value==prior.expected:value=prior.expected  # 65.0 is still 65
        cost=bool(r.get("Cost-bearing"))
        fields=dict(id=rid,description=str(r["Requirement"]).strip(),category=r.get("Category") or "technical",
                    comparator=r.get("Comparator") or ("gte" if value is not None else "present"),expected=value,
                    unit="" if blank(r.get("Unit")) else str(r["Unit"]).strip(),
                    expected_text="" if blank(r.get("Required text")) else str(r["Required text"]).strip(),
                    must_have=bool(r.get("Must have")),
                    source=Source(document_id=doc.id,file_hash=doc.sha256,page_index=int(r["Spec page"]),quote=str(r["Spec quote"]).strip()))
        if prior:
            s=prior.model_copy(update=fields)
            if cost!=cost_bearing(prior):s=s.model_copy(update={"cost_bearing":cost})
        else:
            s=ScopeItem(**fields,cost_bearing=cost)
        out.append(ScopeItem.model_validate(s.model_dump()))
    if not out:raise ValueError("The requirement list cannot be empty.")
    return out

overview,review,evidence,exports=st.tabs(["Comparison overview","Review & recalculate","Source evidence","Exports & run details"])

def matrix_rows():
    fingerprints={(c.bid_id,c.scope_item_id):c.interpretation_fingerprint for c in report.matrix}; approved={(a.bid_id,a.scope_item_id) for a in report.inputs.interpretation_approvals if a.fingerprint and a.fingerprint==fingerprints.get((a.bid_id,a.scope_item_id))}
    # Must-have "meets" that rests only on a semantic match stays visibly unconfirmed until a reviewer approves it.
    pending={(c.bid_id,c.scope_item_id) for b in report.bids for c in critical_semantic_cells(report.scope,report.matrix,b.id)
             if not c.human_reviewed and (c.bid_id,c.scope_item_id) not in approved}
    rows=[]
    for s in report.scope:
        row={"ID":s.id,"Requirement":s.description}
        for t in report.totals:
            c=next(c for c in report.matrix if c.scope_item_id==s.id and c.bid_id==t.bid_id)
            row[t.vendor]=f"{c.scope_status.replace('_',' ')} · {c.compliance_status}"+(" (unconfirmed)" if (c.bid_id,c.scope_item_id) in pending else "")
        rows.append(row)
    return rows

with overview:
    st.write("")
    cards=st.columns(min(4,len(report.totals)))
    for i,t in enumerate(report.totals):
        badge=("MUST-HAVE DEVIATION" if t.eligibility=="ineligible" else "CONFIRM PRICE" if t.price_state=="needs_confirmation"
               else "ELIGIBILITY UNRESOLVED" if t.eligibility=="unresolved"
               else "UNPRICED SCOPE" if t.unpriced_gaps else "ESTIMATED SCENARIO" if t.scenario_total is not None
               else "COMPLETE" if t.complete_adjusted_total is not None else "NEEDS REVIEW")
        color="red" if t.eligibility=="ineligible" else "amber" if t.blockers or t.eligibility=="unresolved" else ""
        native=f"Quoted {t.native_currency} {Decimal(t.native_base):,.2f}" if t.native_base is not None and t.native_currency!=t.currency else ""
        branches=[b for b in t.price_branches if b.status in ("conflicting","line_sum","superseded","gross","needs_confirmation","calculated")]
        extra=" · ".join(filter(None,[native,t.fx_note and "FX approved",
                                      *[f"{'found, unconfirmed' if b.status in ('needs_confirmation','calculated') else b.status.replace('_',' ')}: {b.native_currency} {Decimal(b.native_amount):,.0f}" for b in branches]]))
        state_color={"verified":"#1f7a5a","confirmed":"#1f5f8a","needs_confirmation":"#a86b00","missing":"#b3261e"}[t.price_state]
        why=t.price_reason if len(t.price_reason)<=120 else t.price_reason[:117].rsplit(" ",1)[0]+"…"
        price_line=f'<div style="margin:.35rem 0 .2rem;font-size:.82rem"><b style="color:{state_color}">{esc(PRICE_STATE_LABELS[t.price_state])}</b><br><span style="color:#5b6b7b">{esc(why)}</span></div>'
        with cards[i%len(cards)]:
            st.markdown(f'<div class="vendor"><span class="pill {color}">{esc(badge)}</span><h3>{esc(t.vendor)}</h3><div class="label">{"Scenario total" if t.scenario_total is not None else "Known subtotal"}</div><div class="amount">{esc(money(t.known_subtotal,t.currency))}</div>{price_line}<div class="detail">Base {esc(money(t.base,t.currency))} &nbsp; + &nbsp; {esc(money(t.known_adjustments,t.currency))} adjustments<br>{esc(str(len(t.unpriced_gaps))+" unpriced gap(s)" if t.unpriced_gaps else "Amounts include only known adjustments")}<br>{esc(extra)}</div></div>',unsafe_allow_html=True)
    st.markdown("#### Scope & compliance matrix")
    st.caption("Scope tells you what is offered. Compliance tells you whether it meets the specification.")
    st.dataframe(pd.DataFrame(matrix_rows()),hide_index=True,width="stretch")
    left,right=st.columns([1.4,1])
    with left:
        st.markdown("#### Check before award")
        for gate in decision.review_gates:st.warning(f"Review gate: {gate}")
        issues=list(dict.fromkeys(issue for t in report.totals for issue in t.blockers))
        if not issues and not decision.review_gates:st.success("No unresolved comparison blockers or review gates. A person still makes the award decision.")
        for issue in issues[:12]:st.markdown(f"- {issue}")
        if len(issues)>12:st.caption(f"{len(issues)-12} more issues are included in the exported report.")
        ai_notes=[(t.vendor,n) for t in report.totals for n in t.notes]
        if ai_notes:
            with st.expander(f"AI reviewer notes ({len(ai_notes)}) · unverified, not blocking"):
                st.caption("Remarks the extraction model wrote about each bid. They are not checked against the source and do not affect the decision; "
                           "anything that matters is checked separately from cited evidence above.")
                for vendor,n in ai_notes:st.markdown(f"- **{esc(vendor)}**: {esc(n)}")
    with right:
        st.markdown("#### Questions to move this forward")
        for q in report.clarifications[:4]:
            with st.container(border=True):
                st.caption(f"{totals[q['bid_id']].vendor} · {q['scope_item_id']}")
                st.write(q["question"])

with review:
    st.write("")
    st.markdown("#### Review the assumptions, then recalculate")
    st.caption("These edits update the ledger, decision and exports without new AI calls. Source quotes and original extraction remain unchanged. Nothing here is filled in automatically: unknown costs stay unknown.")
    scope_by_id={s.id:s for s in report.scope}
    old_adj={(a.bid_id,a.scope_item_id):a for a in report.inputs.adjustments}
    edit_rows=[]
    for c in report.matrix:
        if cost_bearing(scope_by_id[c.scope_item_id]) and c.scope_status!="included":
            a=old_adj.get((c.bid_id,c.scope_item_id))
            edit_rows.append({"bid_id":c.bid_id,"scope_item_id":c.scope_item_id,"Supplier":totals[c.bid_id].vendor,
                              "Scope":f"{c.scope_item_id} · {scope_by_id[c.scope_item_id].description}","Status":c.scope_status,
                              "Estimate":float(a.amount) if a else None,
                              "Included allowance":float(a.included_allowance) if a else 0.0,
                              "Economic group":a.pricing_group if a else c.scope_item_id,
                              "Reason":a.reason if a else ""})
    suggestions=allowance_suggestions(report)
    old_conf={(a.bid_id,tuple(a.fact_ids)):a for a in report.inputs.allowance_confirmations}
    with st.expander("Generated requirement IDs (use these to map owner estimates)"):
        st.dataframe(pd.DataFrame([{"ID":s.id,"Requirement":s.description,"Spec page":s.source.page_index,
                                    "Cost-bearing":cost_bearing(s),"Must have":s.must_have,"Spec quote":s.source.quote} for s in report.scope]),
                     hide_index=True,width="stretch")
    with st.form(f"review-{report.run_id}-{report.report_version}"):
        c1,c2=st.columns(2)
        actor=c1.text_input("Reviewer",report.inputs.actor)
        eval_date=c2.date_input("Evaluation date (quote validity is judged on this date)",report.inputs.evaluation_date or date.today())
        confirmed=st.checkbox("Common quantity, tax, freight and currency basis confirmed",value=report.inputs.basis_confirmed)
        st.markdown("##### 1 · Owner-approved estimates")
        st.caption("Enter only estimates the owner has approved. List the generated requirement IDs each estimate covers (e.g. `S-19, S-20` for one combined installation package). Each estimate is charged once per bid, only where that bid's evidence shows the scope excluded, qualified or explicitly not committed. Leave unknown costs out; they remain unpriced gaps.")
        est_rows=[{"ID":e.id,"Label":e.label,"Requirement IDs":", ".join(e.scope_item_ids),"Amount":float(e.amount),
                   "Approved by":e.approved_by,"Provenance":e.provenance} for e in report.inputs.owner_estimates]
        estimates=st.data_editor(pd.DataFrame(est_rows,columns=["ID","Label","Requirement IDs","Amount","Approved by","Provenance"]),
                                 num_rows="dynamic",hide_index=True,width="stretch",key=f"estimates-{report.report_version}",
                                 column_config={"Amount":st.column_config.NumberColumn(f"Amount ({report.inputs.currency})",min_value=0,format="%.2f")})
        st.markdown("##### 2 · Allowances already inside a bid's base price")
        if suggestions:
            st.caption("Found in supplier evidence; not applied until you confirm. Enter the owner-estimate ID it offsets (net = estimate − allowance). An estimate is withheld for a bid whose evidence shows an unconfirmed allowance.")
            conf_rows=[]
            for g in suggestions:
                prior=old_conf.get((g["bid_id"],(g["fact_id"],)))
                conf_rows.append({"bid_id":g["bid_id"],"fact_id":g["fact_id"],"Supplier":totals[g["bid_id"]].vendor,
                                  "Requirements":", ".join(g["scope_item_ids"]),"Evidence":f"p{g['page']}: {g['quote'][:140]}",
                                  "Allowance":float(prior.amount) if prior else (float(g["amount"]) if g["amount"] is not None else None),
                                  "Offsets estimate ID":prior.estimate_id if prior else ""})
            allowances=st.data_editor(pd.DataFrame(conf_rows),hide_index=True,width="stretch",key=f"allow-{report.report_version}",
                                      disabled=["bid_id","fact_id","Supplier","Requirements","Evidence"],
                                      column_config={"bid_id":None,"Allowance":st.column_config.NumberColumn(min_value=0,format="%.2f")})
        else:
            allowances=pd.DataFrame()
            st.caption("No included allowances were found in verified supplier evidence.")
        st.markdown("##### 3 · Approved exchange rates")
        lot_currencies={f.unit.upper() for b in report.bids for f in b.facts
                        if f.kind=="price" and report.checks[f.id].amount_valid and f.unit.upper() in ("INR","USD","EUR","GBP")}
        foreign=sorted(({t.native_currency for t in report.totals if t.native_currency} | lot_currencies) - {report.inputs.currency})
        st.caption(("Bids quoted in " + ", ".join(foreign) + " stay out of the ranking until an approved rate is entered. " if foreign else "")
                   + "Rates are owner inputs with provenance, never inferred from markets or supplier text.")
        fx_rows=[{"From":r.from_currency,"To":r.to_currency,"Rate":float(r.rate),"Approved by":r.approved_by,"Provenance":r.provenance}
                 for r in report.inputs.fx_rates] or [{"From":c,"To":report.inputs.currency,"Rate":None,"Approved by":"","Provenance":""} for c in foreign]
        fx=st.data_editor(pd.DataFrame(fx_rows,columns=["From","To","Rate","Approved by","Provenance"]).astype({"Rate":"float64"}),num_rows="dynamic",hide_index=True,
                          width="stretch",key=f"fx-{report.report_version}",
                          column_config={"Rate":st.column_config.NumberColumn(min_value=0,format="%.4f")})
        st.markdown("##### 4 · Confirm prices the checks could not verify")
        price_rows=price_confirmation_rows(report)
        if price_rows:
            st.caption("An amount was found in the bid, but a label is unclear (for example the tax basis) or the bid states no total and BidLevel added up its price lines. "
                       "These bids never rank until you tick Confirm. Check the amount against the quote first; your name and note are kept in the audit log. "
                       "Bids priced in separate currency lots need an approved rate (section 3) before a combined total appears here.")
            prices=st.data_editor(pd.DataFrame(price_rows).astype({"Amount":"float64","Confirm":"bool"}),hide_index=True,width="stretch",column_order=["Supplier","Amount","Currency","Confirm","Note","Status","Why"],key=f"prices-{report.report_version}",
                                  disabled=["bid_id","fact_ids","Supplier","Status","Why"],
                                  column_config={"bid_id":None,"fact_ids":None,"Why":st.column_config.TextColumn(width="large"),
                                                 "Amount":st.column_config.NumberColumn(min_value=0,format="%.2f"),
                                                 "Currency":st.column_config.SelectboxColumn(options=["INR","USD","EUR","GBP"]),
                                                 "Confirm":st.column_config.CheckboxColumn(),
                                                 "Note":st.column_config.TextColumn("Note (what you checked)")})
        else:
            prices=pd.DataFrame()
            st.caption("Every bid's price was verified from its own stated total, or no price was found to confirm.")
        st.markdown("##### 5 · Per-cell estimates (optional)")
        if edit_rows:
            edited=st.data_editor(pd.DataFrame(edit_rows),hide_index=True,width="stretch",
                                  disabled=["bid_id","scope_item_id","Supplier","Scope","Status"],
                                  column_config={"bid_id":None,"scope_item_id":None,"Estimate":st.column_config.NumberColumn(f"Estimate ({report.inputs.currency})",min_value=0,format="%.2f"),
                                                 "Included allowance":st.column_config.NumberColumn("Already in base",min_value=0,format="%.2f")},key=f"costs-{report.report_version}")
            st.caption("For one-off estimates not covered above. Leave Estimate blank for unknown costs. Shared economic groups are charged once; use the same combined estimate on linked rows.")
        else:
            edited=pd.DataFrame()
            st.info("No missing, excluded or qualified cost-bearing scope to price.")
        st.markdown("##### 6 · Requirement baseline (approve before any preferred outcome)")
        bid_docs={b.document_id for b in report.bids}
        spec_docs=[d for d in report.documents if d.id not in bid_docs]
        unread_spec=unread_spec_pages(spec_docs)
        st.caption("Every bid is compared against this list. Check each comparator (≥ / ≤ / =), value and unit against the spec quote, and add any requirement the extraction missed "
                   "(give its spec page and the exact quote; it is checked against the page). Any edit voids an earlier approval. Rows with linked supplier evidence cannot be deleted.")
        if unread_spec:st.warning("Unreadable specification page(s): "+", ".join(unread_spec)+". Read them (OCR/manual) and add any requirements they contain before approving.")
        req_rows=[{"ID":s.id,"Requirement":s.description,"Category":s.category,"Comparator":s.comparator,
                   "Value":float(s.expected) if s.expected is not None else None,"Unit":s.unit,"Required text":s.expected_text,
                   "Must have":s.must_have,"Cost-bearing":cost_bearing(s),"Spec page":s.source.page_index,"Spec quote":s.source.quote}
                  for s in report.scope]
        requirements=st.data_editor(pd.DataFrame(req_rows).astype({"Value":"float64"}),num_rows="dynamic",hide_index=True,width="stretch",
                                    key=f"requirements-{report.report_version}",
                                    column_config={"Category":st.column_config.SelectboxColumn(options=["technical","service","commercial","schedule"]),
                                                   "Comparator":st.column_config.SelectboxColumn(options=["gte","lte","eq","present"]),
                                                   "Spec page":st.column_config.NumberColumn(min_value=1,step=1),
                                                   "Spec quote":st.column_config.TextColumn(width="large")})
        criticality_reason=st.text_input("Reason for any requirement change",help="Audited. It changes the baseline, never a supplier's offered value.")
        approval=report.inputs.baseline_approval
        still_valid=approval is not None and approval.scope_fingerprint==report.decision.scope_fingerprint
        approve_baseline=st.checkbox("I checked this requirement list against the specification: comparators, values and units are right and nothing is missing",value=still_valid)
        unread_reviewed=st.checkbox("I reviewed the unreadable specification pages and added what they require",value=bool(still_valid and approval.unread_pages_reviewed)) if unread_spec else False
        st.markdown("##### 7 · Confirm material matches (must-have or cost-bearing)")
        facts_by_id={f.id:f for b in report.bids for f in b.facts}
        fingerprints={(c.bid_id,c.scope_item_id):c.interpretation_fingerprint for c in report.matrix}; approved={(a.bid_id,a.scope_item_id) for a in report.inputs.interpretation_approvals if a.fingerprint and a.fingerprint==fingerprints.get((a.bid_id,a.scope_item_id))}
        semantic=[c for b in report.bids for c in critical_semantic_cells(report.scope,report.matrix,b.id)]
        if semantic:
            st.caption("The quote for each row was found on its page, but whether it really means the requirement is met is a judgement. Tick only after reading the quote.")
            sem_rows=[{"bid_id":c.bid_id,"scope_item_id":c.scope_item_id,"Supplier":totals[c.bid_id].vendor,"Requirement":f"{c.scope_item_id} · {scope_by_id[c.scope_item_id].description}",
                       "Supplier quote":" | ".join(f"p{facts_by_id[i].source.page_index}: {facts_by_id[i].source.quote[:160]}" for i in c.evidence_ids if i in facts_by_id),
                       "Confirm":(c.bid_id,c.scope_item_id) in approved} for c in semantic]
            interpretations=st.data_editor(pd.DataFrame(sem_rows),hide_index=True,width="stretch",key=f"interp-{report.report_version}",
                                           disabled=["bid_id","scope_item_id","Supplier","Requirement","Supplier quote"],
                                           column_config={"bid_id":None,"scope_item_id":None,"Supplier quote":st.column_config.TextColumn(width="large")})
        else:
            interpretations=pd.DataFrame()
            st.caption("No must-have or cost-bearing requirement is met only through a semantic match.")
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
            filled=lambda v: v is not None and not (isinstance(v,float) and pd.isna(v)) and str(v).strip()!=""
            adjustment_inputs=[]
            for row in edited.to_dict("records"):
                if filled(row["Estimate"]):
                    adjustment_inputs.append(AdjustmentInput(bid_id=row["bid_id"],scope_item_id=row["scope_item_id"],amount=Decimal(str(row["Estimate"])),
                                                             included_allowance=Decimal(str(row["Included allowance"] or 0)),
                                                             pricing_group=row["Economic group"],reason=row["Reason"]))
            owner_estimates=[]
            for i,row in enumerate(estimates.to_dict("records"),1):
                if not any(filled(row.get(k)) for k in ("Label","Requirement IDs","Amount")):
                    continue
                if not filled(row.get("Amount")):
                    raise ValueError(f"Owner estimate row {i}: leave unknown costs out instead of entering a blank amount.")
                ids=[x.strip() for x in str(row["Requirement IDs"] or "").replace(";",",").split(",") if x.strip()]
                owner_estimates.append(OwnerEstimate(id=str(row["ID"]).strip() if filled(row.get("ID")) else f"EST-{i}",
                                                     label=str(row["Label"] or f"Estimate {i}"),scope_item_ids=ids,
                                                     amount=Decimal(str(row["Amount"])),currency=report.inputs.currency,
                                                     approved_by=str(row["Approved by"] or "").strip() or actor,
                                                     provenance=str(row["Provenance"] or "").strip() or "Entered in review flow"))
            confirmations=[]
            for row in allowances.to_dict("records"):
                if filled(row.get("Offsets estimate ID")):
                    if not filled(row.get("Allowance")):
                        raise ValueError(f"{row['fact_id']}: enter the allowance amount you are confirming.")
                    confirmations.append(AllowanceConfirmation(bid_id=row["bid_id"],estimate_id=str(row["Offsets estimate ID"]).strip(),
                                                               amount=Decimal(str(row["Allowance"])),fact_ids=[row["fact_id"]],
                                                               reason=f"Confirmed by {actor} from evidence {row['fact_id']}"))
            rates=[]
            for row in fx.to_dict("records"):
                if filled(row.get("Rate")):
                    rates.append(FxRate(from_currency=row["From"],to_currency=row["To"],rate=Decimal(str(row["Rate"])),
                                        approved_by=str(row["Approved by"] or "").strip() or actor,
                                        provenance=str(row["Provenance"] or "").strip() or "Entered in review flow"))
            price_confirmations=[]
            for row in prices.to_dict("records"):
                if row.get("Confirm")==True:  # numpy bools and blanks
                    if not filled(row.get("Amount")):
                        raise ValueError(f"{row['Supplier']}: enter the price you are confirming.")
                    price_confirmations.append(PriceConfirmation(bid_id=row["bid_id"],amount=Decimal(str(row["Amount"])),currency=row["Currency"],
                                                                 fact_ids=[x for x in str(row.get("fact_ids") or "").split(",") if x],
                                                                 confirmed_by=actor,
                                                                 reason=str(row.get("Note") or "").strip() or "Checked against the quote in review"))
            overrides=list(report.inputs.overrides)
            if selected!="No correction":
                bid_id,scope_id=selected.split(" / ")
                overrides=[o for o in overrides if (o.bid_id,o.scope_item_id)!=(bid_id,scope_id)]
                overrides.append(Override(bid_id=bid_id,scope_item_id=scope_id,scope_status=override_scope,compliance_status=override_compliance,reason=override_reason))
            scope=scope_from_rows(requirements.to_dict("records"),report.scope,spec_docs)
            changed=scope_fingerprint(scope)!=report.decision.scope_fingerprint
            if changed and len(criticality_reason.strip())<3:raise ValueError("Add a reason for the requirement change.")
            baseline=BaselineApproval(approved_by=actor,reason=criticality_reason.strip() if len(criticality_reason.strip())>=3 else "Requirement list checked against the specification",
                                      scope_fingerprint=scope_fingerprint(scope),unread_pages_reviewed=bool(unread_reviewed)) if approve_baseline else None
            interpretation_approvals=[InterpretationApproval(bid_id=r["bid_id"],scope_item_id=r["scope_item_id"],approved_by=actor,reason="Supplier quote read and confirmed in review",
                                                             fingerprint=next(c.interpretation_fingerprint for c in report.matrix if (c.bid_id,c.scope_item_id)==(r["bid_id"],r["scope_item_id"])))
                                      for r in interpretations.to_dict("records") if r.get("Confirm")==True]
            inputs=report.inputs.model_copy(update=dict(basis_confirmed=confirmed,actor=actor,adjustments=adjustment_inputs,overrides=overrides,
                                                        owner_estimates=owner_estimates,allowance_confirmations=confirmations,
                                                        fx_rates=rates,price_confirmations=price_confirmations,evaluation_date=eval_date,
                                                        baseline_approval=baseline,interpretation_approvals=interpretation_approvals))
            inputs=ComparisonInputs.model_validate(inputs.model_dump())
            revised=recalculate(report,inputs,scope)
            if changed:revised.audit_events[-1].after["requirement_change_reason"]=criticality_reason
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
    st.write(f"**{cell.scope_status.replace('_',' ').title()} · Compliance: {cell.compliance_status} · Evidence: {cell.support}**")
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
    st.caption("Prototype limits: no OCR (image-only pages are flagged, never read), FX only from reviewer-approved rates, no business-day calendars, no automatic waiver approval or alternate election, no calibrated probabilities. Live model interpretation requires review. Fixture results are not accuracy benchmarks.")
