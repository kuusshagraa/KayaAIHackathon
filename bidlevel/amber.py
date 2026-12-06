"""Scripted Amber-like MCP client. This is not Kaya's Amber or an LLM planner.

The default offline sample never calls a model API. --live explicitly delegates
PDF extraction to the server's configured provider and may consume API quota.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from .export import workbook_bytes
from .pipeline import demo_data
from .schemas import ComparisonInputs, Report
from .uploads import DocumentReceipt, MAX_MCP_PDF_BYTES

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class PendingUpload:
    filename: str
    pdf_base64: str
    sha256: str
    size_bytes: int


def prepare_files(paths: list[Path]) -> list[PendingUpload]:
    uploads = []
    seen = set()
    for path in paths:
        if not path.is_file():
            raise ValueError(f"PDF file not found: {path.name}")
        if path.stat().st_size > MAX_MCP_PDF_BYTES:
            raise ValueError(f"{path.name}: local MCP uploads support PDFs up to 4 MiB each.")
        # The caller reads its own source file, but never opens the server store.
        with path.open("rb") as source:
            data = source.read(MAX_MCP_PDF_BYTES+1)
        if not data or len(data) > MAX_MCP_PDF_BYTES or not data.startswith(b"%PDF-"):
            raise ValueError(f"{path.name}: provide a PDF of at most 4 MiB.")
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            raise ValueError("Upload distinct specification/bid content; duplicate PDFs are not separate offers.")
        seen.add(digest)
        uploads.append(PendingUpload(path.name, base64.b64encode(data).decode("ascii"), digest, len(data)))
    return uploads


def fixture_arguments(fixture: dict, receipts: list[DocumentReceipt], priced_warranty=True) -> dict:
    data = copy.deepcopy(fixture)
    docs = {r.filename: r for r in receipts}
    if set(data["documents"]) != set(docs):
        raise ValueError("The fictional fixture must reference exactly the uploaded sample PDFs.")
    def attach(source):
        receipt = docs[source.pop("filename")]
        source.update(document_id=receipt.document_id, file_hash=receipt.sha256)
    for item in data["scope"]:
        attach(item["source"])
    for bid in data["bids"]:
        bid["document_id"] = docs[bid.pop("filename")].document_id
        for fact in bid["facts"]:
            attach(fact["source"])
    if not priced_warranty:
        data["inputs"]["adjustments"] = [a for a in data["inputs"]["adjustments"] if a["scope_item_id"] != "S-05"]
    return {"scope": data["scope"], "bids": data["bids"], "matches": data["matches"],
            "comparison_inputs": data["inputs"], "source_mode": "demo"}


class Trace:
    def __init__(self, echo=True):
        self.events: list[dict] = []
        self.echo = echo

    def add(self, stage: str, message: str, **details):
        self.events.append({"timestamp": datetime.now(timezone.utc).isoformat(),
                            "stage": stage, "message": message, **details})
        if self.echo:
            print(f"[{stage}] {message}", flush=True)


def next_action(report: Report) -> dict:
    """A conservative, deterministic host policy: never send an award or message."""
    review = report.decision.needs_human_review or report.decision.status != "preferred"
    reasons = list(dict.fromkeys(report.decision.blockers + [issue for t in report.totals for issue in t.blockers]))
    return {
        "action": "HUMAN_REVIEW_REQUIRED" if review else "READY_FOR_AWARD_REVIEW",
        "recommendation_status": report.decision.status,
        "candidate_bid_id": report.decision.candidate_bid_id,
        "review_reasons": reasons or report.decision.reasons,
        "automatic_award": False,
        "messages_sent": False,
    }


async def call(client, trace: Trace, name: str, arguments: dict):
    trace.add("MCP CALL", f"Calling {name}", tool=name, argument_fields=list(arguments))
    started = time.monotonic()
    result = await client.call_tool(name, arguments)
    if result.is_error:
        # Do not copy a server's raw request/error content into demo logs.
        trace.add("MCP ERROR", f"{name} failed. No successful analysis or award is claimed.", tool=name)
        raise RuntimeError(f"MCP tool {name} failed. Check API quota/access, PDF readability and server configuration.")
    if result.structured_content is None:
        raise ValueError(f"{name} did not return structured output.")
    trace.add("MCP RESULT", f"Received structured output from {name}", tool=name,
              seconds=round(time.monotonic()-started, 2))
    return result.structured_content


async def simulate(client, trace: Trace, *, uploads: list[PendingUpload], comparison_inputs: ComparisonInputs | None = None,
                   sample_fixture: dict | None = None, upload_only=False, priced_warranty=True):
    listing = await client.list_tools()
    tools = {t.name: t for t in listing.tools}
    trace.add("DISCOVERY", "Available tools: " + ", ".join(sorted(tools)), tools=sorted(tools))
    required = {"upload_document"}
    if not upload_only:
        required |= {"draft_clarifications", "level_bids" if sample_fixture is not None else "analyze_package"}
    if not required <= tools.keys():
        raise ValueError("The connected server is missing tools required for this workflow.")
    if not 3 <= len(uploads) <= 9:
        raise ValueError("Send one specification and 2-8 bid PDFs.")
    receipts = []
    for upload in uploads:
        trace.add("UPLOAD", f"Sending {upload.filename} ({upload.size_bytes:,} bytes) through MCP; no shared source path.",
                  filename=upload.filename, size_bytes=upload.size_bytes, sha256=upload.sha256)
        receipt = DocumentReceipt.model_validate(await call(client, trace, "upload_document", {
            "filename": upload.filename, "pdf_base64": upload.pdf_base64, "expected_sha256": upload.sha256}))
        if (receipt.sha256, receipt.size_bytes, receipt.filename) != (upload.sha256, upload.size_bytes, upload.filename):
            raise ValueError("Server upload receipt does not match the PDF sent by the caller.")
        receipts.append(receipt)
        trace.add("RECEIPT", f"Server registered {receipt.filename} as {receipt.document_id}; SHA-256 matches.",
                  document_id=receipt.document_id, page_count=receipt.page_count, sha256=receipt.sha256)
        for issue in receipt.issues:
            trace.add("COVERAGE", f"{receipt.filename}: {issue}")
    if len({r.document_id for r in receipts}) != len(receipts):
        raise ValueError("Server returned duplicate document IDs for distinct uploads.")
    if upload_only:
        trace.add("STOP", "PDF transfer verified. Upload-only mode does not call an AI model or analyze bids.")
        return None, {"action": "UPLOAD_VERIFIED", "automatic_award": False, "messages_sent": False}, {}, receipts
    if sample_fixture is None:
        arguments = {"spec_document_id": receipts[0].document_id, "bid_document_ids": [r.document_id for r in receipts[1:]],
                     "comparison_inputs": (comparison_inputs or ComparisonInputs()).model_dump(mode="json")}
        trace.add("DELEGATE", "Send returned document IDs to analyze_package. The server will read the uploaded bytes; live model quota may be used.")
        data = await call(client, trace, "analyze_package", arguments)
    else:
        trace.add("FIXTURE", "Use disclosed fictional sample extractions linked to the newly uploaded PDFs. No AI extraction in this mode.")
        trace.add("DELEGATE", "Ask the specialist to compare the structured scope and bids through level_bids.")
        data = await call(client, trace, "level_bids", fixture_arguments(sample_fixture, receipts, priced_warranty))
    report = Report.model_validate(data)
    if report.mode != ("demo" if sample_fixture is not None else "live"):
        raise ValueError("Returned report mode does not match the requested demonstration mode.")
    if sample_fixture is not None and report.run_stats.get("calls", 0):
        raise ValueError("Offline sample unexpectedly reported model API calls; stop the demonstration.")
    trace.add("VALIDATE", f"Validated report: {len(report.bids)} suppliers, {len(report.scope)} requirements, {len(report.matrix)} comparison cells.",
              run_id=report.run_id, report_version=report.report_version)
    for total in report.totals:
        subtotal = f"{total.currency} {total.known_subtotal:,.2f}" if total.known_subtotal is not None else "unknown"
        trace.add("COMPARE", f"{total.vendor}: known subtotal {subtotal}; unpriced gaps {len(total.unpriced_gaps)}; eligible {total.eligible}.")
    action = next_action(report)
    trace.add("DECISION", f"Specialist returned {report.decision.status.upper()}; simulated host action: {action['action']}.", **action)
    for reason in action["review_reasons"]:
        trace.add("REVIEW", reason)
    trace.add("FOLLOW-UP", "Request clarification drafts through MCP. No questions are sent to suppliers.")
    questions = await call(client, trace, "draft_clarifications", {"report": report.model_dump(mode="json")})
    # SDK wraps list outputs in a structured object. Preserve the server's shape.
    trace.add("STOP", "Hand results to a person. No purchase order, contract award or supplier message is sent.")
    return report, action, questions, receipts


def live_inputs(args) -> tuple[list[PendingUpload], ComparisonInputs]:
    if not args.spec or not args.bids or not 2 <= len(args.bids) <= 8:
        raise ValueError("PDF transfer requires --spec and --bids with 2-8 supplier PDFs.")
    paths = [Path(args.spec).resolve(), *[Path(p).resolve() for p in args.bids]]
    if len(set(paths)) != len(paths):
        raise ValueError("Specification and bid paths must be distinct.")
    inputs = (ComparisonInputs.model_validate_json(Path(args.inputs).read_text(encoding="utf-8")) if args.inputs
              else ComparisonInputs(currency=args.currency, basis_confirmed=args.confirm_basis, actor="Amber simulator reviewer"))
    return prepare_files(paths), inputs


def parser():
    p = argparse.ArgumentParser(description="Simulate an Amber-like host calling BidLevel over real MCP stdio.")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--sample", action="store_true", help="Fictional offline fixtures; default; no AI API calls")
    mode.add_argument("--live", action="store_true", help="Use the configured model API for real PDF extraction; consumes quota")
    mode.add_argument("--upload-only", action="store_true", help="Send PDFs over MCP and verify receipts without AI calls")
    p.add_argument("--unpriced-warranty", action="store_true", help="Offline sample: show how an unknown cost withholds the winner")
    p.add_argument("--spec")
    p.add_argument("--bids", nargs="+")
    p.add_argument("--currency", choices=["INR", "USD", "EUR", "GBP"], default="INR")
    p.add_argument("--confirm-basis", action="store_true", help="Assert that quantity/tax/freight/currency bases have been checked")
    p.add_argument("--inputs", help="Optional ComparisonInputs JSON for reviewed assumptions")
    p.add_argument("--output", default="prototype-artifacts/amber", help="Folder for returned report, Excel and call trace")
    p.add_argument("--server-store", help="Optional server-only storage directory; the client never reads/writes it")
    return p


async def run(args, trace: Trace, out: Path):
    trace.add("SIMULATOR", "Scripted Amber-like MCP client. This is NOT Kaya's Amber and does not contain an LLM planner.")
    trace.add("MODE", "LIVE model extraction; configured API access/quota required." if args.live else
              "UPLOAD ONLY; actual PDF bytes through MCP, no model calls." if args.upload_only else
              "OFFLINE fictional extraction; actual PDF bytes through MCP, no model calls.")
    trace.add("USER TASK", "Compare the supplier bids against the project specification and prepare evidence-backed next actions.")
    fixture = None
    if args.live or args.upload_only:
        uploads, inputs = live_inputs(args)
    else:
        fixture = demo_data()
        uploads = prepare_files([ROOT/"data"/"demo"/name for name in fixture["documents"]])
        inputs = None
    server_store = Path(args.server_store or os.getenv("BIDLEVEL_STORE") or ROOT/".bidlevel"/"mcp-server").resolve()
    env = dict(os.environ, BIDLEVEL_STORE=str(server_store))
    params = StdioServerParameters(command=sys.executable, args=["-m", "bidlevel.server"], cwd=str(ROOT), env=env)
    trace.add("CONNECT", "Starting the specialist as a separate process and connecting through MCP stdio.")
    async with Client(params, read_timeout_seconds=1800 if args.live else 120) as client:
        report, action, questions, receipts = await simulate(client, trace, uploads=uploads, comparison_inputs=inputs,
                                                            sample_fixture=fixture, upload_only=args.upload_only,
                                                            priced_warranty=not args.unpriced_warranty)
    (out/"upload-receipts.json").write_text(json.dumps([r.model_dump(mode="json") for r in receipts], indent=2), encoding="utf-8")
    if report is None:
        trace.add("SAVED", f"Upload receipts and MCP trace: {out.resolve()}")
        return
    # Exports are produced by this host from the returned report, not by Streamlit.
    (out/"report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (out/"leveling.xlsx").write_bytes(workbook_bytes(report))
    (out/"handoff.json").write_text(json.dumps({"simulator": "Scripted Amber-like host; not Kaya Amber", **action,
                                               "clarification_result": questions}, indent=2), encoding="utf-8")
    trace.add("SAVED", f"Returned report, workbook, handoff and MCP trace: {out.resolve()}")


def main():
    args = parser().parse_args()
    if not (args.live or args.upload_only) and (args.spec or args.bids or args.inputs or args.confirm_basis):
        parser().error("Use --live or --upload-only explicitly when supplying your own PDFs. Sample mode never calls a model.")
    if (args.live or args.upload_only) and args.unpriced_warranty:
        parser().error("--unpriced-warranty is a fictional sample option, not a live-analysis setting.")
    load_dotenv(ROOT/".env")
    # A failed run must never leave an older successful report looking current.
    out = Path(args.output)/datetime.now(timezone.utc).strftime("run-%Y%m%d-%H%M%S-%f")
    out.mkdir(parents=True, exist_ok=True)
    trace = Trace()
    code = 0
    try:
        asyncio.run(run(args, trace, out))
    except KeyboardInterrupt:
        trace.add("CANCELLED", "Simulation cancelled; no completed result claimed.")
        code = 130
    except Exception as exc:
        # Tool errors are deliberately sanitized by call(); do not echo raw SDK
        # or ExceptionGroup text, which could contain request material.
        message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else f"{type(exc).__name__}: simulation failed; no completed result claimed."
        for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
            key = os.getenv(name)
            if key:
                message = message.replace(key, "[REDACTED]")
        trace.add("FAILED", message)
        code = 1
    finally:
        (out/"mcp-trace.json").write_text(json.dumps(trace.events, indent=2), encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
