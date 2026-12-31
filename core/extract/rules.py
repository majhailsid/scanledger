"""Rules extractor: free, local, explainable.

For each field the template lists label words ("Phone", "Serial no", ...).
The extractor finds those labels in the OCR lines and reads the value written
after the label (or on the next line), then checks the value has the right
shape (a phone number, a date...). Typed fields with no label found fall back
to a pattern search with lower confidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..template_schema import FieldSpec, RecordTypeSpec, TemplateSpec
from . import normalize as nz
from .base import FieldDraft, PageInput, RecordDraft

FALLBACK_FACTOR = 0.6
WEAK_LABEL_FACTOR = 0.7
FILENAME_CONFIDENCE = 0.95  # file and folder names are typed by people

# Column headings found on most business forms. A "value" that is only one of
# these (or one of the template's own labels) is a heading, not a value.
COMMON_HEADINGS = [
    "ship to", "bill to", "sold to", "address", "street number", "street name", "customer name",
    "billing address", "billing address if different", "service address", "description", "qty",
    "quantity", "rate", "amount", "total", "subtotal", "price", "unit price", "date", "phone",
    "email", "name", "city", "postal code", "province", "item", "activity", "notes", "signature",
]  # label inside a sentence/heading, no ":" after it
AMBIGUOUS_DATE_FACTOR = 0.7


@dataclass
class Candidate:
    value: str
    confidence: float
    page_index: int
    box: list[int]
    evidence: str
    labelled: bool
    order: int  # reading order on the page
    strong: bool = False  # label starts the line and is followed by ':' etc. or stands alone


def _label_regex(label: str) -> re.Pattern:
    words = [re.escape(w) for w in label.lower().split()]
    body = r"[\s.]*".join(words)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])\s*[:#.\-=]*\s*", re.I)


_LABEL_CACHE: dict[str, re.Pattern] = {}


def label_regex(label: str) -> re.Pattern:
    if label not in _LABEL_CACHE:
        _LABEL_CACHE[label] = _label_regex(label)
    return _LABEL_CACHE[label]


# A line with a tax registration or web address is the sender's letterhead or footer, labelled or not.
SENDER_LINE = re.compile(r"\b(?:gst|hst|pst)\b|\breg(?:istration)?\.?\s*(?:no|#)|www\.", re.I)
def footer_phones(texts) -> set[str]:
    """Digits of phone numbers printed on a supplier's footer ("Ph: (604)555-0142 GST/HST: R1234...")
    anywhere in a file. Such a number appears in many client files and is never the customer's."""
    found = set()
    for text in texts:
        if SENDER_LINE.search(text):
            found.update("".join(m.groups()) for m in nz.PHONE_NA.finditer(text))
    return found


def drop_footer_phones(template: TemplateSpec, drafts, footer: set[str]) -> None:
    for d in drafts:
        rt = template.record_types.get(d.record_type)
        if rt is None:
            continue
        for key in [k for k, fd in d.fields.items() if rt.fields.get(k) and rt.fields[k].type == "phone"]:
            if re.sub(r"\D", "", d.fields[key].value)[-10:] in footer:
                del d.fields[key]


LETTERHEAD = re.compile(r"www\.|\.(?:com|ca|net)\b|\bfax\b|\b(?:gst|hst|pst)\b|\breg(?:istration)?\.?\s*(?:no|#)", re.I)


def typed_value(spec: FieldSpec, text: str) -> tuple[str | None, float]:
    """Pull a value of the field's type out of ``text``. Returns (value, factor)."""
    text = nz.undouble(text)
    if spec.pattern:
        m = re.search(spec.pattern, text)
        if not m:
            return None, 0
        return nz.clean_text(m.group(1) if m.groups() else m.group(0)), 1.0
    t = spec.type
    if t == "phone":
        return nz.find_phone(text), 1.0
    if t == "email":
        return nz.find_email(text), 1.0
    if t == "date":
        iso, ambiguous = nz.parse_date(text)
        return iso, (AMBIGUOUS_DATE_FACTOR if ambiguous else 1.0)
    if t == "number":
        return nz.find_number(text), 1.0
    if t == "choice":
        return nz.match_choice(text, spec.choices), 1.0
    if t == "address":
        found = nz.find_address(text)
        if found:
            return found, 1.0
        cleaned = nz.clean_text(text, 200)
        if looks_like_address(cleaned):
            return cleaned, 0.8
        return None, 0
    cleaned = nz.clean_name(text) if t == "name" else nz.clean_text(text)
    if t == "name" and not looks_like_name(cleaned):
        return None, 0
    # Text after a label must look like content, not another label.
    if len(cleaned) < 2 or cleaned.endswith(":"):
        return None, 0
    return cleaned, 0.9


