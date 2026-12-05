import argparse
import json
from pathlib import Path
from dotenv import load_dotenv
from .export import workbook_bytes
from .ingest import Store
from .pipeline import demo, analyze_registered
from .provider import create_provider
from .schemas import ComparisonInputs


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="BidLevel local procurement prototype")
    commands = parser.add_subparsers(dest="command", required=True)
    d=commands.add_parser("demo",help="Run fictional fixtures without an API key")
    d.add_argument("--unpriced-warranty",action="store_true")
    d.add_argument("--output",default="prototype-artifacts")
    r=commands.add_parser("register",help="Register a PDF under an explicit input directory")
    r.add_argument("path")
    r.add_argument("--input-root",required=True)
    a=commands.add_parser("analyze",help="Live Gemini or Claude analysis of local PDFs")
    a.add_argument("--spec",required=True)
    a.add_argument("--bids",nargs="+",required=True)
    a.add_argument("--inputs",help="ComparisonInputs JSON; default basis is unconfirmed")
    a.add_argument("--output",default="prototype-artifacts")
    a.add_argument("--provider",choices=["gemini","claude"],help="Default: BIDLEVEL_PROVIDER or gemini")
    a.add_argument("--model",help="Override the selected provider's model")
    commands.add_parser("serve",help="Start local stdio MCP server")
    commands.add_parser("web",help="Start Streamlit UI on localhost:8501")
    args=parser.parse_args()
    store=Store()
    if args.command=="serve":
        from .server import main as serve
        serve();return
    if args.command=="web":
        import subprocess,sys
        raise SystemExit(subprocess.call([sys.executable,"-m","streamlit","run",str(Path(__file__).resolve().parents[1]/"app.py"),"--server.address","127.0.0.1"]))
    if args.command=="register":
        path=Path(args.path).resolve();allowed=Path(args.input_root).resolve()
        if not path.is_relative_to(allowed):
            parser.error("PDF must resolve inside --input-root; traversal/symlink escape rejected.")
        doc=store.register(path.name,path.read_bytes())
        print(json.dumps({"document_id":doc.id,"name":doc.name,"pages":len(doc.pages),"issues":doc.issues},indent=2))
        return
    if args.command=="demo":
        report=demo(store,priced_warranty=not args.unpriced_warranty)
    else:
        if not 2<=len(args.bids)<=8:parser.error("Provide 2-8 bid PDFs.")
        spec=Path(args.spec);doc=store.register(spec.name,spec.read_bytes())
        bids=[store.register(Path(p).name,Path(p).read_bytes()).id for p in args.bids]
        inputs=ComparisonInputs.model_validate_json(Path(args.inputs).read_text(encoding="utf-8")) if args.inputs else ComparisonInputs()
        with create_provider(args.provider,model=args.model) as provider:
            report=analyze_registered(doc.id,bids,inputs,provider,store)
    out=Path(args.output);out.mkdir(parents=True,exist_ok=True)
    (out/"report.json").write_text(report.model_dump_json(indent=2),encoding="utf-8")
    (out/"leveling.xlsx").write_bytes(workbook_bytes(report))
    print(json.dumps({"mode":report.mode,"decision":report.decision.status,"candidate":report.decision.candidate_bid_id,
                      "json":str((out/"report.json").resolve()),"excel":str((out/"leveling.xlsx").resolve())},indent=2))


if __name__=="__main__":main()
