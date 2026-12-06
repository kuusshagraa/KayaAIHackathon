"""Deterministic trust gates between located evidence and a decision.

A quote that exists on its page is not proof that it supports the conclusion drawn
from it. These checks are deliberately conservative and lexical: they reject or
escalate interpretations the wording contradicts; they never approve anything on
their own. Ambiguity is left to the reviewer through the baseline approval gate.
"""
from __future__ import annotations

import hashlib
import json
import re

from .schemas import Document, Fact, PrecedenceClause, ScopeItem
from .verify import normalize, words

# ---------------------------------------------------------------- comparators
_GTE = r"(?:at least|not less than|no less than|minimum(?: of)?|min\.?|or (?:more|greater|higher|above)|greater than or equal to|≥|>=|not below|not lower than)"
_LTE = r"(?:at most|not more than|no more than|maximum(?: of)?|max\.?|or (?:less|fewer|lower|below)|less than or equal to|≤|<=|not (?:to )?exceed\w*|shall not exceed|up to|within|no later than|not later than)"
_EQ = r"(?:exactly|equal to|precisely)"
_GTE, _LTE, _EQ = (rf"(?<!\w){x}(?!\w)" for x in (_GTE, _LTE, _EQ))


def comparator_language(quote: str) -> str | None:
    """The comparator the requirement wording states, or None when absent or ambiguous.

    'not less than' is consumed as a minimum before the maximum cues are searched, so
    it cannot also read as 'less than'."""
    t = normalize(quote)
    found = set()
    if re.search(_GTE, t):
        found.add("gte")
        t = re.sub(_GTE, " ", t)
    if re.search(_LTE, t):
        found.add("lte")
    if re.search(_EQ, t):
        found.add("eq")
    return found.pop() if len(found) == 1 else None


def comparator_conflict(s: ScopeItem) -> str | None:
    """An issue when the typed comparator contradicts explicit requirement wording."""
    if s.comparator not in ("gte", "lte", "eq") or (s.expected is None and s.expected_date is None):
        return None
    stated = comparator_language(s.source.quote)
    if stated is None or stated == s.comparator:
        return None
    names = {"gte": "a minimum (≥)", "lte": "a maximum (≤)", "eq": "an exact value (=)"}
    return (f"Comparator mismatch: the requirement wording states {names[stated]}, but the typed requirement "
            f"uses {names[s.comparator]}. Correct the requirement before comparing.")


# ------------------------------------------------------------ subject overlap
_STOP = set("""a an and are as at be been being by for from has have in into is it its of on or per shall
should the their this to was were will with all any each other than such that these those which who whom
include includes included including inclusion provide provided provides providing supply supplied supplies
scope offer offered offers bid quote quotation price prices base item items part parts work works service
services vendor supplier contractor owner purchaser buyer shall must required requirement requirements
complete completed full fully one two per also only not no yes our your we you they them""".split())


def _stems(text: str) -> set[str]:
    out = set()
    for w in words(text):
        if len(w) < 4 or w in _STOP or w[0].isdigit():
            continue
        out.add(w[:5])
    return out


def subject_overlap(s: ScopeItem, f: Fact) -> bool:
    """Whether the fact mentions the requirement's subject at all (shared content stem)."""
    need = _stems(s.description) | _stems(s.source.quote) | _stems(s.trigger)
    have = _stems(f.attribute) | _stems(f.value_text) | _stems(f.source.quote)
    return not need or bool(need & have)


TOPIC_MISMATCH = "Linked evidence does not mention this requirement's subject"


# ---------------------------------------------------------- revision precedence
_LIMITED = re.compile(r"\b(only|solely|limited to|except|excluding|apart from|other than|save for)\b")


def precedence_covers(p: PrecedenceClause, f: Fact) -> bool:
    """Whether a precedence clause can authorize discarding this superseded fact.

    A clause with no limiting wording ("Revision B supersedes Revision A") applies to
    the whole earlier revision. A limited clause ("... price only") covers a fact only
    when the fact's subject appears in the clause's own quote."""
    text = normalize(p.source.quote)
    if not _LIMITED.search(text):
        return True
    subject = _stems(f.attribute) | _stems(f.value_text) | ({"price"} if f.kind == "price" else set())
    clause = _stems(p.source.quote) | ({"price"} if re.search(r"\b(price|prices|pricing|cost|amount|total)\b", text) else set())
    return bool(subject & clause)


# ------------------------------------------------------- specification coverage
_CLAUSE_CUE = re.compile(r"\b(shall|must|is required|are required|required to|at least|not less than|minimum|maximum|not exceed)\b")


def uncovered_clauses(spec_docs: list[Document], scope: list[ScopeItem], limit: int = 12) -> list[str]:
    """Readable requirement-like sentences on spec pages that no extracted requirement cites.

    A recall check on the extraction: it cannot prove a sentence is a requirement, so the
    result asks for baseline review rather than blocking eligibility on its own."""
    cited = [words(s.source.quote) for s in scope]
    found = []
    for d in spec_docs:
        for p in d.pages:
            if not p.readable:
                continue
            for sentence in re.split(r"(?<=[.;:])\s+|\n+", p.text):
                w = words(sentence)
                if len(w) < 4 or not _CLAUSE_CUE.search(normalize(sentence)):
                    continue
                joined = " ".join(w)
                if any(" ".join(c) in joined or joined in " ".join(c) for c in cited if c):
                    continue
                found.append(f"{d.name} p{p.number}: \"{sentence.strip()[:140]}\"")
                if len(found) >= limit:
                    return found
    return found


def unread_spec_pages(spec_docs: list[Document]) -> list[str]:
    return [f"{d.name} p{p.number}" for d in spec_docs for p in d.pages if not p.readable]


def scope_fingerprint(scope: list[ScopeItem]) -> str:
    """Stable hash of the typed requirement list a reviewer approves; any edit invalidates approval."""
    rows = [s.model_dump(mode="json") for s in sorted(scope, key=lambda s: s.id)]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]