# Words printed on forms that are never part of a customer's name.
NOT_NAME_WORDS = {
    "copy", "original", "duplicate", "customer", "client", "name", "address", "phone", "email", "e-mail",
    "tenant", "owner", "date", "signature", "page", "invoice", "estimate", "proposal", "total", "hone",
    "billing", "different", "contact", "city", "postal", "code", "number", "authorized", "print",
    # Form headings and payment boxes: "ESTIMATE SHEET / PURCHASE ORDER", "CASH CHEQUE BILLED".
    "sheet", "purchase", "order", "quote", "quotation", "receipt", "statement", "slip", "report", "form",
    "cash", "cheque", "check", "billed", "paid", "visa", "debit", "gst", "hst", "pst", "tax", "subtotal",
    "balance", "due", "amount", "qty", "description", "ord'd", "ordered", "shipped", "backordered",
}

# Materials from an invoice's item lines: "SCHEDULE 40 BLACK IRON PIPES".
PRODUCT_WORDS = {"pipe", "pipes", "fitting", "fittings", "valve", "valves", "pvc", "elbow", "elbows",
                 "coupling", "couplings", "flange", "gasket", "nipple", "tee", "baseboard", "radiator", "furnace"}


SENTENCE_WORDS = {"for", "the", "of", "to", "if", "or", "in", "on", "at", "is", "be", "by", "as", "with", "from", "this", "that", "will",
                  "between", "given", "please", "we", "you", "your", "our", "are", "was", "have", "has"}


def looks_like_name(value: str) -> bool:
    """A person's or company's name: mostly letters, a real word, no form words or stray symbols.

    Rejects OCR noise ("A 0 E. $< 1 (D E779"), stamps ("Copy") and headings
    ("AND ADDRESS", "QO Tenant") that sit where a name should be.
    """
    words = re.findall(r"[A-Za-z][A-Za-z'.&-]*", value)
    if not words or not any(len(w) >= 3 for w in words):
        return False
    letters = sum(ch.isalpha() for ch in value)
    if letters < 0.75 * len(re.sub(r"\s", "", value)):
        return False
    if re.search(r"[$<>|\[\]{}=_~*;:#]", value) or not value[:1].isalnum():
        return False
    if re.search(r"www\.|@|\.(?:com|ca|net|org)\b", value, re.I):
        return False  # a website or email, usually a supplier's
    if any(not (ch.isalnum() or ch.isspace() or ch in ".,'&/()-") for ch in value):
        return False  # OCR noise such as "%", "\\", "°" or "§"
    if re.search(r"\b\d{2,}\b", value) or re.search(r"\b(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z\d]+\b", value):
        return False  # a number inside a name ("40 BLACK IRON") or letters and digits mixed ("2d")
    lengths = [len(w.strip(".'-&")) for w in words]
    if max(lengths) < 4 and (len(words) == 1 or sum(lengths) / len(lengths) < 2.5):
        return False  # fragments: "SUR", "OT MO RRO" (a real "Lee Ng" still passes)
    if len(words) > 6 or words[-1].lower() in SENTENCE_WORDS:
        return False  # a sentence or a cut-off phrase, not a name
    low = {w.lower().strip(".'-") for w in words}
    if low & PRODUCT_WORDS:
        return False
    if max(sum(w.lower() == x.lower() for w in words) for x in words) >= 3:
        return False  # a row of checkbox options: "O Baseboard O Baseboard O Baseboard"
    if len([w for w in words if w.lower() in SENTENCE_WORDS]) * 2 >= len(words) and len(words) >= 3:
        return False  # a phrase from a sentence: "FOR THE VARIES OF"
    # Mostly form words with at most one other word: "On ADDRESS TBILLING ADDRESS IF DIFFERENT".
    return not (low & NOT_NAME_WORDS and len(low - NOT_NAME_WORDS - SENTENCE_WORDS - {"and"}) <= 1)


ADDRESS_HEADING_WORDS = {"address", "phone", "customer", "name", "cust", "email", "date", "invoice", "estimate"}


