"""Local stdio MCP entry point. Diagnostics must never use protocol stdout."""
from dotenv import load_dotenv
from mcp.server import MCPServer

from .engine import build_report
from .ingest import Store
from .pipeline import analyze_registered, demo
from .provider import create_provider
from .schemas import Bid, BidMatches, ComparisonInputs, Report, ScopeItem

load_dotenv()
mcp = MCPServer("BidLevel", instructions="Evidence-first bid leveling. Register PDFs locally first. Use sample_comparison only for explicitly fictional offline demonstrations. Live tools use BIDLEVEL_PROVIDER (default gemini) and require GEMINI_API_KEY, or ANTHROPIC_API_KEY for claude. Provisional/withheld outcomes require human review.")


@mcp.tool()
def sample_comparison(priced_warranty: bool = True) -> Report:
    """Load the disclosed fictional three-bid sample. No AI calls; not an accuracy benchmark."""
    return demo(Store(), priced_warranty=priced_warranty)


@mcp.tool()
def extract_scope(spec_document_id: str) -> list[ScopeItem]:
    """Extract source-cited requirements from one registered spec using the configured live provider (default Gemini). Requires its API key."""
    with create_provider() as provider:
        return provider.extract_scope(Store().load(spec_document_id))


@mcp.tool()
def extract_bid(bid_document_id: str, bid_id: str) -> Bid:
    """Independently extract one registered supplier PDF using the configured live provider. Requires its API key."""
    with create_provider() as provider:
        return provider.extract_bid(Store().load(bid_document_id), bid_id)


@mcp.tool()
def analyze_package(spec_document_id: str, bid_document_ids: list[str], comparison_inputs: ComparisonInputs) -> Report:
    """Analyze one registered spec and 2-8 registered bids using the configured provider (default Gemini). Returns scope/compliance, costs, evidence and review blockers. One PDF per bid in v0.1."""
    with create_provider() as provider:
        return analyze_registered(spec_document_id, bid_document_ids, comparison_inputs, provider, Store())


@mcp.tool()
def level_bids(scope: list[ScopeItem], bids: list[Bid], matches: list[BidMatches], comparison_inputs: ComparisonInputs) -> Report:
    """Compare structured extractions and evidence matches. Source PDFs must be registered; all source/value checks are recomputed. Caller-supplied verification certificates are not accepted."""
    store = Store()
    ids = {s.source.document_id for s in scope} | {b.document_id for b in bids}
    for b in bids:
        ids.update(f.source.document_id for f in b.facts)
    docs = [store.load(i) for i in sorted(ids)]
    report = build_report(docs, scope, bids, matches, comparison_inputs)
    store.save(report)
    return report


@mcp.tool()
def draft_clarifications(report: Report) -> list[dict[str, str]]:
    """Revalidate a supplied report's sources and draft questions. Does not send messages or award contracts."""
    checked = level_bids(report.scope, report.bids, report.matches, report.inputs)
    return checked.clarifications


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
