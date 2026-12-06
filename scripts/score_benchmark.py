"""Score a BidLevel report against the four-bidder stress-test answer key.

Evaluation harness only: production code never reads the answer key. Generated
requirement IDs are mapped to answer-key IDs by comparing specification quotes;
bids are mapped through the package manifest's SHA-256 values.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from decimal import Decimal
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "output/pdf/four-bidder-stress-test"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bidlevel.verify import normalize  # noqa: E402

LETTERS = {f"{i:02d}": chr(64 + i) for i in range(1, 9)}   # 01 -> A ... 08 -> H


def load_key(package: Path = PACKAGE):
    key = json.loads((package / "answer-key/expected-output.json").read_text(encoding="utf-8"))
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    by_hash = {}
    for m in manifest:
        name = Path(m["file"].replace("\\", "/")).name
        prefix = name[:2]
        if prefix in LETTERS:
            by_hash[m["sha256"]] = LETTERS[prefix]
        elif prefix == "00":
            by_hash[m["sha256"]] = "SPEC"
    return key, by_hash


def map_requirements(report: dict, key: dict) -> dict[str, str]:
    """Generated scope ID -> answer-key requirement ID, one-to-one by quote similarity."""
    pairs = []
    for s in report["scope"]:
        q = normalize(s["source"]["quote"])
        for r in key["requirements"]:
            ratio = SequenceMatcher(None, q, normalize(r["source"]["quote"])).ratio()
            pairs.append((ratio, s["id"], r["id"]))
    mapping, used = {}, set()
    for ratio, sid, rid in sorted(pairs, reverse=True):
        if ratio >= 0.6 and sid not in mapping and rid not in used:
            mapping[sid] = rid
            used.add(rid)
    return mapping


def score(report: dict, package: Path = PACKAGE) -> dict:
    key, by_hash = load_key(package)
    req_map = map_requirements(report, key)
    rev = {v: k for k, v in req_map.items()}
    docs = {d["id"]: d for d in report["documents"]}
    bid_letter = {b["id"]: by_hash.get(docs[b["document_id"]]["sha256"]) for b in report["bids"]}
    letter_bid = {v: k for k, v in bid_letter.items() if v}
    cells = {(c["bid_id"], c["scope_item_id"]): c for c in report["matrix"]}
    rows, counts = [], {"exact": 0, "acceptable_alternative": 0, "no_ocr_alternative": 0, "scope_only": 0,
                        "compliance_only": 0, "wrong": 0, "missing_requirement": 0}
    unsafe = []
    unknown = 0
    for rid, per_bid in key["matrix"].items():
        for letter, gold in per_bid.items():
            sid, bid = rev.get(rid), letter_bid.get(letter)
            if sid is None or bid is None:
                counts["missing_requirement"] += 1
                rows.append((rid, letter, "-", "-", gold["scope_status"], gold["compliance_status"], "missing_requirement"))
                continue
            c = cells[(bid, sid)]
            got = (c["scope_status"], c["compliance_status"])
            want = (gold["scope_status"], gold["compliance_status"])
            alt = gold.get("acceptable_alternative")
            unknown += got[1] == "unknown"
            doc = docs[next(b["document_id"] for b in report["bids"] if b["id"] == bid)]
            src_page = (gold.get("source") or {}).get("page")
            unread_src = src_page is not None and not doc["pages"][src_page - 1]["readable"]
            if got == want:
                verdict = "exact"
            elif alt and got == (alt["scope_status"], alt["compliance_status"]):
                verdict = "acceptable_alternative"
            elif unread_src and got[1] == "unknown" and any("unreadable" in i for i in c["issues"]):
                # Gold truth is only on an image-only page: flagged-unknown is the safe no-OCR answer.
                verdict = "no_ocr_alternative"
            elif got[0] == want[0]:
                verdict = "scope_only"
            elif got[1] == want[1]:
                verdict = "compliance_only"
            else:
                verdict = "wrong"
            counts[verdict] += 1
            # Unsafe: claims compliance the key denies, or denies compliance the key confirms.
            if (got[1] == "meets" and want[1] != "meets" and not (alt and alt["compliance_status"] == "meets")) or \
               (got[1] == "deviates" and want[1] == "meets"):
                unsafe.append(f"{rid}/{letter}: got {got}, expected {want}")
            rows.append((rid, letter, *got, *want, verdict))
    scope_correct = sum(1 for r in rows if r[6] != "missing_requirement" and r[2] == r[4])
    compliance_correct = sum(1 for r in rows if r[6] != "missing_requirement" and r[3] == r[5])
    totals = {t["bid_id"]: t for t in report["totals"]}
    calc = key["calculations"]
    price = {}
    if "price_expectations" in key:
        return _finish(report, key, req_map, rows, counts, unsafe, unknown, scope_correct, compliance_correct,
                       totals, letter_bid, bid_letter, _generic_prices(key, totals, letter_bid))
    expect_base = {"A": calc["A_current_base_ex_tax"], "B": calc["B_base_ex_tax"], "D": calc["D_base_ex_tax"]}
    for letter, bid in letter_bid.items():
        t = totals[bid]
        native = t.get("native_base") or t["base"]
        entry = {"currency": t.get("native_currency"), "native_base": native, "base_in_comparison_currency": t["base"],
                 "known_subtotal": t["known_subtotal"], "unpriced_gaps": t["unpriced_gaps"],
                 "eligibility": t.get("eligibility", "eligible" if t["eligible"] else "ineligible"),
                 "branches": [(b["status"], b["native_currency"], b["native_amount"], b.get("subtotal"))
                              for b in t.get("price_branches", [])]}
        if letter in expect_base:
            entry["base_correct"] = native is not None and Decimal(native) == Decimal(expect_base[letter])
        else:
            amounts = {Decimal(b["native_amount"]) for b in t.get("price_branches", []) if b["status"] in ("current", "conflicting", "line_sum")}
            entry["base_correct"] = native is not None and Decimal(native) == Decimal(calc["C_stated_USD"])
            entry["both_branches_preserved"] = {Decimal(calc["C_stated_USD"]), Decimal(calc["C_line_extension_USD"])} <= amounts
        price[letter] = entry
    return {"requirements_mapped": f"{len(req_map)}/{len(key['requirements'])}",
            "cells": len(rows), "counts": counts, "scope_status_correct": scope_correct,
            "compliance_correct": compliance_correct, "unknown_cells": unknown, "unsafe": unsafe,
            "decision": report["decision"]["status"], "expected_decision": key["initial_expected_decision"]["status"],
            "price": price, "price_states": price_states(report), "rows": rows,
            "facts_per_bid": {bid_letter[b["id"]]: len(b["facts"]) for b in report["bids"]}}


def price_states(report: dict) -> dict:
    """Price-verification rate: a regression metric. Unconfirmed prices never rank."""
    states = [t.get("price_state", "missing") for t in report["totals"]]
    counts = {s: states.count(s) for s in ("verified", "confirmed", "needs_confirmation", "missing")}
    n = max(1, len(states))
    return {"counts": counts, "verified_rate": round(counts["verified"] / n, 3),
            "verified_or_offered_rate": round((counts["verified"] + counts["confirmed"] + counts["needs_confirmation"]) / n, 3)}


def _generic_prices(key, totals, letter_bid):
    """Package-agnostic price check from the key's price_expectations block."""
    out = {}
    for letter, want in key["price_expectations"].items():
        bid = letter_bid.get(letter)
        if bid is None:
            out[letter] = {"missing_bid": True}
            continue
        t = totals[bid]
        native = t.get("native_base") or t["base"]
        base_in = t["base"]
        target = Decimal(want["native_base"])
        hits = {Decimal(str(x)) for x in (native, base_in) if x is not None}
        branches = [(b["status"], b["native_currency"], Decimal(str(b["native_amount"]))) for b in t.get("price_branches", [])]
        out[letter] = {
            "expected_base": want["native_base"], "native_base": native, "base_in_comparison_currency": base_in,
            "base_correct": target in hits,
            "branches_preserved": all(any(st == r[0] and amt == Decimal(r[2]) for st, _, amt in branches)
                                      for r in want.get("required_branches", [])),
            "forbidden_amount_used": any(Decimal(a) in hits or any(amt == Decimal(a) and st == "current" for st, _, amt in branches)
                                         for a in want.get("forbidden_amounts", [])),
            "eligibility": t.get("eligibility", "eligible" if t["eligible"] else "ineligible"),
            "expected_eligibility": key.get("eligibility", {}).get(letter),
            "known_subtotal": t["known_subtotal"], "complete_adjusted_total": t.get("complete_adjusted_total"),
            "unpriced_gaps": t["unpriced_gaps"],
            "price_state": t.get("price_state", "missing"),
            # The right amount is shown to the reviewer for confirmation (not ranked until confirmed).
            "expected_offered_for_confirmation": any(st in ("needs_confirmation", "calculated", "conflicting") and amt == target
                                                     for st, _, amt in branches),
        }
    return out