def looks_like_address(value: str) -> bool:
    """A street address: starts with a unit or street number, then a street word.

    Rejects headings and OCR noise read beside an address label
    ("2 HOME PHONE; ADDRESS: ¥", "; 2060 - BREuts@ee DR- EEn~").
    """
    if len(value) < 5 or not re.match(r"(?:#|unit\b|suite\b|apt\b)?\s*\d", value, re.I):
        return False  # "IF DIFFERENT", "HOME PHONE"
    if not re.search(r"[A-Za-z]{2,}", value):
        return False
    if any(not (ch.isalnum() or ch.isspace() or ch in ".,'#/:()-") for ch in value):
        return False
    words = {w.lower() for w in re.findall(r"[A-Za-z]+", value)}
    return not words & ADDRESS_HEADING_WORDS


def _line_conf(line: dict) -> float:
    return max(0.0, min(1.0, float(line.get("conf", 0)) / 100.0))


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def heading_set(template: TemplateSpec) -> frozenset[str]:
    words = set(COMMON_HEADINGS)
    for rt in template.record_types.values():
        for f in rt.fields.values():
            words.update(f.labels)
            words.add(f.label)
    return frozenset(c for c in (_compact(w) for w in words) if len(c) >= 3)


def looks_like_heading(value: str, headings: frozenset[str]) -> bool:
    """True for values such as "Ship To", "ADDRESS" or "BILLING ADDRESS IF DIFFERENT"."""
    words = value.split()
    if not words or len(words) > 6:
        return False
    c = _compact(value)
    if c in headings:
        return True
    # A heading followed by a little noise, e.g. "CUSTOMER NAME: , Fa".
    first = _compact(" ".join(words[:3]))
    return any(first.startswith(h) and len(h) >= 6 for h in headings) and len(c) <= len(first) + 4


def _value_line(lines: list[dict], li: int) -> dict | None:
    """Where a lone label's value is: the nearest line to its right on the same row
    (two-column forms such as permits), else the next line."""
    x, y, w, h = lines[li]["box"]
    beside = []
    for other in lines:
        ox, oy, ow, oh = other["box"]
        overlap = min(y + h, oy + oh) - max(y, oy)
        if other is not lines[li] and ox >= x + w - 2 and overlap >= 0.5 * min(h, oh):
            beside.append(other)
    if beside:
        return min(beside, key=lambda other: other["box"][0])
    return lines[li + 1] if li + 1 < len(lines) else None


def find_candidates(
    spec: FieldSpec,
    page: PageInput,
    own: nz.OwnDetails | None = None,
    headings: frozenset[str] = frozenset(),
) -> list[Candidate]:
    """Labelled candidates first, in reading order; then unlabelled fallbacks."""
    labelled: list[Candidate] = []
    used_lines: set[int] = set()
    labels = sorted(spec.labels, key=len, reverse=True)
    for li, line in enumerate(page.lines):
        text = line["text"]
        if spec.type in ("phone", "email", "address") and SENDER_LINE.search(text):
            continue  # "Ph: (604)555-0142 GST/HST: R1234..." is a supplier's footer
        for label in labels:
            m = label_regex(label).search(text)
            if not m:
                continue
            after = text[m.end():]
            at_start = not text[: m.start()].strip()
            separated = any(ch in m.group(0) for ch in ":#-=")
            if not separated and spec.type in ("text", "name") and after.strip()[:1].islower():
                break  # a sentence, not a label: "Customer paid by cheque no. 165"
            value, factor = typed_value(spec, after) if after.strip() else (None, 0)
            if value and headings and spec.type in ("text", "name", "address") and looks_like_heading(value, headings):
                value = None  # "INVOICE TO SHIP TO": the next column's label, the value is below
            source = line
            strong = at_start and separated
            nxt = _value_line(page.lines, li) if value is None else None
            if nxt is not None:
                value, factor = typed_value(spec, nxt["text"])
                source = nxt
                strong = at_start and not after.strip()  # label alone, value beside or below
            if value and not strong and spec.type in ("text", "name", "number", "choice"):
                # e.g. a heading "CLIENT FOLDER" matching the label "client"
                factor *= WEAK_LABEL_FACTOR
            if value:
                labelled.append(
                    Candidate(
                        value=value,
                        confidence=_line_conf(source) * factor,
                        page_index=page.index,
                        box=list(source["box"]),
                        evidence=source["text"][:300],
                        labelled=True,
                        order=li,
                        strong=strong,
                    )
                )
                used_lines.add(li)
            break  # longest matching label wins for this line

    fallbacks: list[Candidate] = []
    if spec.type in ("phone", "email", "date", "address") and not spec.pattern:
        for li, line in enumerate(page.lines):
            if li in used_lines:
                continue
            if spec.type == "phone" and LETTERHEAD.search(line["text"]):
                continue  # "www.exampleroofing.com / 604-555-0100 / fax ..." is the sender's, not the customer's
            value, factor = typed_value(spec, line["text"])
            if spec.type == "address" and factor < 1.0:
                continue  # free text is only an address when labelled
            if value:
                fallbacks.append(
                    Candidate(
                        value=value,
                        confidence=_line_conf(line) * factor * FALLBACK_FACTOR,
                        page_index=page.index,
                        box=list(line["box"]),
                        evidence=line["text"][:300],
                        labelled=False,
                        order=li,
                    )
                )
    found = labelled + fallbacks
    if own:
        found = [c for c in found if not own.matches(c.value)]
    if headings and spec.type in ("text", "name", "address"):
        found = [c for c in found if not looks_like_heading(c.value, headings)]
    return found


