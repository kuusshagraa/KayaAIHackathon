import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from .schemas import Document, Source, EvidenceCheck, Fact

NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
                "thirty": 30, "sixty": 60}
SCALES = {"crore": Decimal("10000000"), "crores": Decimal("10000000"), "lakh": Decimal("100000"),
          "lakhs": Decimal("100000"), "lac": Decimal("100000"), "million": Decimal("1000000"),
          "thousand": Decimal("1000")}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def words(text: str) -> list[str]:
    """Token sequence that ignores punctuation/hyphenation: 'front-access' == 'front access'."""
    return re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", normalize(text).replace("%", " percent "))


def _contains_sequence(haystack: list[str], needle: list[str]) -> bool:
    return bool(needle) and any(haystack[i:i + len(needle)] == needle for i in range(len(haystack) - len(needle) + 1))


def parse_number(text: str) -> Decimal:
    raw = text.strip().casefold()
    if raw in NUMBER_WORDS:
        return Decimal(NUMBER_WORDS[raw])
    # A currency label is verified separately (unit check); strip it from the amount.
    raw = re.sub(r"^(?:inr|usd|eur|gbp|rs\.?|us\$|[₹$€£])\s*|\s*(?:inr|usd|eur|gbp)$", "", raw).strip()
    if EURO.fullmatch(raw):
        # European grouping: dots for thousands, comma for decimals (142.350,00).
        raw = raw.replace(".", "").replace(",", ".")
    raw = raw.replace(",", "").replace("−", "-")
    raw = re.sub(r"\s*(%|percent|per cent)$", "", raw)
    multiplier = Decimal(1)
    for suffix, factor in SCALES.items():
        if raw.endswith(" " + suffix) or raw.endswith(suffix) and re.search(r"\d" + suffix + "$", raw):
            raw = raw[:-len(suffix)].strip()
            multiplier = factor
            break
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", raw):
        raise ValueError(f"Ambiguous numeric text: {raw!r}")
    value = Decimal(raw) * multiplier
    if not value.is_finite():
        raise ValueError("Nonfinite numeric value.")
    return value


# Dots group thousands and a comma marks decimals, or two or more dot groups (1.234.567).
EURO = re.compile(r"-?\d{1,3}(?:\.\d{3})+,\d{1,2}|-?\d{1,3}(?:\.\d{3}){2,}")
_NUM = re.compile(r"(?<![\w.,])(-?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)(?![\w,]|\.\d)"
                  r"(?:\s*(crores?|lakhs?|lac|million|thousand)\b)?")


def numeric_values(text: str) -> list[Decimal]:
    """Every complete numeric token in text, normalised (Indian/western grouping, scale words).

    Tokens are whole: '50' is never read out of '150' or 'IP54' or 'R04'."""
    norm = normalize(text)
    values = []
    for m in _NUM.finditer(norm):
        token, scale = m.group(1), m.group(2)
        groups = token.lstrip("-").split(".")[0].split(",")
        # Accept Western (3-digit) or Indian (2-digit then final 3) grouping only.
        if len(groups) > 1 and (len(groups[-1]) != 3 or any(len(g) not in (2, 3) for g in groups[1:-1])):
            continue
        try:
            value = Decimal(token.replace(",", ""))
        except InvalidOperation:
            continue
        values.append(value * SCALES[scale] if scale else value)
    for m in re.finditer(r"(?<![\w.,])(" + EURO.pattern + r")(?![\w,]|\.\d)", norm):
        values.append(parse_number(m.group(1)))
    for w in re.findall(r"[a-z]+", norm):
        if w in NUMBER_WORDS:
            values.append(Decimal(NUMBER_WORDS[w]))
    return values


def token_in_quote(value: str, quote: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(normalize(value)) + r"(?!\w)", normalize(quote)))


def number_in_quote(value: str, quote: str) -> bool:
    """Exact token, or the same number written in an equivalent format in the quote."""
    if token_in_quote(value, quote):
        return True
    try:
        wanted = parse_number(value)
    except (ValueError, InvalidOperation):
        return False
    return any(v == wanted for v in numeric_values(quote))


