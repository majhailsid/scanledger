"""Optional cloud extractor (Anthropic Claude).

Only used in Hybrid mode, only for pages the rules could not read
confidently, only after the user approves the estimated cost, and never past
the spending cap. Sends one page image at a time.
"""

from __future__ import annotations

import base64
import io
import json
import logging
from dataclasses import dataclass
from decimal import Decimal

from PIL import Image

from ..template_schema import TemplateSpec
from .base import FieldDraft, RecordDraft

logger = logging.getLogger(__name__)

CLOUD_CONFIDENCE = 0.85
MAX_IMAGE_EDGE = 1568  # the API downsizes larger images anyway
PROMPT_TOKENS_EST = 1500
OUTPUT_TOKENS_EST = 900


class CloudError(RuntimeError):
    pass


@dataclass
class CloudResult:
    records: list[RecordDraft]
    input_tokens: int
    output_tokens: int
    cost: Decimal


def image_tokens(width: int, height: int) -> int:
    scale = min(1.0, MAX_IMAGE_EDGE / max(width, height, 1))
    return int((width * scale) * (height * scale) / 750) + 1


def estimate_page_cost(width: int, height: int, price_in: Decimal, price_out: Decimal) -> Decimal:
    tokens_in = image_tokens(width, height) + PROMPT_TOKENS_EST
    cost = (Decimal(tokens_in) * price_in + Decimal(OUTPUT_TOKENS_EST) * price_out) / Decimal(1_000_000)
    return cost * Decimal("1.2")  # safety margin


def build_schema(template: TemplateSpec) -> dict:
    keys: list[str] = []
    for rt in template.record_types.values():
        for k in rt.fields:
            if k not in keys:
                keys.append(k)
    # Plain strings, "" when missing: the API allows at most 16 union-typed
    # (string-or-null) fields per schema, and a template easily has more.
    nullable = {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "record_type": {"type": "string", "enum": list(template.record_types)},
                        "values": {
                            "type": "object",
                            "properties": {k: nullable for k in keys},
                            "required": keys,
                            "additionalProperties": False,
                        },
                    },
                    "required": ["record_type", "values"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["records"],
        "additionalProperties": False,
    }


TYPE_RULES = {
    "name": "the name only, without notes, titles or relationships (write \"Priya Sandhu\", not \"Priya Sandhu (wife)\")",
    "phone": "all digits as written, with the area code",
    "email": "the full address, in lower case",
    "date": "YYYY-MM-DD; empty if the day, month or year is not written",
    "address": "street number and street name as written (add the unit or city only if written on the same line)",
    "number": "the number only",
}


def _field_rule(f) -> str:
    if f.pattern:
        return "the number or code only, without words such as \"Invoice #\", \"No.\" or \"W/O\""
    if f.type == "choice" and f.choices:
        return "exactly one of: " + ", ".join(f.choices)
    return TYPE_RULES.get(f.type, "word for word as written")


def build_instructions(template: TemplateSpec, page_number: int, own_details: str = "") -> str:
    lines = [
        "You are reading one scanned page from a trades business's paper client file "
        "(cover sheets, invoices, work orders, test reports, permits, handwritten notes).",
        "Transcribe values exactly as written on the page, including handwriting. Read blurred, faint, "
        "tilted or faxed text carefully; check each digit of phone numbers, dates and serial numbers.",
        "Never guess or invent a value: use an empty string when a value is missing or unreadable. "
        "Ignore text that is crossed out.",
        "The customer is the person or company the work was done for: not the business itself, "
        "not a supplier, not a technician. On a cover, estimate or work order, a phone number or email "
        "written anywhere (often by hand at the top or in a margin, without a label) is the customer's, "
        "unless it is one of the business's own details.",
        "A supplier's invoice, packing slip, rental contract or bill of lading addressed to the business "
        "has no customer: return no customer record for it.",
    ]
    own = [ln.strip() for ln in (own_details or "").splitlines() if ln.strip()]
    if own:
        lines.append("These details belong to the business itself and must never be given as the customer's: "
                     + "; ".join(own[:12]) + ".")
    lines += [
        "Return one record per item found: one per row of a table, one per backflow assembly, one per visit.",
        "A value written once for a whole table (for example one test date above it) belongs to every row.",
        f"This is page {page_number} of the file. Record types to look for, with each field and how to write it:",
    ]
    for rt in template.record_types.values():
        if rt.mode == "sentences":
            lines.append(
                f"- {rt.key} ({rt.label}): each sentence that recommends or mentions follow-up work, "
                f"copied word for word into '{next(iter(rt.fields), 'text')}'. "
                f"Typical words: {', '.join(rt.keywords[:8])}."
            )
            continue
        scope = "one per file, usually on the cover page" if rt.scope == "file" else "zero or more per page"
        lines.append(f"- {rt.key} ({rt.label}, {scope}):")
        for k, f in rt.fields.items():
            seen_as = ", ".join(f'"{lb}"' for lb in f.labels[:4])
            lines.append(f"    {k} = {f.label}" + (f" (labelled e.g. {seen_as})" if seen_as else "") + f": {_field_rule(f)}")
    lines.append("For each record, set only the fields that belong to its record type; leave the others empty.")
    return "\n".join(lines)