def _draft(c: Candidate) -> FieldDraft:
    return FieldDraft(
        value=c.value,
        confidence=round(c.confidence, 3),
        page_index=c.page_index,
        box=c.box,
        evidence=c.evidence,
    )


SKIPPED = "skipped"


# A label that starts a line and says who a bill is for: "Bill to:", "SHIP TO", "C/O ...".
ADDRESSEE = re.compile(
    r"^\W{0,3}(?:bill(?:ed)?\s*to|sold\s*to|ship\s*to|invoice\s*to|customer(?:\s*name)?\s*:|c\s*/\s*o|attn|attention)(?![a-z])",
    re.I,
)


def skip_reason(template: TemplateSpec, text: str, own: nz.OwnDetails | None = None) -> str:
    """Why a page is left out; "" if it is kept.

    Pages with one of the template's skip words (e.g. a supplier's packing
    slip) are left out, and so are bills addressed to the business itself
    ("Ship to: <your business>"): those are a supplier's paperwork, and their
    phone numbers and addresses are the supplier's, not a customer's.
    """
    low = text.lower()
    word = next((w for w in template.skip_pages if label_regex(w).search(low)), "")
    if word:
        return f'Mentions "{word}"'
    if own:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for i, line in enumerate(lines):
            m = ADDRESSEE.search(line)
            if not m:
                continue
            after = line[m.end():].strip(" :#-")
            # The name on the same line, or on the line right below a lone label.
            nearby = [after] if after and not ADDRESSEE.search(after) else lines[i + 1 : i + 2]
            if any(own.matches(part) for part in nearby if len(part) >= 4):
                return "Addressed to your own business (a supplier's paperwork)"
    return ""


def detect_page_types(template: TemplateSpec, page: PageInput) -> list[str]:
    text = page.text.lower()
    found = []
    for key, rt in template.record_types.items():
        if rt.scope != "page" or rt.mode != "fields":
            continue
        if any(label_regex(word).search(text) for word in rt.detect):
            found.append(key)
    return found


def _norm_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def extract_file_record(
    rt: RecordTypeSpec,
    pages: list[PageInput],
    own: nz.OwnDetails | None = None,
    headings: frozenset[str] = frozenset(),
) -> RecordDraft | None:
    """One record per file (e.g. the customer), searched across all pages.

    Earlier pages (the folder cover) are preferred: a labelled value on the
    cover beats a labelled value deeper in the file.
    """
    record = RecordDraft(record_type=rt.key, page_index=0)
    for fkey, spec in rt.fields.items():
        cands: list[Candidate] = []
        for page in pages:
            cands.extend(find_candidates(spec, page, own, headings))
        if not cands:
            continue

        def rank(c: Candidate) -> tuple:
            return (not c.labelled, not c.strong, c.page_index > 0, -c.confidence, c.page_index, c.order)

        cands.sort(key=rank)
        record.fields[fkey] = _draft(cands[0])
        if spec.multiple:
            seen = {_norm_key(cands[0].value)}
            extras = []
            for c in cands[1:]:
                k = _norm_key(c.value)
                looks_right = spec.type != "address" or nz.find_address(c.value) is not None
                if c.labelled and looks_right and k not in seen and len(extras) < 4:
                    seen.add(k)
                    extras.append(_draft(c))
            if extras:
                record.extra[fkey] = extras
    if record.page_index is not None and record.fields:
        first = min(f.page_index for f in record.fields.values() if f.page_index is not None)
        record.page_index = first
    return record if record.fields else None