def parse_date(text: str) -> date | None:
    t = normalize(text)
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\.?,?\s+(\d{4})\b", t)
        if m and m.group(2) in MONTHS:
            return date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
        m = re.search(r"\b([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", t)
        if m and m.group(1) in MONTHS:
            return date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    except ValueError:
        return None
    return None


def dates_in(text: str) -> list[date]:
    t = normalize(text)
    found = []
    for pattern in (r"\d{4}-\d{2}-\d{2}", r"\d{1,2}(?:st|nd|rd|th)?\s+[a-z]+\.?,?\s+\d{4}", r"[a-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"):
        for m in re.finditer(pattern, t):
            d = parse_date(m.group(0))
            if d:
                found.append(d)
    return found


UNIT_ALIASES = {
    "inr": ["inr", "₹", "rupees", "rupee", "rs"], "usd": ["usd", "us$", "us dollars"], "eur": ["eur", "€", "euro", "euros"],
    "gbp": ["gbp", "£"], "ka": ["ka"], "a": ["a", "amp", "amps", "amperes"], "v": ["v", "volt", "volts"],
    "kv": ["kv"], "hz": ["hz", "hertz"], "khz": ["khz"], "percent": ["percent", "%", "per cent", "pct"],
    "hours": ["hour", "hours", "hr", "hrs"], "minutes": ["minute", "minutes", "min", "mins"],
    "years": ["year", "years", "yr", "yrs"], "months": ["month", "months"], "weeks": ["week", "weeks", "wk", "wks"],
    "days": ["day", "days"], "sections": ["section", "sections"], "kits": ["kit", "kits"],
    "lineups": ["lineup", "lineups", "line-up", "line-ups"], "ways": ["way", "ways"], "units": ["unit", "units", "nos", "no"],
    "kva": ["kva"], "mva": ["mva"], "kw": ["kw", "kwe"], "mw": ["mw"], "seconds": ["second", "seconds", "sec", "secs", "s"],
    "db(a)": ["db(a)", "dba", "db"], "degc": ["°c", "deg c", "degc", "celsius"], "litres": ["litre", "litres", "liter", "liters", "l"],
    "sets": ["set", "sets"], "rpm": ["rpm"],
}
CANONICAL = {alias: unit for unit, aliases in UNIT_ALIASES.items() for alias in aliases
             if alias not in ("a", "ka", "kv", "rs", "no", "s", "l")}
CANONICAL.update({"a": "a", "ka": "ka", "kv": "kv", "%": "percent", "calendar days": "days", "working days": "days",
                  "business days": "days", "calendar weeks": "weeks", "year": "years", "day": "days",
                  "s": "seconds", "l": "litres"})


def canonical_unit(unit: str) -> str:
    u = normalize(unit)
    return CANONICAL.get(u, u)


def unit_in_quote(unit: str, quote: str) -> bool:
    u = canonical_unit(unit)
    text = normalize(quote)
    def pattern(alias: str) -> str:
        # Short symbols (A, V, kA, Hz) only count directly after a number, so the
        # article "a" is never read as amperes.
        if (len(alias) <= 2 and alias.isalpha()) or alias in ("sec", "kwe"):
            return r"\d\s*" + re.escape(alias) + r"(?!\w)"
        if not alias[0].isalnum():
            return re.escape(alias)
        return r"(?<![\w$])" + re.escape(alias) + r"(?!\w)"
    return bool(unit) and any(re.search(pattern(alias), text) for alias in UNIT_ALIASES.get(u, [u]))


def text_matches(expected: str, offered: str) -> bool:
    """Every word of the required phrase appears, in order, in the offered value."""
    return _contains_sequence(words(offered), words(expected))


