"""Recognise and normalise typed values (phones, emails, dates, addresses)."""

from __future__ import annotations

import re
from datetime import date, datetime

from dateutil import parser as dateparser

PHONE_NA = re.compile(r"(?<!\d)(?:\+?1[\s.\-]?)?\(?(\d{3})\)?[\s.\-]*(\d{3})[\s.\-]*(\d{4})(?!\d)")
PHONE_INTL = re.compile(r"\+\d{1,3}[\s.\-]?(?:\(?\d+\)?[\s.\-]?){2,5}\d")
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+\s?@\s?[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
DATE_PATTERNS = [
    re.compile(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b"),
    re.compile(r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b"),
    re.compile(rf"\b{MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{2,4}}\b", re.I),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTHS},?\s+\d{{2,4}}\b", re.I),
    re.compile(rf"\b{MONTHS}\s+\d{{4}}\b", re.I),
]

STREET_TYPES = (
    r"st|street|ave|avenue|rd|road|dr|drive|blvd|boulevard|way|cres|crescent|pl|place|ct|court|"
    r"lane|ln|hwy|highway|terr|terrace|close|gate|pkwy|parkway|sq|square|mews|trail|row|"
    r"walk|grove|circle|cir|loop|bay|green|hill"
)
ADDRESS = re.compile(
    rf"\b(?:(?:unit|suite|apt|#)\s*\w+[\s,\-]+)?\d{{1,6}}[A-Za-z]?(?:[\s\-]+\d{{1,6}})?\s+"
    rf"(?:[NSEW]\.?\s+)?[A-Za-z0-9'.\-]+(?:\s+[A-Za-z0-9'.\-]+){{0,4}}?\s+(?:{STREET_TYPES})\b\.?"
    rf"(?:\s+(?:N|S|E|W|NE|NW|SE|SW)\b)?",
    re.I,
)

SEPARATORS = " :#-–—.=|_\t"


def clean_text(value: str, limit: int = 300) -> str:
    value = re.sub(r"\s+", " ", value).strip().strip(SEPARATORS).strip()
    return value[:limit]


def undouble(text: str) -> str:
    """One copy of a value OCR read twice from side-by-side columns.

    "Invoice to" and "Ship to" boxes usually hold the same customer, so one
    line reads "Dana Whitlock Dana Whitlock" or "4410 Birch Rd 4410 Birch Rd".
    """
    words = text.split()
    n = len(words)
    for half in range(n // 2, 0, -1):
        first, rest = words[:half], words[half:]
        if half >= 2 and [w.lower() for w in rest[:half]] == [w.lower() for w in first] and len(rest) - half <= 1:
            return " ".join(first)
    return text


NAME_NOTE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")


def clean_name(value: str) -> str:
    """A person's or company's name without a note after it: "Priya Sandhu (wife)" -> "Priya Sandhu"."""
    value = clean_text(value)
    words = value.split()
    if len(words) == 2 and words[0].lower() == words[1].lower() and len(words[0]) >= 3:
        value = words[0]  # one name read twice from "Invoice to" and "Ship to" columns: "Tobias Tobias"
    stripped = NAME_NOTE.sub("", value).strip(" ,-")
    return stripped if len(stripped) >= 2 else value


def valid_na_phone(area: str, exchange: str) -> bool:
    """North American numbering rules: area code and exchange start 2-9, area codes have no 9 in
    the middle (reserved) and neither is an N11 service code. "(030) 123-4567" or a permit number
    such as "391456-2019" read as "(391) 456-2019" fail."""
    return (area[0] in "23456789" and area[1] != "9" and area[1:] != "11"
            and exchange[0] in "23456789" and exchange[1:] != "11")


# "GA-391456-2019", "Permit 391456 2019": a number after a code prefix is not a phone.
NOT_PHONE_BEFORE = re.compile(r"(?:\b(?!ph|tel|cell|fax|mob)[A-Za-z]{1,3}[-#]\s?|permit\s*(?:no\.?|number|#)?:?\s*|#\s?)$", re.I)


def find_phone(text: str) -> str | None:
    for m in PHONE_NA.finditer(text):
        if not valid_na_phone(m.group(1), m.group(2)):
            continue
        if NOT_PHONE_BEFORE.search(text[: m.start()]):
            continue
        return f"({m.group(1)}) {m.group(2)}-{m.group(3)}"
    m = PHONE_INTL.search(text)
    if m:
        return re.sub(r"\s+", " ", m.group(0)).strip()
    return None


def find_email(text: str) -> str | None:
    m = EMAIL.search(text)
    if not m:
        return None
    return m.group(0).replace(" ", "").lower()


def parse_date(text: str) -> tuple[str | None, bool]:
    """Return (ISO date, ambiguous) for the first date in ``text``.

    ``ambiguous`` is True for forms like 03/04/2021 where day and month could
    be swapped; the review screen flags those.
    """
    for pattern in DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        raw = m.group(0)
        try:
            parsed = dateparser.parse(raw, fuzzy=True, default=datetime(2000, 1, 1))
        except (ValueError, OverflowError, TypeError):
            continue
        if isinstance(parsed, datetime):
            parsed = parsed.date()
        if parsed.year < 1950 or parsed.year > date.today().year + 5:
            continue
        ambiguous = False
        nums = re.findall(r"\d+", raw)
        if len(nums) == 3 and len(nums[0]) <= 2 and len(nums[1]) <= 2:
            a, b = int(nums[0]), int(nums[1])
            ambiguous = a <= 12 and b <= 12 and a != b
        return parsed.isoformat(), ambiguous
    return None, False


def find_address(text: str) -> str | None:
    m = ADDRESS.search(text)
    if m:
        return clean_text(m.group(0), 200)
    return None


def find_number(text: str) -> str | None:
    m = re.search(r"\d+(?:[.,]\d+)?", text)
    return m.group(0) if m else None


def match_choice(text: str, choices: list[str]) -> str | None:
    lower = text.lower()
    for choice in choices:
        if re.search(rf"\b{re.escape(choice.lower())}", lower):
            return choice
    return None


def to_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        iso, _ = parse_date(value)
        return date.fromisoformat(iso) if iso else None


_ABBREV = [
    (r"\bstreet\b", "st"), (r"\bavenue\b", "ave"), (r"\broad\b", "rd"), (r"\bdrive\b", "dr"),
    (r"\bboulevard\b", "blvd"), (r"\bplace\b", "pl"), (r"\bcrescent\b", "cres"),
]


def _compact(text: str) -> str:
    t = text.lower()
    for pat, rep in _ABBREV:
        t = re.sub(pat, rep, t)
    t = re.sub(r"\b(and|ltd|limited|inc|the|co|corp|llc)\b|&", " ", t)
    return re.sub(r"[^a-z0-9]", "", t)


class OwnDetails:
    """The business's own details, which must never become a customer's.

    Phone numbers match on their digits; other entries match when the value
    contains the entry (or the reverse, for entries of 6+ characters), ignoring
    case, spacing, punctuation and common street-type abbreviations.
    """

    def __init__(self, entries: list[str] | str | None = None):
        if isinstance(entries, str):
            entries = entries.splitlines()
        self.phones: set[str] = set()
        self.texts: list[str] = []
        for raw in entries or []:
            raw = raw.strip()
            if not raw:
                continue
            digits = re.sub(r"\D", "", raw)
            if len(digits) >= 7 and len(digits) >= len(re.sub(r"[\s().+-]", "", raw)) - 1:
                self.phones.add(digits[-10:])
            else:
                c = _compact(raw)
                if len(c) >= 4:
                    self.texts.append(c)

    def __bool__(self) -> bool:
        return bool(self.phones or self.texts)

    def matches(self, value: str) -> bool:
        if not value:
            return False
        digits = re.sub(r"\D", "", value)
        if self.phones and len(digits) >= 7 and digits[-10:] in self.phones:
            return True
        c = _compact(value)
        if not c:
            return False
        if any(t in c or (len(c) >= 6 and c in t) for t in self.texts):
            return True
        return any(_fuzzy_contains(c, t) for t in self.texts if len(t) >= 8)


def _fuzzy_contains(text: str, entry: str, ratio: float = 0.84) -> bool:
    """True when ``text`` contains ``entry`` give or take an OCR slip or two
    (e.g. "phdpiumbing" for "phdplumbing")."""
    from difflib import SequenceMatcher

    n = len(entry)
    if len(text) < n - 2:
        return False
    for size in (n - 1, n, n + 1):
        for i in range(0, max(1, len(text) - size + 1)):
            if SequenceMatcher(None, text[i : i + size], entry).ratio() >= ratio:
                return True
    return False
