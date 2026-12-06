from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime, timezone
from uuid import uuid4
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .engine import build_report
from .gates import scope_fingerprint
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


EXTRACTOR_VERSION = "2026-12-06.3"


def extraction_config(provider: ExtractionProvider) -> dict:
    """Everything that changes what extraction returns: provider, model, prompts, schemas, version."""
    from . import provider as P
    prompts = {k: v for k, v in sorted(vars(P).items()) if isinstance(v, str) and (k.endswith("PROMPT") or k == "INSTRUCTIONS")}
    schemas = {n: getattr(P, n).model_json_schema() for n in ("ScopeDraft", "BidDraft", "MatchDraft")}
    return {"provider": provider.stats.get("provider", type(provider).__name__), "model": getattr(provider, "model", ""),
            "extractor_version": EXTRACTOR_VERSION,
            "prompts_sha256": hashlib.sha256(json.dumps(prompts, sort_keys=True).encode()).hexdigest(),
            "schemas_sha256": hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest()}


def stage_key(config: dict, *parts: str) -> str:
    return hashlib.sha256(json.dumps([config, *parts], sort_keys=True).encode()).hexdigest()[:24]


class RunManifest:
    """One file per run: identity, configuration, documents and the state of every stage."""

    def __init__(self, store: Store, config: dict, spec, bid_docs):
        self.run_id = uuid4().hex
        self.path = store.root / "runs" / f"manifest-{self.run_id}.json"
        self.data = {"run_id": self.run_id, "started": datetime.now(timezone.utc).isoformat(), "status": "running",
                     "config": config, "documents": [{"role": "spec", "id": spec.id, "sha256": spec.sha256}]
                     + [{"role": f"bid-{i}", "id": d.id, "sha256": d.sha256} for i, d in enumerate(bid_docs, 1)],
                     "stages": []}
        self.save()

    def stage(self, name: str, key: str, status: str):
        self.data["stages"] = [s for s in self.data["stages"] if s["name"] != name] + [
            {"name": name, "key": key, "status": status, "at": datetime.now(timezone.utc).isoformat()}]
        self.save()

    def finish(self, status: str, **extra):
        self.data.update(status=status, finished=datetime.now(timezone.utc).isoformat(), **extra)
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")


def analyze_registered(spec_document_id: str, bid_document_ids: list[str], inputs: ComparisonInputs,
                       provider: ExtractionProvider, store: Store, progress: Callable[[str], None] = lambda _: None):
    """Run a package. Completed extraction stages are cached under a key of document hashes,
    provider, model, prompts and schemas, so a retry after a failure resumes them without new
    model calls; any change to those inputs starts the stage fresh."""
    if not 2 <= len(bid_document_ids) <= 8:
        raise ValueError("Upload 2-8 supplier bids.")
    if len(set([spec_document_id, *bid_document_ids])) != len(bid_document_ids) + 1:
        raise ValueError("Each spec/bid must be a distinct document; duplicate uploads are not separate offers.")
    started = time.monotonic()
    spec = store.load(spec_document_id)
    bid_docs = [store.load(i) for i in bid_document_ids]
    if sum(len(p.text) for d in [spec, *bid_docs] for p in d.pages) > 350000:
        raise ValueError("This prototype accepts up to 350,000 extracted characters per package; split this package.")
    config = extraction_config(provider)
    manifest = RunManifest(store, config, spec, bid_docs)
    stages = store.root / "stages"
    stages.mkdir(exist_ok=True)
    resumed = []

    def cached(name, key):
        path = stages / f"{key}.json"
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("key") == key:
                    resumed.append(name)
                    manifest.stage(name, key, "resumed")
                    return data
            except ValueError:
                pass  # A damaged cache file is ignored and the stage is redone.
        return None

    def save(name, key, payload):
        (stages / f"{key}.json").write_text(json.dumps({"key": key, "config": config, **payload}, indent=2), encoding="utf-8")
        manifest.stage(name, key, "done")

    try:
        key = stage_key(config, "scope", spec.sha256)
        hit = cached("scope", key)
        if hit:
            scope = [ScopeItem.model_validate(s) for s in hit["scope"]]
        else:
            progress("Extracting requirements from the specification…")
            manifest.stage("scope", key, "running")
            scope = provider.extract_scope(spec)
            save("scope", key, {"scope": [s.model_dump(mode="json") for s in scope]})
        bids, matches = [], []
        fingerprint = scope_fingerprint(scope)
        for i, doc in enumerate(bid_docs, 1):
            name, key = f"bid-{i}", stage_key(config, "bid", f"bid-{i}", doc.sha256, fingerprint)
            hit = cached(name, key)
            if hit:
                b, m = Bid.model_validate(hit["bid"]), BidMatches.model_validate(hit["matches"])
            else:
                manifest.stage(name, key, "running")
                progress(f"Reading bid {i}/{len(bid_docs)} · {doc.name}")
                b = provider.extract_bid(doc, f"bid-{i}", scope)
                progress(f"Matching evidence for bid {i}/{len(bid_docs)}")
                m = provider.match(scope, b)
                # Persist completed stages so an API error does not destroy work.
                save(name, key, {"bid": b.model_dump(mode="json"), "matches": m.model_dump(mode="json")})
            bids.append(b)
            matches.append(m)
    except Exception as exc:
        manifest.finish("failed", error=f"{type(exc).__name__}: {str(exc)[:300]}",
                        resume="Run the same package again: completed stages are reused without model calls.")
        raise
    progress("Checking citations, compliance and comparison totals…")
    if inputs.evaluation_date is None:
        # Validity/expiry is judged as of a recorded date, never an implicit clock.
        inputs = inputs.model_copy(update={"evaluation_date": date.today()})
    stats = dict(provider.stats, wall_seconds=round(time.monotonic() - started, 2), run_manifest=manifest.run_id,
                 resumed_stages=resumed, extraction_config=config)
    report = build_report([spec, *bid_docs], scope, bids, matches, inputs, stats=stats)
    store.save(report)
    manifest.finish("completed", report=f"{report.run_id}-v{report.report_version}")
    return report