NEGATION = r"(?:not|no|without|non|never|excluding|neither|nor)"
EXCLUSION_CUE = (r"\b(not included|exclud\w*|exclusion|by others|by (?:the )?(?:purchaser|buyer|owner|client|employer)|"
                 r"not provided|not supplied|not in (?:our |the )?scope|outside (?:our |the )?scope|not part of|"
                 r"end(?:s)? at|is not offered|are not offered|not covered)\b")
SILENCE_CUE = (r"\b(no\b.{0,80}\b(?:is |are )?(?:stated|quoted|priced|offered|specified)|not a commitment|no commitment|"
               r"does not (?:price|include|commit|state)|neither statement|nothing is (?:stated|offered))")


def silence_like(quote: str) -> bool:
    """Supplier says nothing is committed/stated, without exclusion wording."""
    q = normalize(quote)
    return bool(re.search(SILENCE_CUE, q)) and not re.search(EXCLUSION_CUE, q)


def negated_in_quote(value: str, quote: str) -> bool:
    v = r"\W+".join(re.escape(w) for w in words(value))
    return bool(v) and bool(re.search(r"\b" + NEGATION + r"\b\W+(?:[a-z0-9]+\W+){0,2}" + v, " ".join(words(quote))))


ANCHOR_CUES = {"purchase_order": [r"purchase order", r"\bpo\b", r"order acceptance", r"award"],
               "approved_drawings": [r"drawing.{0,30}approv", r"approv.{0,30}drawing"],
               "deposit": [r"deposit", r"advance payment"], "dispatch": [r"dispatch", r"shipment", r"ex works"],
               "delivery": [r"deliver"], "sat": [r"\bsat\b", r"site acceptance"],
               "fat": [r"\bfat\b", r"factory acceptance"], "commissioning": [r"commission"], "other": [r"."]}
TAXW = r"(?:tax(?:es)?|gst|vat|igst|cgst|sgst|duties|duty)"
TAX_CUES = {"excluding_tax": [r"exclud\w* (?:\w+ ){0,2}" + TAXW, r"\bex[- ]" + TAXW, r"excl\.? (?:\w+ ){0,2}" + TAXW,
                              r"before " + TAXW, TAXW + r" (?:are |is )?extra", r"plus (?:\w+ ){0,2}" + TAXW,
                              r"without " + TAXW, r"net of " + TAXW, TAXW + r" (?:are |is )?excluded"],
            "including_tax": [r"includ\w* (?:\w+ ){0,2}" + TAXW, r"incl\.? (?:\w+ ){0,2}" + TAXW,
                              r"inclusive of (?:\w+ ){0,2}" + TAXW, r"\bgross\b", r"with " + TAXW]}


def cue(patterns: list[str], text: str) -> bool:
    t = normalize(text)
    return any(re.search(p, t) for p in patterns)


def working_day_basis(text: str) -> bool:
    return bool(re.search(r"\b(working|business)\s+days?\b", normalize(text)))


def table_header(quote: str, page_text: str) -> str:
    """Header row of the extracted table that contains the cited row ('' if none).

    A table row such as 'Switchgear sections | 8 | 16,500 | 132,000' takes its currency
    and units from the column headers of the same table, not from anywhere on the page."""
    target = words(quote)
    if not target:
        return ""
    for block in page_text.split("[TABLE]")[1:]:
        rows = [r for r in block.strip().splitlines() if "|" in r]
        if len(rows) < 2:
            continue
        for row in rows[1:]:
            if words(row.replace("|", " ")) == target:
                return rows[0].replace("|", " ")
    return ""


def scaled_amount(value_text: str, quote: str) -> Decimal:
    """Parse an amount, applying a scale word that directly follows it in the cited quote.

    'INR 1.416 crore' copied as '1.416' is 14,160,000, not 1.416."""
    value = parse_number(value_text)
    if re.search(r"(crores?|lakhs?|lac|million|thousand)\s*$", value_text.strip().casefold()):
        return value
    scaled = set()
    for m in _NUM.finditer(normalize(quote)):
        token, scale = m.group(1), m.group(2)
        try:
            if scale and Decimal(token.replace(",", "")) == value:
                scaled.add(value * SCALES[scale])
        except InvalidOperation:
            continue
    return scaled.pop() if len(scaled) == 1 and not _plain_elsewhere(value, quote) else value


