from __future__ import annotations

import json
import time
from datetime import date
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .engine import build_report
from .ingest import Store
from .provider import ExtractionProvider
from .schemas import Bid, BidMatches, ComparisonInputs, ScopeItem

ROOT = Path(__file__).resolve().parents[1]


def demo_data() -> dict:
    """Read fixture definitions; generate missing client-side sample PDFs."""
    data = json.loads((ROOT / "data" / "demo" / "extractions.json").read_text(encoding="utf-8"))
    if any(not (ROOT / "data" / "demo" / filename).is_file() for filename in data["documents"]):
        # PDFs are deliberately gitignored. Rebuild only the disclosed fictional
        # demo inputs on a fresh checkout; arbitrary uploads never use this path.
        subprocess.run([sys.executable, str(ROOT / "scripts" / "create_demo.py")],
                       cwd=ROOT, check=True, capture_output=True, text=True)
        data = json.loads((ROOT / "data" / "demo" / "extractions.json").read_text(encoding="utf-8"))
    return data


def demo(store: Store | None = None, *, priced_warranty=True):
    store = store or Store()
    data = demo_data()
    docs = {}
    for filename in data["documents"]:
        path = ROOT / "data" / "demo" / filename
        docs[filename] = store.register(filename, path.read_bytes())

    def attach(source):
        doc = docs[source.pop("filename")]
        source.update(document_id=doc.id, file_hash=doc.sha256)

    for s in data["scope"]:
        attach(s["source"])
    for b in data["bids"]:
        b["document_id"] = docs[b.pop("filename")].id
        for f in b["facts"]:
            attach(f["source"])
    scope = [ScopeItem.model_validate(s) for s in data["scope"]]
    bids = [Bid.model_validate(b) for b in data["bids"]]
    matches = [BidMatches.model_validate(m) for m in data["matches"]]
    if not priced_warranty:
        data["inputs"]["adjustments"] = [a for a in data["inputs"]["adjustments"] if a["scope_item_id"] != "S-05"]
    report = build_report(list(docs.values()), scope, bids, matches, ComparisonInputs.model_validate(data["inputs"]),
                          project="Data Center Alpha · 480 V switchgear", mode="demo",
                          stats={"model": "Fixture extraction (no AI calls)", "calls": 0, "input_tokens": 0,
                                 "output_tokens": 0, "cost_usd": "0", "seconds": 0, "mode": "demo"})
    store.save(report)
    return report


def analyze_registered(spec_document_id: str, bid_document_ids: list[str], inputs: ComparisonInputs,
                       provider: ExtractionProvider, store: Store, progress: Callable[[str], None] = lambda _: None):
    if not 2 <= len(bid_document_ids) <= 8:
        raise ValueError("Upload 2-8 supplier bids.")
    if len(set([spec_document_id, *bid_document_ids])) != len(bid_document_ids) + 1:
        raise ValueError("Each spec/bid must be a distinct document; duplicate uploads are not separate offers.")
    started = time.monotonic()
    spec = store.load(spec_document_id)
    bid_docs = [store.load(i) for i in bid_document_ids]
    if sum(len(p.text) for d in [spec, *bid_docs] for p in d.pages) > 350000:
        raise ValueError("This prototype accepts up to 350,000 extracted characters per package; split this package.")
    progress("Extracting requirements from the specification…")
    scope = provider.extract_scope(spec)
    bids, matches = [], []
    for i, doc in enumerate(bid_docs, 1):
        progress(f"Reading bid {i}/{len(bid_docs)} · {doc.name}")
        b = provider.extract_bid(doc, f"bid-{i}", scope)
        progress(f"Matching evidence for bid {i}/{len(bid_docs)}")
        matches.append(provider.match(scope, b))
        bids.append(b)
        # Persist completed extraction stages so API errors do not destroy work.
        stage = store.root / "runs" / f"partial-{spec.sha256[:12]}-{i}.json"
        stage.write_text(json.dumps({"scope": [s.model_dump(mode="json") for s in scope],
                                     "bid": b.model_dump(mode="json"), "matches": matches[-1].model_dump(mode="json"),
                                     "stats": provider.stats}, indent=2), encoding="utf-8")
    progress("Checking citations, compliance and comparison totals…")
    if inputs.evaluation_date is None:
        # Validity/expiry is judged as of a recorded date, never an implicit clock.
        inputs = inputs.model_copy(update={"evaluation_date": date.today()})
    stats = dict(provider.stats, wall_seconds=round(time.monotonic() - started, 2))
    report = build_report([spec, *bid_docs], scope, bids, matches, inputs, stats=stats)
    store.save(report)
    return report
