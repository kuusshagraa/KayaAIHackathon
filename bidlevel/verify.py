import re
import unicodedata
from decimal import Decimal, InvalidOperation

from .schemas import Document, Source, EvidenceCheck, Fact


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def parse_number(text: str) -> Decimal:
    text = text.strip().casefold().replace(",", "")
    multiplier = Decimal(1)
    for suffix, factor in [("crore", "10000000"), ("lakh", "100000"), ("million", "1000000")]:
        if text.endswith(suffix):
            text = text[:-len(suffix)].strip()
            multiplier = Decimal(factor)
            break
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text):
        raise ValueError(f"Ambiguous numeric text: {text!r}")
    value = Decimal(text) * multiplier
    if not value.is_finite():
        raise ValueError("Nonfinite numeric value.")
    return value


def verify_source(source: Source, docs: dict[str, Document], value: str | None = None) -> EvidenceCheck:
    issues = []
    doc = docs.get(source.document_id)
    if doc is None or doc.sha256 != source.file_hash or source.page_index > len(doc.pages):
        return EvidenceCheck(location="not_found", value_valid=False, issues=["Document hash/page mismatch or source unavailable."])
    page = doc.pages[source.page_index - 1]
    if not page.readable:
        return EvidenceCheck(location="unreadable", value_valid=False, issues=["Source page is not readable."])
    quote = normalize(source.quote)
    found = quote in normalize(page.text)
    if not found:
        issues.append("Exact normalized quote not found on its cited page.")
    # Require boundaries to stop '50' matching '150' or '5' matching '50'.
    valid = value is None or bool(re.search(r"(?<!\w)" + re.escape(normalize(value)) + r"(?!\w)", quote))
    if not valid:
        issues.append("Copied value is not present as a complete token in the quote.")
    return EvidenceCheck(location="exact_normalized" if found else "not_found", value_valid=valid, issues=issues)


def unit_in_quote(unit: str, quote: str) -> bool:
    units = {"inr": ["inr", "₹", "rupees", "rupee"], "usd": ["usd", "us$"], "eur": ["eur", "€"],
             "gbp": ["gbp", "£"], "ka": ["ka"], "a": ["a", "amp", "amps", "amperes"],
             "v": ["v", "volt", "volts"], "kv": ["kv"], "years": ["year", "years"],
             "months": ["month", "months"], "weeks": ["week", "weeks"], "days": ["day", "days"]}
    return bool(unit) and any(re.search(r"(?<!\w)"+re.escape(u)+r"(?!\w)",normalize(quote))
                              for u in units.get(unit.casefold(),[unit.casefold()]))


def verify_fact(fact: Fact, docs: dict[str, Document]) -> EvidenceCheck:
    result = verify_source(fact.source, docs, fact.value_text if fact.kind in ("numeric", "price", "vendor") else None)
    quote = normalize(fact.source.quote)
    if fact.kind in ("numeric", "price"):
        try:
            parse_number(fact.value_text)
        except (ValueError, InvalidOperation):
            result.value_valid = False
            result.issues.append("Numeric value cannot be normalized safely.")
        if not unit_in_quote(fact.unit,quote):
            result.value_valid = False
            result.issues.append("Unit/currency is not explicit in the evidence.")
    if fact.scope_status == "included" and re.search(r"\b(not included|excluded|by others|not provided)\b", quote):
        result.value_valid = False
        result.issues.append("An inclusion conflicts with exclusion wording; review interpretation.")
    return result


def usable(check: EvidenceCheck) -> bool:
    return check.location == "exact_normalized" and check.value_valid


def convert_unit(value: Decimal, unit: str, target: str) -> Decimal | None:
    aliases = {"year": "years", "month": "months", "week": "weeks", "day": "days"}
    a, b = aliases.get(unit.casefold(), unit.casefold()), aliases.get(target.casefold(), target.casefold())
    if a == b:
        return value
    families = [{"a": Decimal(1), "ka": Decimal(1000)}, {"v": Decimal(1), "kv": Decimal(1000)},
                {"years": Decimal(12), "months": Decimal(1)}, {"weeks": Decimal(7), "days": Decimal(1)}]
    for family in families:
        if a in family and b in family:
            return value * family[a] / family[b]
    return None