def _plain_elsewhere(value: Decimal, quote: str) -> bool:
    """The same number also appears without a scale word, so the bare reading is plausible."""
    for m in _NUM.finditer(normalize(quote)):
        token, scale = m.group(1), m.group(2)
        try:
            if not scale and Decimal(token.replace(",", "")) == value:
                return True
        except InvalidOperation:
            continue
    return False


def fact_key(f: Fact) -> tuple:
    """Identity of a cited statement: same page, quote, value and roles means the same fact."""
    return (f.kind, f.source.document_id, f.source.page_index, normalize(f.source.quote), normalize(f.value_text),
            canonical_unit(f.unit), f.scope_status, f.offer_basis, f.price_role, f.tax_basis, f.assertion,
            f.quantity, f.unit_price)


def verify_source(source: Source, docs: dict[str, Document], value: str | None = None, numeric: bool = False) -> EvidenceCheck:
    issues = []
    doc = docs.get(source.document_id)
    if doc is None or doc.sha256 != source.file_hash or source.page_index > len(doc.pages):
        return EvidenceCheck(location="not_found", value_valid=False, issues=["Document hash/page mismatch or source unavailable."])
    page = doc.pages[source.page_index - 1]
    if not page.readable:
        return EvidenceCheck(location="unreadable", value_valid=False, issues=["Source page is not readable."])
    found = normalize(source.quote) in normalize(page.text)
    if not found:
        issues.append("Exact normalized quote not found on its cited page.")
    # Whole tokens only: '50' never matches '150'. Numbers may be written in an
    # equivalent format (10400000.00 == 1,04,00,000.00) but must be in the quote.
    valid = value is None or (number_in_quote(value, source.quote) if numeric else token_in_quote(value, source.quote))
    if not valid:
        issues.append("Copied value is not present (as a complete token or equivalent number) in the quote.")
    return EvidenceCheck(location="exact_normalized" if found else "not_found", value_valid=valid, issues=issues)