UNKNOWN_PAGE_CONF = 90.0  # a page of no known type read below this is worth a cloud look
TABLE_MIN_COLUMNS = 2  # a header row must name at least this many of the record's fields


def _header_columns(rt: RecordTypeSpec, words: list[list]) -> list[tuple[str | None, int]] | None:
    """Columns [(field key or None, left x)] if ``words`` is a table header row for ``rt``."""
    compact = [_compact(w[0]) for w in words]
    columns: list[tuple[str | None, int]] = []
    named: set[str] = set()
    j = 0
    while j < len(words):
        hit = None
        for fkey, spec in rt.fields.items():
            for label in sorted(spec.labels + [spec.label], key=lambda lb: -len(lb.split())):
                parts = [_compact(p) for p in label.split() if _compact(p)]
                if parts and compact[j : j + len(parts)] == parts and fkey not in named:
                    hit = (fkey, len(parts))
                    break
            if hit:
                break
        if hit:
            columns.append((hit[0], words[j][1]))
            named.add(hit[0])
            j += hit[1]
        else:
            columns.append((None, words[j][1]))  # a column this template does not read, e.g. "Type"
            j += 1
    if len(named) < TABLE_MIN_COLUMNS or (rt.anchor and rt.anchor not in named):
        return None
    return columns


def extract_table_records(
    rt: RecordTypeSpec, page: PageInput, own: nz.OwnDetails | None = None
) -> list[RecordDraft]:
    """Records from a table: a header row naming the fields, one record per row below it.

    Each word is put in the column whose heading starts nearest to its left.
    Reading stops at the first gap much taller than a row.
    """
    for li, line in enumerate(page.lines):
        words = line.get("words")
        if not words or len(words) < TABLE_MIN_COLUMNS:
            continue
        columns = _header_columns(rt, words)
        if not columns:
            continue
        row_h = max(8, line["box"][3])
        left = min(x for _, x in columns) - row_h
        # Words below the header, grouped into rows by their vertical centre.
        rows: list[list[tuple[list, dict]]] = []
        last_y = line["box"][1] + line["box"][3]
        for other in page.lines[li + 1 :]:
            ow = [w for w in (other.get("words") or []) if w[1] + w[3] > left and _compact(w[0])]
            if not ow:
                continue
            centre = other["box"][1] + other["box"][3] / 2
            if centre - last_y > 3.5 * row_h:
                break
            if rows and abs(centre - rows[-1][0][1]["_c"]) < 0.6 * row_h:
                rows[-1].extend((w, other) for w in ow)
            else:
                other = dict(other, _c=centre)
                rows.append([(w, other) for w in ow])
            last_y = other["box"][1] + other["box"][3]
        records = []
        for row in rows:
            cells: dict[str, list[str]] = {}
            confs: dict[str, float] = {}
            boxes: dict[str, list[int]] = {}
            for w, src in row:
                col = max((c for c in columns if c[1] <= w[1] + row_h), key=lambda c: c[1], default=None)
                if col is None or col[0] is None:
                    continue
                cells.setdefault(col[0], []).append(w[0])
                confs[col[0]] = _line_conf(src)
                x, y, ww, hh = w[1:5]
                b = boxes.get(col[0])
                boxes[col[0]] = [x, y, ww, hh] if b is None else [
                    min(b[0], x), min(b[1], y), max(b[0] + b[2], x + ww) - min(b[0], x), max(b[1] + b[3], y + hh) - min(b[1], y)]
            rec = RecordDraft(record_type=rt.key, page_index=page.index)
            for fkey, parts in cells.items():
                text = " ".join(parts)
                value, factor = typed_value(rt.fields[fkey], text)
                if value and not (own and own.matches(value)):
                    rec.fields[fkey] = FieldDraft(
                        value=value, confidence=round(confs[fkey] * factor, 3), page_index=page.index,
                        box=boxes[fkey], evidence=f"Table row: {' '.join(w[0] for w, _ in row)}"[:300],
                    )
            if rt.anchor and rt.anchor not in rec.fields:
                if records:
                    break  # the table ended
                continue
            if len(rec.fields) >= 1:
                records.append(rec)
        if records:
            return records
    return []


