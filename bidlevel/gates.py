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
from .verify import canonical_unit, normalize, words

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
exclude excluded excludes excluding exclusion exclusions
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


# Context words say where or for what a service is delivered, not what it is: "site survey"
# and "site installation" share "site" but are different services.
_CONTEXT = {w[:5] for w in """site field area room plant project equipment assembly assemblies package
system systems panel panels lineup lineups unit units building location premises works final electrical
mechanical main base offered standard during after before following required complete""".split()}


def subject_stems(s: ScopeItem) -> set[str]:
    need = _stems(s.description) | _stems(s.source.quote) | _stems(s.trigger)
    return (need - _CONTEXT) or need


def evidence_text(f: Fact) -> str:
    """What the supplier actually wrote: the quote and its verified context.

    The model's attribute label and paraphrased value are never evidence of what a quote supports."""
    return f.source.quote + (" " + f.context.quote if f.context else "")


def subject_overlap(s: ScopeItem, f: Fact) -> bool:
    """Whether the quote itself mentions the requirement's subject (a shared non-context stem)."""
    need = subject_stems(s)
    return not need or bool(need & _stems(evidence_text(f)))


_LIST_SPLIT = re.compile(r",|;|&|\band\b|\bplus\b|\bas well as\b|\btogether with\b")
_BETWEEN = re.compile(r"\bbetween\b[^,;.]*")
_PREPOSITION = re.compile(r"\b(?:from|to|at|in|into|on|for|of|by|within|inside|across|through|via|up to)\b")


def missing_subjects(s: ScopeItem, facts: list[Fact]) -> list[str]:
    """Listed items of a presence requirement that no quote mentions: 'installation and
    commissioning' is only partly supported by 'installation is included'. Each item needs one
    of its own subject words in the evidence; qualifiers inside one item are not required."""
    have = set().union(*(_stems(evidence_text(f)) for f in facts)) if facts else set()
    # "between the sets and the panel", "to site", "for both lineups" say where, not what: drop them
    # so their "and" does not create a phantom deliverable.
    text = _BETWEEN.sub(" ", normalize(s.description))
    parts = [_PREPOSITION.split(p, 1)[0] for p in _LIST_SPLIT.split(text)]
    parts = [p for p in parts if _stems(p)]
    missing = []
    for part in parts:
        stems = (_stems(part) - _CONTEXT) or _stems(part)
        if not stems & have:
            missing.append(part.strip(" ."))
    return missing if len(missing) < len(parts) else []


_LIMITED_SERVICE = re.compile(r"\b(supervision|supervisory|supervise\w*|assistance|assist|advisory|advice|guidance|"
                              r"oversight|attendance|witness\w*|technical support|only|solely|limited to|partial\w*)\b")


def limited_service(s: ScopeItem, quote: str) -> str | None:
    """A limiting cue in the offer that the requirement itself does not use.

    "Installation supervision is included" does not offer installation; "only" or "limited to"
    narrows it. Returns the cue so the reviewer sees why the cell is qualified."""
    required = normalize(f"{s.description} {s.source.quote}")
    for m in _LIMITED_SERVICE.finditer(normalize(quote)):
        if not re.search(r"\b" + re.escape(m.group(1)[:6]), required):
            return m.group(1)
    return None


TOPIC_MISMATCH = "Linked evidence does not mention this requirement's subject"


# ------------------------------------------------------------ numeric properties
# Distinct quantities that share units. Patterns are matched in order and consumed, so
# "peak short-circuit current" is a peak value, not a short-circuit rating.
PROPERTIES = [
    ("peak_withstand", r"peak (?:withstand|making|short[- ]circuit)?\s*(?:current|capacity|rating)?|\bipk\b|making capacity"),
    ("short_time_withstand", r"short[- ]time (?:withstand )?(?:current|rating)?|\bicw\b|\d+\s*(?:s|sec|second)s? withstand"),
    ("short_circuit", r"short[- ]circuit|\bsccr\b|fault (?:level|current|rating)|interrupting|breaking capacity|\bic[us]\b|withstand"),
    ("rated_current", r"(?:rated|continuous|nominal|normal) (?:operating )?current|ampacity|current rating"),
    ("sound", r"sound (?:pressure|power)|noise|acoustic"),
    ("fuel_autonomy", r"autonomy|run ?time|fuel (?:tank|capacity)"),
]