def verify_fact(fact: Fact, docs: dict[str, Document]) -> EvidenceCheck:
    numeric = fact.kind in ("numeric", "price")
    value = fact.value_text if fact.kind in ("numeric", "price", "vendor") else None
    result = verify_source(fact.source, docs, value, numeric=numeric)
    quote = normalize(fact.source.quote)
    evidence = quote
    if fact.context is not None:
        if fact.context.document_id != fact.source.document_id:
            result.value_valid = False
            result.issues.append("Context quote cites a different document.")
        else:
            ctx = verify_source(fact.context, docs)
            if ctx.location != "exact_normalized":
                result.value_valid = False
                result.issues.append("Context (table header/heading) quote not found on its cited page.")
            evidence = quote + " " + normalize(fact.context.quote)
    doc = docs.get(fact.source.document_id)
    if doc is not None and fact.source.page_index <= len(doc.pages):
        header = table_header(fact.source.quote, doc.pages[fact.source.page_index - 1].text)
        if header:
            evidence += " " + normalize(header)
    if numeric:
        try:
            parse_number(fact.value_text)
        except (ValueError, InvalidOperation):
            result.value_valid = False
            result.issues.append("Numeric value cannot be normalized safely.")
        if not unit_in_quote(fact.unit, evidence):
            result.value_valid = False
            result.issues.append("Unit/currency is not explicit in the evidence.")
        for label, amount in (("quantity", fact.quantity), ("unit price", fact.unit_price)):
            if amount is not None and not any(v == amount for v in numeric_values(fact.source.quote)):
                # The verified amount stands; the extension is simply not used for arithmetic.
                result.extension_valid = False
                result.issues.append(f"Stated {label} is not in the quote; line arithmetic ignores it.")
    if fact.kind == "date":
        d = parse_date(fact.value_text)
        if d is None or d not in dates_in(fact.source.quote):
            result.value_valid = False
            result.issues.append("Date value cannot be parsed or is not present in the quote.")
    if fact.kind == "text" and not _contains_sequence(words(fact.source.quote), words(fact.value_text)):
        result.value_valid = False
        result.issues.append("Textual value is not present in the quote.")
    if fact.kind == "service" and fact.scope_status == "excluded" and not re.search(EXCLUSION_CUE, quote)             and not silence_like(fact.source.quote):
        result.value_valid = False
        result.issues.append("Exclusion wording is absent from the quote; missing scope is not an exclusion.")
    if fact.kind in ("text", "numeric"):
        # Assertion applies to stated properties; scope inclusion/exclusion is scope_status.
        negated = negated_in_quote(fact.value_text, fact.source.quote)
        if fact.assertion == "affirmed" and negated and fact.kind == "text":
            result.value_valid = False
            result.issues.append("The quote negates this value; an affirmed reading is unsupported.")
        if fact.assertion == "negated" and not re.search(r"\b" + NEGATION + r"\b", " ".join(words(fact.source.quote))):
            result.value_valid = False
            result.issues.append("A negated reading has no negation in the quote.")
    if fact.kind == "price":
        result.amount_valid = result.location == "exact_normalized" and result.value_valid
    if fact.schedule_anchor and not cue(ANCHOR_CUES[fact.schedule_anchor], evidence):
        result.value_valid = False
        result.issues.append("Schedule start event is not stated in the evidence.")
    if fact.kind == "price" and fact.price_role in ("package_total", "gross_total") and not re.search(TOTAL_CUE, evidence):
        result.value_valid = False
        result.issues.append(NOT_A_TOTAL)
    if fact.kind == "price" and fact.price_role in ("package_total", "gross_total", "") and fact.tax_basis != "unknown" and not cue(TAX_CUES[fact.tax_basis], evidence):
        result.value_valid = False
        result.issues.append("Tax basis (including/excluding tax) is not explicit in the evidence.")
    if fact.scope_status == "included" and re.search(r"\b(not included|excluded|by others|not provided|by purchaser)\b", quote) \
            and fact.offer_basis != "superseded" and fact.kind not in ("price",) and not partial_scope(fact.source.quote):
        result.value_valid = False
        result.issues.append("An inclusion conflicts with exclusion wording; review interpretation.")
    return result


TOTAL_CUE = (r"\b(?:(?:sub[- ]?)?totals?|lump[- ]?sum|grand|aggregate|package (?:price|value|amount)|contract (?:price|value|sum)|"
             r"(?:offer|bid|tender|quoted|quotation) (?:price|value|amount)|all[- ]inclusive|"
             r"price for the (?:complete|entire|whole))\b")
NOT_A_TOTAL = "The quote does not describe this amount as a total."
TIME_UNITS = {"days", "weeks", "months", "years", "hours", "minutes", "seconds"}


def stated_measure(text: str, unit: str) -> Decimal | None:
    """One measurement written in prose ('415 V, three-phase'), converted to `unit`.

    Only a number directly followed by a unit of the same family counts; time periods are
    excluded because their start event must be checked. Two different values give None."""
    target = canonical_unit(unit)
    if not target or target in TIME_UNITS or target in COUNT_UNITS:
        return None
    family = next((f for f in FAMILIES if target in f), {target: 1})
    found = set()
    norm = normalize(text)
    for u in family:
        for alias in UNIT_ALIASES.get(u, [u]):
            for m in re.finditer(r"(?<![\w.,])(\d[\d,]*(?:\.\d+)?)\s*" + re.escape(alias) + r"(?!\w)", norm):
                try:
                    value = convert_unit(parse_number(m.group(1)), u, target)
                except (ValueError, InvalidOperation):
                    continue
                if value is not None:
                    found.add(value.normalize())
    return found.pop() if len(found) == 1 else None


def partial_scope(quote: str) -> bool:
    """The quote includes something and also excludes something (e.g. freight included; insurance by purchaser)."""
    t = normalize(quote)
    return bool(re.search(r"(?<!not )\b(?:is|are)\s+included\b|(?<!not )\bincluded\b(?!\s+in\s+the\s+exclusions)", t)) \
        and bool(re.search(EXCLUSION_CUE, t))