def extract_page_records(
    rt: RecordTypeSpec,
    page: PageInput,
    own: nz.OwnDetails | None = None,
    headings: frozenset[str] = frozenset(),
) -> list[RecordDraft]:
    per_field = {fkey: find_candidates(spec, page, own, headings) for fkey, spec in rt.fields.items()}
    labelled = {}
    for k, v in per_field.items():
        lab = [c for c in v if c.labelled]
        strong = [c for c in lab if c.strong]
        labelled[k] = strong or lab  # ignore headings/sentences when real "Label:" lines exist
    table = extract_table_records(rt, page, own)
    if table:
        # Values written once above the table (e.g. one test date) belong to every row.
        for rec in table:
            for fkey, lab in labelled.items():
                if fkey not in rec.fields and len(lab) == 1:
                    rec.fields[fkey] = _draft(lab[0])
        return table
    count = 1
    if rt.anchor:
        count = max(1, len(labelled.get(rt.anchor, [])))
    records = []
    for i in range(count):
        rec = RecordDraft(record_type=rt.key, page_index=page.index)
        for fkey, cands in per_field.items():
            lab = labelled[fkey]
            if len(lab) > i:
                rec.fields[fkey] = _draft(lab[i])
            elif len(lab) == 1:
                rec.fields[fkey] = _draft(lab[0])  # shared value, e.g. one test date
            elif i == 0 and cands and rt.fields[fkey].required:
                # Unlabelled guess (e.g. the first date on the page) only for
                # required fields; optional ones stay empty rather than wrong.
                rec.fields[fkey] = _draft(cands[0])
        if rec.fields:
            records.append(rec)
    return records


SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n")


def extract_sentences(rt: RecordTypeSpec, page: PageInput) -> list[RecordDraft]:
    """Each sentence containing a keyword becomes a record, quoted word for word."""
    records = []
    seen: set[str] = set()
    text_key = next(iter(rt.fields), "text")
    patterns = [label_regex(k) for k in rt.keywords]
    for line in page.lines:
        for sentence in SENTENCE_SPLIT.split(line["text"]):
            sentence = sentence.strip()
            if len(sentence) < 8 or not any(p.search(sentence) for p in patterns):
                continue
            key = _norm_key(sentence)
            if key in seen:
                continue
            seen.add(key)
            records.append(
                RecordDraft(
                    record_type=rt.key,
                    page_index=page.index,
                    fields={
                        text_key: FieldDraft(
                            value=sentence[:500],
                            confidence=round(_line_conf(line), 3),
                            page_index=page.index,
                            box=list(line["box"]),
                            evidence=line["text"][:300],
                        )
                    },
                )
            )
    return records


def from_names(template: TemplateSpec, rel_path: str, own: nz.OwnDetails | None = None) -> dict[str, FieldDraft]:
    """Values from the file name, or the nearest folder name, using the
    template's ``filename_pattern`` (e.g. "1234-56 AVE(JANE SMITH 604-555-0142)").

    Generic names such as "Image (2)" are skipped.
    """
    pattern = template.filename_pattern
    rt = template.record_types.get(template.customer_record or "")
    if not pattern or not rt or not rel_path:
        return {}
    from pathlib import PurePosixPath

    from ..naming import is_generic_name

    parts = PurePosixPath(rel_path.replace("\\", "/")).parts
    names = [PurePosixPath(parts[-1]).stem] + list(reversed(parts[:-1]))
    for name in names:
        if is_generic_name(name):
            continue
        m = pattern.search(name)
        if not m:
            continue
        found: dict[str, FieldDraft] = {}
        for key, raw in m.groupdict().items():
            spec = rt.fields[key]
            raw = (raw or "").strip(" -_,.")
            value, factor = typed_value(spec, raw) if raw else (None, 0)
            if spec.type in ("name", "text", "address") and raw:
                value, factor = nz.clean_text(raw), 1.0  # people type these; keep as written
            if value and not (own and own.matches(value)):
                found[key] = FieldDraft(
                    value=value,
                    confidence=round(FILENAME_CONFIDENCE * factor, 3),
                    page_index=None,
                    box=None,
                    evidence=f"File name: {name}"[:300],
                    extractor="filename",
                )
        # A phone number anywhere in the name, e.g. "(JOHN DOE) 604-555-0177".
        for key, spec in rt.fields.items():
            if spec.type == "phone" and key not in found:
                phone = nz.find_phone(name)
                if phone and not (own and own.matches(phone)):
                    found[key] = FieldDraft(
                        value=phone, confidence=FILENAME_CONFIDENCE, page_index=None, box=None,
                        evidence=f"File name: {name}"[:300], extractor="filename",
                    )
        if found:
            return found
    return {}


