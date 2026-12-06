"""Create disclosed fictional input PDFs and their separate fixture extraction.

Fixture extraction is used only by the explicit demo command. Arbitrary uploads
always use the live provider; production analysis never checks fixture answers.
"""
from pathlib import Path
import json
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak
from reportlab.lib.styles import getSampleStyleSheet

OUT = Path(__file__).resolve().parents[1] / "data" / "demo"
OUT.mkdir(parents=True, exist_ok=True)
styles = getSampleStyleSheet()


def pdf(name, pages):
    story = []
    for i, lines in enumerate(pages):
        if i:
            story.append(PageBreak())
        story.append(Paragraph("DATA CENTER ALPHA | FICTIONAL SAMPLE", styles["Heading1"]))
        story.append(Spacer(1,16))
        for line in lines:
            story.append(Paragraph(line, styles["Normal"]))
            story.append(Spacer(1,14))
    SimpleDocTemplate(str(OUT / name), title=name, author="Kaya BidLevel team - synthetic data").build(story)


requirements = [
    ("S-01", "Short-circuit rating of at least 65 kA", "technical", "gte", "65", "kA", True,
     "Switchgear shall have a short-circuit rating of at least 65 kA."),
    ("S-02", "Delivery to site", "service", "present", None, "", False, "Supplier shall deliver the equipment to site."),
    ("S-03", "Installation", "service", "present", None, "", False, "Supplier shall install the switchgear."),
    ("S-04", "Testing and commissioning", "service", "present", None, "", False, "Supplier shall perform testing and commissioning."),
    ("S-05", "Five-year warranty", "commercial", "gte", "5", "years", False, "Supplier shall provide a warranty of at least 5 years."),
    ("S-06", "Arrival within 24 weeks of purchase order", "schedule", "lte", "24", "weeks", True,
     "Equipment shall arrive within 24 weeks from purchase order."),
]
pdf("project-spec.pdf", [["SECTION 26 23 00 - 480 V SWITCHGEAR", *[r[-1] for r in requirements]],
                         ["Commercial comparison basis: one complete package, INR currency, delivered to site.",
                          "All example quoted totals include applicable taxes and freight.",
                          "These supplier names and prices are made up for demonstration."]])

scope=[]
for rid,description,category,comparator,expected,unit,must,quote in requirements:
    scope.append(dict(id=rid, description=description, category=category, comparator=comparator, expected=expected,
                      unit=unit, must_have=must, trigger="purchase order" if category=="schedule" else "",
                      cost_bearing=True if rid=="S-05" else None,
                      source=dict(filename="project-spec.pdf", page_index=1, quote=quote)))

bids=[];matches=[]
for bid_id,filename,vendor,price,weeks in [
    ("voltedge","voltedge.pdf","VoltEdge Power","82,00,000","18"),
    ("shaktiman","shaktiman.pdf","Shaktiman Electricals","90,00,000","20"),
    ("northstar","northstar.pdf","Northstar Switchgear","96,00,000","26"),
]:
    price_q=f"Total package price: INR {price}."
    rating="Short-circuit rating: 65 kA."
    delivery="Delivery to site is included."
    install="Installation is included."
    testing="Testing and commissioning are included."
    warranty="Warranty: 5 years."
    schedule=f"Lead time: {weeks} weeks from purchase order."
    exclude="Installation, testing and commissioning by others."
    pages=[[vendor,price_q,"Price includes applicable taxes and freight for one package."],
           [rating,delivery,*([install,testing] if bid_id!="voltedge" else []), *([warranty] if bid_id!="shaktiman" else [])],
           [schedule,"This quotation is valid for 30 days from its date."],
           ["Terms and qualifications",exclude if bid_id=="voltedge" else "No additional exclusions are stated in this fictional example."]]
    pdf(filename,pages)
    facts=[];mapping={}
    def fact(attribute,kind,value,unit,quote,page,status="included",trigger=""):
        fid=f"{bid_id}-F{len(facts)+1:03d}"
        facts.append(dict(id=fid,attribute=attribute,kind=kind,scope_status=status,value_text=value,unit=unit,trigger=trigger,
                          source=dict(filename=filename,page_index=page,quote=quote)))
        return fid
    fact("vendor","vendor",vendor,"",vendor,1)
    fact("package_total","price",price,"INR",price_q,1)
    mapping["S-01"]=[fact("short_circuit_rating","numeric","65","kA",rating,2)]
    mapping["S-02"]=[fact("delivery","service","Delivery to site","",delivery,2)]
    if bid_id=="voltedge":
        f=fact("installation_and_testing","service","Installation, testing and commissioning","",exclude,4,"excluded")
        mapping["S-03"]=[f];mapping["S-04"]=[f]
    else:
        mapping["S-03"]=[fact("installation","service","Installation","",install,2)]
        mapping["S-04"]=[fact("testing","service","Testing and commissioning","",testing,2)]
    mapping["S-05"]=[] if bid_id=="shaktiman" else [fact("warranty","numeric","5","years",warranty,2)]
    mapping["S-06"]=[fact("lead_time","numeric",weeks,"weeks",schedule,3,trigger="purchase order")]
    bids.append(dict(id=bid_id,filename=filename,facts=facts,commercial_issues=[],issues=[]))
    matches.append(dict(bid_id=bid_id,matches=[dict(scope_item_id=k,fact_ids=v) for k,v in mapping.items()]))
inputs=dict(currency="INR",basis_confirmed=True,actor="Demo estimator",adjustments=[
    dict(bid_id="voltedge",scope_item_id="S-03",amount="1000000",included_allowance="0",pricing_group="installation",reason="Fictional user installation estimate"),
    dict(bid_id="voltedge",scope_item_id="S-04",amount="300000",included_allowance="0",pricing_group="testing",reason="Fictional user testing estimate"),
    dict(bid_id="shaktiman",scope_item_id="S-05",amount="200000",included_allowance="0",pricing_group="warranty",reason="Fictional user warranty estimate"),
])
(OUT/"extractions.json").write_text(json.dumps(dict(documents=["project-spec.pdf","voltedge.pdf","shaktiman.pdf","northstar.pdf"],
                                                 scope=scope,bids=bids,matches=matches,inputs=inputs),indent=2),encoding="utf-8")
(OUT/"PROVENANCE.txt").write_text("All companies, quotations, amounts and documents in this folder are fictional and created by scripts/create_demo.py. extractions.json is an explicit offline demonstration fixture, not an independent evaluation answer key. Arbitrary PDFs use live model extraction. No real supplier endorsement, accuracy, savings or measured time reduction is claimed.\n",encoding="utf-8")
print(f"Created four fictional PDFs and fixture extraction in {OUT}")