DAYS_FROM = re.compile(r"\b(\d+|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) +
                       r")\s+(?:calendar\s+)?days?\s+from\b")


def validity_date(fact) -> date | None:
    """Validity end date. 'valid for 90 days from its date of 20 October 2026' ends 18 January 2027."""
    t = normalize(fact.source.quote)
    m = DAYS_FROM.search(t)
    if m:
        start = dates_in(t[m.end():])
        if len(start) == 1:
            return start[0] + timedelta(days=int(parse_number(m.group(1))))
        return None  # A period with no single stated start date cannot be dated.
    return parse_date(fact.value_text)


def usable(check: EvidenceCheck) -> bool:
    return check.location == "exact_normalized" and check.value_valid


TIME_FAMILIES = [{"years": Decimal(12), "months": Decimal(1)}, {"weeks": Decimal(7), "days": Decimal(1)},
                 {"hours": Decimal(3600), "minutes": Decimal(60), "seconds": Decimal(1)}]
FAMILIES = [{"a": Decimal(1), "ka": Decimal(1000)}, {"v": Decimal(1), "kv": Decimal(1000)},
            {"hz": Decimal(1), "khz": Decimal(1000)}, {"percent": Decimal(1)}, {"sections": Decimal(1)},
            {"kits": Decimal(1)}, {"lineups": Decimal(1)}, {"ways": Decimal(1)}, {"units": Decimal(1)},
            # Apparent (kVA) and real (kW) power never convert into each other without a power factor.
            {"kva": Decimal(1), "mva": Decimal(1000)}, {"kw": Decimal(1), "mw": Decimal(1000)},
            {"db(a)": Decimal(1)}, {"degc": Decimal(1)}, {"litres": Decimal(1)}, {"sets": Decimal(1)}, *TIME_FAMILIES]


COUNT_UNITS = ("sections", "kits", "lineups", "ways", "units", "sets")


def counted_quantity(quote: str, unit: str) -> Decimal | None:
    """Count stated directly before a count unit ('Two operational spare-parts kits' -> 2).

    Only for count units, only within three words, and only when the quote states one
    distinct count; anything else stays unresolved."""
    target = canonical_unit(unit)
    if target not in COUNT_UNITS:
        return None
    aliases = "|".join(re.escape(a) for a in sorted(UNIT_ALIASES[target], key=len, reverse=True))
    number = r"\d+|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True))
    found = set()
    for m in re.finditer(rf"\b({number})\s+(?:[a-z][\w-]*\s+){{0,3}}?(?:{aliases})\b", normalize(quote)):
        try:
            found.add(parse_number(m.group(1)))
        except (ValueError, InvalidOperation):
            continue
    return found.pop() if len(found) == 1 else None


def convert_unit(value: Decimal, unit: str, target: str) -> Decimal | None:
    a, b = canonical_unit(unit), canonical_unit(target)
    if a == b and a:
        return value
    for family in FAMILIES:
        if a in family and b in family:
            return value * family[a] / family[b]
    return None


def anchor_from_text(text: str) -> str:
    """Start event named after 'from/after/following' in text; '' if absent or ambiguous."""
    t = normalize(text)
    found = set()
    for anchor, patterns in ANCHOR_CUES.items():
        if anchor == "other":
            continue
        for p in patterns:
            if re.search(r"\b(?:from|after|following|upon|of)\s+(?:the\s+)?(?:successful\s+|receipt\s+of\s+(?:the\s+)?)?" + p, t):
                found.add(anchor)
    return found.pop() if len(found) == 1 else ""


def requirement_day_basis(text: str) -> str:
    t = normalize(text)
    if working_day_basis(t):
        return "working"
    return "calendar" if re.search(r"\bcalendar\s+days?\b|\bweeks?\b|\bmonths?\b|\byears?\b", t) else ""