def _merge_names(rt: RecordTypeSpec, rec: RecordDraft | None, named: dict[str, FieldDraft]) -> RecordDraft | None:
    """Values typed into file and folder names win over values read from pages.

    For fields that allow several values (site addresses), the page value is
    kept as an extra value.
    """
    if not named:
        return rec
    rec = rec or RecordDraft(record_type=rt.key, page_index=0)
    for fkey, fd in named.items():
        cur = rec.fields.get(fkey)
        spec = rt.fields[fkey]
        if (
            cur is not None
            and spec.multiple
            and _norm_key(cur.value) != _norm_key(fd.value)
            and (spec.type != "address" or nz.find_address(cur.value))
        ):
            rec.extra.setdefault(fkey, []).insert(0, cur)
        rec.fields[fkey] = fd
    return rec


def extract(
    template: TemplateSpec,
    pages: list[PageInput],
    own: nz.OwnDetails | None = None,
    rel_path: str = "",
) -> tuple[list[RecordDraft], dict[int, list[str]]]:
    """Run the rules over a whole client file.

    Returns the record drafts and, per page index, the detected page types.
    """
    headings = heading_set(template)
    records: list[RecordDraft] = []
    page_types: dict[int, list[str]] = {}
    usable = []
    for page in (p for p in pages if not p.blank and p.lines):
        if page.skip_reason or skip_reason(template, page.text, own):
            page_types[page.index] = [SKIPPED]
        else:
            usable.append(page)
            page_types[page.index] = detect_page_types(template, page)

    for key, rt in template.record_types.items():
        if rt.scope == "file":
            rec = extract_file_record(rt, usable, own, headings)
            if key == template.customer_record:
                rec = _merge_names(rt, rec, from_names(template, rel_path, own))
            if rec:
                records.append(rec)
        elif rt.mode == "sentences":
            for page in usable:
                records.extend(extract_sentences(rt, page))
        else:
            for page in usable:
                if key in page_types.get(page.index, []):
                    records.extend(extract_page_records(rt, page, own, headings))
    return records, page_types


def pages_needing_cloud(
    template: TemplateSpec,
    pages: list[PageInput],
    records: list[RecordDraft],
    page_types: dict[int, list[str]],
    threshold: float,
    low_ocr_conf: float,
) -> set[int]:
    """Pages the rules could not read confidently (hybrid mode sends these)."""
    need: set[int] = set()
    by_index = {p.index: p for p in pages}

    used = {r.page_index for r in records} | {
        fd.page_index for r in records for fd in r.fields.values() if fd.page_index is not None
    }
    for page in pages:
        if page.blank or SKIPPED in page_types.get(page.index, []):
            continue
        if not page.lines or page.ocr_conf < low_ocr_conf:
            need.add(page.index)
        elif (
            not page_types.get(page.index)
            and page.index not in used
            and (page.ocr_conf < UNKNOWN_PAGE_CONF or any(_line_conf(ln) < threshold for ln in page.lines))
        ):
            # Text the rules found nothing in and could not read cleanly: often a
            # handwritten note or a garbled heading ("Servjce cal|") hiding a service visit.
            need.add(page.index)

    for key, rt in template.record_types.items():
        required = [k for k, f in rt.fields.items() if f.required]
        if rt.scope == "file":
            rec = next((r for r in records if r.record_type == key), None)
            weak = rec is None or any(
                k not in rec.fields or rec.fields[k].confidence < threshold for k in required
            )
            if weak:
                # The customer's details are normally on the cover: the first page that
                # is not blank and not left out (a supplier's slip is never sent).
                first = next(
                    (p.index for p in pages if not p.blank and SKIPPED not in page_types.get(p.index, [])), None
                )
                if first is not None:
                    need.add(first)
        elif rt.mode == "fields":
            for rec in (r for r in records if r.record_type == key):
                if any(k not in rec.fields or rec.fields[k].confidence < threshold for k in required):
                    if rec.page_index is not None and rec.page_index in by_index:
                        need.add(rec.page_index)
    return need
