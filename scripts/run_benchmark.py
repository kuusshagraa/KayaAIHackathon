"""Run the four-bidder stress test end to end and score it.

1. Live extraction with the configured provider (consumes API quota) or, with
   --from-report, deterministic re-leveling of a saved extraction (no API calls).
2. Initial report: no owner inputs (expected decision: withheld).
3. Reviewed report: simulates a reviewer entering the owner-supplied inputs from
   owner-evaluation-inputs.csv in the review flow. The harness maps the owner's
   R-labels to generated requirement IDs by specification quote, as a reviewer
   would by reading them; allowances are confirmed only where the report itself
   shows allowance evidence. Production code never reads these files.
Outputs go to output/benchmark/ (gitignored).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from bidlevel.engine import allowance_suggestions, build_report, recalculate  # noqa: E402
from bidlevel.ingest import Store  # noqa: E402
from bidlevel.pipeline import analyze_registered  # noqa: E402
from bidlevel.schemas import (AllowanceConfirmation, Bid, BidMatches, ComparisonInputs, FxRate,  # noqa: E402
                              OwnerEstimate, Report, ScopeItem)
from scripts.score_benchmark import PACKAGE, load_key, map_requirements, score  # noqa: E402

OUT = ROOT / "output/benchmark"
EVAL_DATE = date(2026, 12, 6)


def locate_pdfs() -> list[Path]:
    manifest = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))
    wanted = [m for m in manifest if Path(m["file"].replace("\\", "/")).name[:2] in ("00", "01", "02", "03", "04")]
    wanted.sort(key=lambda m: Path(m["file"].replace("\\", "/")).name)
    import hashlib
    pool = [*ROOT.joinpath("TestSample1").glob("*.pdf"), *PACKAGE.joinpath("inputs").glob("*.pdf"),
            *ROOT.joinpath(".bidlevel/documents").glob("*.pdf")]
    found = {}
    for p in pool:
        found.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), p)
    missing = [m["file"] for m in wanted if m["sha256"] not in found]
    if missing:
        raise SystemExit(f"Benchmark PDFs not found: {missing}")
    return [found[m["sha256"]] for m in wanted]


def reviewer_inputs(report: Report) -> ComparisonInputs:
    key, by_hash = load_key()
    rev = {v: k for k, v in map_requirements(report.model_dump(mode="json"), key).items()}
    letters = {b.id: by_hash[next(d.sha256 for d in report.documents if d.id == b.document_id)] for b in report.bids}
    bid_of = {v: k for k, v in letters.items()}
    fx, estimates, allowances = [], [], []
    rows = list(csv.DictReader((PACKAGE / "owner-evaluation-inputs.csv").open(encoding="utf-8")))
    suggestions = allowance_suggestions(report)
    for i, row in enumerate(rows, 1):
        if row["input"] == "FX":
            fx.append(FxRate(from_currency="USD", to_currency="INR", rate=Decimal(row["value"]),
                             provenance="Owner evaluation input (specification page 5)", approved_by="Benchmark reviewer"))
            continue
        if not row["value"]:
            continue  # Unknown estimates stay unknown; never assumed zero.
        ids = [rev[r] for r in re.findall(r"R\d\d", row["scope_group"]) if r in rev]
        est = OwnerEstimate(id=f"EST-{i}", label=row["input"], scope_item_ids=ids, amount=Decimal(row["value"]),
                            currency="INR", approved_by="Benchmark reviewer", provenance=f"Owner input {row['scope_group']}: {row['note']}")
        estimates.append(est)
        m = re.match(r"(\d+) for ([A-D]) only", row["included_allowance"] or "")
        if m and m.group(2) in bid_of:
            bid = bid_of[m.group(2)]
            evidence = [s for s in suggestions if s["bid_id"] == bid and set(s["scope_item_ids"]) & set(ids)
                        and s["amount"] == Decimal(m.group(1))]
            if evidence:
                allowances.append(AllowanceConfirmation(bid_id=bid, estimate_id=est.id, amount=Decimal(m.group(1)),
                                                        fact_ids=[e["fact_id"] for e in evidence],
                                                        reason=f"Matches supplier evidence {', '.join(e['fact_id'] for e in evidence)}"))
            else:
                print(f"NOTE: no allowance evidence found for {est.id} / {m.group(2)}; not confirmed.")
    return report.inputs.model_copy(update={"fx_rates": fx, "owner_estimates": estimates,
                                            "allowance_confirmations": allowances, "basis_confirmed": True,
                                            "actor": "Benchmark reviewer"})


def summarize(label: str, report: Report):
    result = score(report.model_dump(mode="json"))
    rows = result.pop("rows")
    (OUT / f"{label}-score.json").write_text(json.dumps({**result, "rows": rows}, indent=2, default=str), encoding="utf-8")
    c = result["counts"]
    print(f"\n== {label}: exact {c['exact']}, acceptable alt {c['acceptable_alternative']}, no-OCR alt "
          f"{c['no_ocr_alternative']}, scope-only {c['scope_only']}, compliance-only {c['compliance_only']}, "
          f"wrong {c['wrong']}; unknown {result['unknown_cells']}; unsafe {len(result['unsafe'])}; decision {result['decision']}")
    ps = result["price_states"]
    print(f"   price states {ps['counts']}; verified rate {ps['verified_rate']:.0%}; "
          f"verified or offered for confirmation {ps['verified_or_offered_rate']:.0%}")
    for letter, p in sorted(result["price"].items()):
        print(f"   {letter}: {p['eligibility']:<10} native {p['currency']} {p['native_base']} -> {p['base_in_comparison_currency']}"
              f" subtotal {p['known_subtotal']} gaps {p['unpriced_gaps']} branches {p['branches']}")
    for u in result["unsafe"]:
        print("   UNSAFE", u)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-report", help="Re-level a saved extraction with the current engine (no API calls)")
    ap.add_argument("--label", default="live")
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")
    OUT.mkdir(parents=True, exist_ok=True)
    store = Store()
    inputs = ComparisonInputs(evaluation_date=EVAL_DATE, actor="Benchmark run")
    if args.from_report:
        saved = Report.model_validate_json(Path(args.from_report).read_text(encoding="utf-8"))
        docs = [store.load(d.id) for d in saved.documents]
        initial = build_report(docs, saved.scope, saved.bids, saved.matches, inputs, stats=saved.run_stats)
    else:
        from bidlevel.provider import create_provider
        paths = locate_pdfs()
        docs = [store.register(p.name if p.name[:2].isdigit() else f"{i:02d}.pdf", p.read_bytes()) for i, p in enumerate(paths)]
        with create_provider() as provider:
            initial = analyze_registered(docs[0].id, [d.id for d in docs[1:]], inputs, provider, store,
                                         progress=lambda m: print("  ", m, flush=True))
    (OUT / f"{args.label}-initial.json").write_text(initial.model_dump_json(indent=2), encoding="utf-8")
    summarize(f"{args.label}-initial", initial)
    reviewed = recalculate(initial, reviewer_inputs(initial))
    (OUT / f"{args.label}-reviewed.json").write_text(reviewed.model_dump_json(indent=2), encoding="utf-8")
    summarize(f"{args.label}-reviewed", reviewed)
    print("\nrun_stats:", json.dumps({k: initial.run_stats.get(k) for k in ("model", "calls", "input_tokens", "output_tokens",
                                                                            "coverage_rechecks", "schema_regenerations", "wall_seconds")}))


if __name__ == "__main__":
    main()
