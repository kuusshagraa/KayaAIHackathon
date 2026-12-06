"""Local stdio MCP entry point. Diagnostics must never use protocol stdout."""
from typing import Literal
from dotenv import load_dotenv
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .engine import build_report, check_scope
from .gates import scope_fingerprint, uncovered_clauses, unread_spec_pages
from .ingest import Store
from .pipeline import analyze_registered, demo
from .provider import create_provider
from .schemas import Bid, BidMatches, ComparisonInputs, Document, EvidenceCheck, Record, Report, ScopeItem
from .verify import usable, verify_fact, verify_source
from .uploads import DocumentReceipt, receive_pdf

load_dotenv()
mcp = MCPServer("BidLevel", instructions="Evidence-first bid leveling over local stdio. Send PDF bytes with upload_document (base64 plus SHA-256, maximum 4 MiB each); then use returned document IDs with analyze_package. Server-local CLI registration is also supported. Use sample_comparison only for explicitly fictional offline demonstrations. Live tools use BIDLEVEL_PROVIDER (default gemini) and require its API key. Provisional/withheld outcomes require human review.")


@mcp.tool()
def upload_document(filename: str, pdf_base64: str, expected_sha256: str) -> DocumentReceipt:
    """Send a PDF to this server over MCP, without any shared-file-path requirement. filename is a basename ending .pdf; pdf_base64 is standard base64 of its raw bytes; expected_sha256 is their lowercase SHA-256. Maximum 4 MiB decoded bytes and 100 pages. Returns a registered document ID, hash and coverage warnings; makes no AI calls. Call once per spec/bid, then analyze_package with those IDs."""
    try:
        return receive_pdf(filename, pdf_base64, expected_sha256, Store())
    except ValueError as exc:
        # Expected validation failures should be actionable MCP errors, not
        # unexpected server exceptions with tracebacks in a demo.
        raise ToolError(str(exc)) from None


@mcp.tool()
def sample_comparison(priced_warranty: bool = True) -> Report:
    """Load the disclosed fictional three-bid sample. No AI calls; not an accuracy benchmark."""
    return demo(Store(), priced_warranty=priced_warranty)


class ScopeDraft(Record):
    """Model-extracted requirements with their deterministic checks. Not an approved baseline."""
    status: Literal["draft_unverified"] = "draft_unverified"
    review_required: Literal[True] = True
    scope: list[ScopeItem]
    checks: dict[str, EvidenceCheck]
    failed_requirement_ids: list[str]
    unread_spec_pages: list[str]
    uncovered_clauses: list[str]
    scope_fingerprint: str
    next_step: str = ("Do not treat these requirements as authoritative. A reviewer approves the baseline (passing "
                      "scope_fingerprint as comparison_inputs.baseline_approval) after fixing failed checks, reading "
                      "unread pages and adding uncovered clauses; then call level_bids.")


class BidDraft(Record):
    """Model-extracted supplier facts with their deterministic source checks. Not verified conclusions."""
    status: Literal["draft_unverified"] = "draft_unverified"
    review_required: Literal[True] = True
    bid: Bid
    checks: dict[str, EvidenceCheck]
    failed_fact_ids: list[str]
    next_step: str = ("Facts are drafts: a located quote is not a verified interpretation. Pass the bid with matches to "
                      "level_bids, which rechecks every source and applies review gates before any recommendation.")


def scope_draft(doc: Document, scope: list[ScopeItem]) -> ScopeDraft:
    docs = {doc.id: doc}
    checks = {s.id: check_scope(s, docs) for s in scope}
    return ScopeDraft(scope=scope, checks=checks, failed_requirement_ids=[i for i, c in checks.items() if not usable(c)],
                      unread_spec_pages=unread_spec_pages([doc]), uncovered_clauses=uncovered_clauses([doc], scope),
                      scope_fingerprint=scope_fingerprint(scope))


def bid_draft(doc: Document, bid: Bid) -> BidDraft:
    docs = {doc.id: doc}
    checks = {f.id: verify_fact(f, docs) for f in bid.facts}
    checks |= {x.id: verify_source(x.source, docs) for x in (*bid.precedence, *bid.unread_dependencies, *bid.silence)}
    return BidDraft(bid=bid, checks=checks, failed_fact_ids=[i for i, c in checks.items() if not usable(c)])


@mcp.tool()
def extract_scope(spec_document_id: str) -> ScopeDraft:
    """Extract source-cited requirements from one registered spec using the configured live provider (default Gemini). Requires its API key. Returns a draft_unverified envelope with per-requirement checks, comparator conflicts, unread spec pages and requirement-like clauses missing from the list. The baseline must be reviewed before a preferred outcome."""
    doc = Store().load(spec_document_id)
    with create_provider() as provider:
        return scope_draft(doc, provider.extract_scope(doc))


@mcp.tool()
def extract_bid(bid_document_id: str, bid_id: str, scope: list[ScopeItem] | None = None) -> BidDraft:
    """Extract one registered supplier PDF using the configured live provider. Pass the scope from extract_scope for requirement-guided extraction with a coverage re-read (facts carry requirement IDs). Requires its API key. Returns a draft_unverified envelope with per-fact source checks; use level_bids for conclusions."""
    doc = Store().load(bid_document_id)
    with create_provider() as provider:
        return bid_draft(doc, provider.extract_bid(doc, bid_id, scope))


@mcp.tool()
def analyze_package(spec_document_id: str, bid_document_ids: list[str], comparison_inputs: ComparisonInputs) -> Report:
    """Analyze one registered spec and 2-8 registered bids using the configured provider (default Gemini). Returns scope/compliance, costs, evidence and review blockers. One PDF per bid in v0.1."""
    with create_provider() as provider:
        return analyze_registered(spec_document_id, bid_document_ids, comparison_inputs, provider, Store())


@mcp.tool()
def level_bids(scope: list[ScopeItem], bids: list[Bid], matches: list[BidMatches], comparison_inputs: ComparisonInputs,
               source_mode: Literal["demo", "live"] = "live") -> Report:
    """Compare structured extractions and evidence matches. Source PDFs must be registered; all source/value checks are recomputed. source_mode labels caller-declared extraction provenance, not verified model usage. This tool itself makes no model calls. Caller verification certificates are not accepted."""
    store = Store()
    ids = {s.source.document_id for s in scope} | {b.document_id for b in bids}
    for b in bids:
        ids.update(f.source.document_id for f in b.facts)
    docs = [store.load(i) for i in sorted(ids)]
    report = build_report(docs, scope, bids, matches, comparison_inputs, mode=source_mode,
                          stats={"mode": source_mode, "calls": 0,
                                 "stats_scope": "level_bids only; no model API calls in this tool",
                                 "extraction_provenance": "Caller-declared; upstream provider/usage not verified"})
    store.save(report)
    return report


@mcp.tool()
def draft_clarifications(report: Report) -> list[dict[str, str]]:
    """Revalidate a supplied report's sources and draft questions. Does not send messages or award contracts."""
    checked = level_bids(report.scope, report.bids, report.matches, report.inputs, source_mode=report.mode)
    return checked.clarifications


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