SINGLE_PROPERTY_UNITS = {"hz", "khz", "v", "kv", "db", "db(a)", "dba", "kva", "kw", "kvar"}


def properties_in(text: str) -> set[str]:
    t, found = normalize(text), set()
    for name, pattern in PROPERTIES:
        if re.search(pattern, t):
            found.add(name)
            t = re.sub(pattern, " ", t)
    return found


def numeric_property(s: ScopeItem, f: Fact) -> str:
    """'match', 'mismatch' or 'uncertain': does the quote describe the required quantity?

    Same units are not the same property: peak withstand current (kA) does not establish a
    short-circuit rating (kA). With no recognised property the quote must name the subject."""
    need = properties_in(f"{s.description} {s.source.quote}")
    have = properties_in(evidence_text(f))
    if need and have:
        return "match" if need & have else "mismatch"
    # A unit that measures only one quantity (Hz is frequency) settles it; kA, days and % do not.
    if canonical_unit(s.unit) in SINGLE_PROPERTY_UNITS and canonical_unit(f.unit) == canonical_unit(s.unit):
        return "match"
    subject = subject_stems(s) - _stems(s.unit)
    quote = _stems(evidence_text(f))
    if not subject or subject & quote:
        return "match"
    return "uncertain"


_COMPARATIVE = re.compile(r"\b(?:not|no) (?:less|more|lower|higher|greater|fewer|below|above|exceed\w*|later|earlier)\b")
_DENIAL = re.compile(r"\b(?:not|no|never|cannot|without|neither|nor)\b|n't\b")


def denies_value(f: Fact) -> bool:
    """The quote or the extraction says the value is NOT offered ('the rating is not 65 kA').

    Comparator phrases ('not less than 65 kA') are affirmative and do not count."""
    if f.assertion == "negated":
        return True
    t = _COMPARATIVE.sub(" ", normalize(f.source.quote))
    number = re.escape(f.value_text.strip().split()[0]) if f.value_text.strip() else ""
    return bool(number) and bool(re.search(r"(?:" + _DENIAL.pattern + r")[^.;]{0,40}?(?<![\d.])" + number + r"(?![\d])", t))


# ---------------------------------------------------------- revision precedence
_SUPERSEDES = re.compile(r"\b(supersed\w*|replac\w*|overrid\w*|takes? precedence|prevail\w*|govern\w*|cancel\w*|"
                         r"in lieu of|amend\w*|revises?|revised)\b")
_NONBINDING = re.compile(r"\b(draft|unsigned|not signed|for discussion|for information|indicative|not binding|"
                         r"non[- ]binding|subject to (?:signature|confirmation|approval)|budgetary|preliminary)\b")
_EXCEPT = re.compile(r"\b(?:except(?: for)?|excluding|other than|apart from|save for|but not|with the exception of)\b")
_ONLY = re.compile(r"\b(only|solely|limited to)\b")
_REVISION = re.compile(r"\b(?:rev(?:ision)?\.?\s*[a-z0-9]+|addend\w*\s*[a-z0-9]*|amendment\s*[a-z0-9]*|annex\s*[a-z0-9]*)\b")
_CLAUSE_WORDS = _stems("revision revisions addendum amendment annex quotation offer document clause previous earlier "
                       "later supersede supersedes superseded replaces replace override overrides prevails governs "
                       "precedence cancels amends revises entirety whole respects terms")
_MONEY_WORDS = re.compile(r"\b(price|prices|pricing|cost|costs|amount|total|totals|rate|rates|commercial)\b")