def _encode(image: Image.Image) -> str:
    img = image
    scale = min(1.0, MAX_IMAGE_EDGE / max(img.size))
    if scale < 1.0:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.convert("L").save(buf, "JPEG", quality=85)
    return base64.standard_b64encode(buf.getvalue()).decode("ascii")


def extract_page(
    template: TemplateSpec,
    image: Image.Image,
    page_index: int,
    api_key: str,
    model: str,
    price_in: Decimal,
    price_out: Decimal,
    own_details: str = "",
) -> CloudResult:
    import anthropic

    client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=120)
    try:
        response = client.messages.create(
            model=model,
            max_tokens=8000,
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": build_schema(template)},
            },
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": "image/jpeg", "data": _encode(image)},
                        },
                        {"type": "text", "text": build_instructions(template, page_index + 1, own_details)},
                    ],
                }
            ],
        )
    except anthropic.AuthenticationError as exc:
        raise CloudError("The cloud API key was rejected. Check it in Settings.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise CloudError("The cloud API key is not allowed to use this model.") from exc
    except anthropic.NotFoundError as exc:
        raise CloudError(f"Unknown cloud model '{model}'. Check Settings.") from exc
    except anthropic.RateLimitError as exc:
        raise CloudError("The cloud service is rate limiting requests. Try again later.") from exc
    except anthropic.BadRequestError as exc:
        # The API's reason (e.g. "credit balance is too low"); it never contains the key.
        reason = (exc.body or {}).get("error", {}).get("message", "") if isinstance(exc.body, dict) else ""
        raise CloudError(f"The cloud service rejected the request (400): {reason[:300] or 'no reason given'}") from exc
    except anthropic.APIStatusError as exc:
        raise CloudError(f"Cloud service error ({exc.status_code}).") from exc
    except anthropic.APIConnectionError as exc:
        raise CloudError("Could not reach the cloud service. Check the internet connection.") from exc

    usage = response.usage
    cost = (
        Decimal(usage.input_tokens) * price_in + Decimal(usage.output_tokens) * price_out
    ) / Decimal(1_000_000)

    if response.stop_reason in ("refusal", "max_tokens"):
        logger.warning("Cloud extraction of page %s stopped: %s", page_index + 1, response.stop_reason)
        return CloudResult([], usage.input_tokens, usage.output_tokens, cost)

    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Cloud extraction of page %s returned invalid JSON", page_index + 1)
        return CloudResult([], usage.input_tokens, usage.output_tokens, cost)

    records: list[RecordDraft] = []
    for item in data.get("records", []):
        rkey = item.get("record_type")
        rt = template.record_types.get(rkey)
        if rt is None:
            continue
        values = item.get("values") or {}
        rec = RecordDraft(record_type=rkey, page_index=page_index)
        for fkey in rt.fields:
            val = values.get(fkey)
            if isinstance(val, str) and val.strip():
                rec.fields[fkey] = FieldDraft(
                    value=val.strip()[:500],
                    confidence=CLOUD_CONFIDENCE,
                    page_index=page_index,
                    box=None,
                    evidence="Read by cloud extractor",
                    extractor="cloud",
                )
        if rec.fields:
            records.append(rec)
    return CloudResult(records, usage.input_tokens, usage.output_tokens, cost)