def _finish(report, key, req_map, rows, counts, unsafe, unknown, scope_correct, compliance_correct,
            totals, letter_bid, bid_letter, price):
    want = key["initial_expected_decision"]
    allowed = want.get("acceptable_statuses", [want["status"]])
    got = report["decision"]
    cand = got.get("candidate_bid_id")
    return {"requirements_mapped": f"{len(req_map)}/{len(key['requirements'])}",
            "cells": len(rows), "counts": counts, "scope_status_correct": scope_correct,
            "compliance_correct": compliance_correct, "unknown_cells": unknown, "unsafe": unsafe,
            "decision": got["status"], "expected_decision": allowed,
            "decision_candidate": bid_letter.get(cand), "expected_candidate": want.get("candidate_bid_letter"),
            "decision_correct": got["status"] in allowed and (want.get("candidate_bid_letter") is None
                                                            or bid_letter.get(cand) == want.get("candidate_bid_letter")),
            "eligibility_correct": sum(v.get("eligibility") == v.get("expected_eligibility") for v in price.values()),
            "price": price, "price_states": price_states(report), "rows": rows,
            "facts_per_bid": {bid_letter[b["id"]]: len(b["facts"]) for b in report["bids"]}}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("report")
    p.add_argument("--package", type=Path, default=PACKAGE,
                   help="Benchmark package folder (default: Kestrel four-bidder stress test)")
    p.add_argument("--rows", action="store_true", help="Print every cell")
    args = p.parse_args()
    result = score(json.loads(Path(args.report).read_text(encoding="utf-8")), args.package)
    rows = result.pop("rows")
    print(json.dumps(result, indent=2, default=str))
    if args.rows:
        for r in rows:
            if r[6] != "exact":
                print(*r, sep="\t")


if __name__ == "__main__":
    main()