def precedence_record(p: PrecedenceClause) -> dict:
    """Explicit reading of a precedence clause from its own quote.

    Returns replacing/replaced revisions, the subjects it replaces ('all' or listed), the subjects
    it exempts, and whether it is a binding supersession at all. Model-supplied fields can only
    narrow this reading, never widen it."""
    t = normalize(p.source.quote)
    record = {"clause_id": p.id, "quote": p.source.quote, "binding": True, "reason": "",
              "revisions": _REVISION.findall(t), "subjects": "all", "excluded": set()}
    if not _SUPERSEDES.search(t):
        record.update(binding=False, reason="it does not say that anything is superseded or replaced")
        return record
    if _NONBINDING.search(t):
        record.update(binding=False, reason=f"it is marked {_NONBINDING.search(t).group(1)}, so it cannot govern")
        return record
    main, _, exempt = _EXCEPT.split(t, 1)[0], None, (_EXCEPT.split(t, 1)[1] if _EXCEPT.search(t) else "")
    if exempt:
        record["excluded"] = (_stems(exempt) - _CLAUSE_WORDS) | ({"price"} if _MONEY_WORDS.search(exempt) else set())
    if _ONLY.search(main):
        subjects = (_stems(_REVISION.sub(" ", main)) - _CLAUSE_WORDS) | ({"price"} if _MONEY_WORDS.search(main) else set())
        record["subjects"] = subjects
    topic = lambda s: _stems(s) | ({"price"} if _MONEY_WORDS.search(normalize(s)) else set())
    if p.subjects:
        listed = set().union(*(topic(s) for s in p.subjects))
        record["subjects"] = listed if record["subjects"] == "all" else record["subjects"] & listed
    if p.excluded_subjects:
        record["excluded"] |= set().union(*(topic(s) for s in p.excluded_subjects))
    return record


def fact_subjects(f: Fact) -> set[str]:
    return (_stems(f.source.quote) - _CONTEXT) | ({"price"} if f.kind == "price" else set())


def precedence_covers(p: PrecedenceClause, f: Fact) -> bool:
    """Whether this clause authorizes treating the fact as superseded. Conservative: a non-binding
    clause covers nothing, an exempted subject is never covered, a limited clause covers only the
    subjects it names, and an empty or unreadable subject covers nothing."""
    record = precedence_record(p)
    subject = fact_subjects(f)
    if not record["binding"] or not subject or subject & record["excluded"]:
        return False
    return record["subjects"] == "all" or bool(subject & record["subjects"])


# ------------------------------------------------------- specification coverage
_CLAUSE_CUE = re.compile(r"\b(shall|must|is required|are required|required to|at least|not less than|minimum|maximum|not exceed)\b")


_CLAUSE_ID = re.compile(r"^(?:[A-Z]{1,4}[-.]?\d+(?:\.\d+)*[.:)]?|\(?\d+(?:\.\d+)*[.:)]?|\(?[a-z]\))\s+")


def _covers(cited: list[str], sentence: list[str]) -> bool:
    """A cited quote covers a sentence if either contains the other or they share at least 80% of words."""
    quote, text = " ".join(cited), " ".join(sentence)
    if quote in text or text in quote:
        return True
    a, b = set(cited), set(sentence)
    numbers = lambda ws: {w for w in ws if w[0].isdigit()}
    # Similar wording with a different value ("65 kA" vs "50 kA") is a different requirement.
    return numbers(a) == numbers(b) and len(a & b) >= 0.8 * min(len(a), len(b))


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
                # Table cells and clause numbers ("MUST HAVE | R07 The assembly shall ...") are not wording.
                body = _CLAUSE_ID.sub("", sentence.split("|")[-1].strip())
                w = words(body)
                if len(w) < 4 or not _CLAUSE_CUE.search(normalize(body)):
                    continue
                if any(_covers(c, w) for c in cited if c):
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
