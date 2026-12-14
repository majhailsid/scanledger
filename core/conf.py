"""Application settings stored in the database, with safe defaults."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

DEFAULTS: dict[str, Any] = {
    # "rules" or "hybrid"
    "extraction_mode": "rules",
    "cloud_provider": "anthropic",
    "cloud_model": "claude-haiku-5-5",
    # USD per million tokens. Prices change: admins can edit these in Settings.
    "price_input_per_mtok": {
        "claude-haiku-5-5": 0.10,
        "claude-sonnet-5-5": 2.00,
        "claude-opus-5-5": 4.00,
    },
    "price_output_per_mtok": {
        "claude-haiku-5-5": 0.50,
        "claude-sonnet-5-5": 10.00,
        "claude-opus-5-5": 20.00,
    },
    "cost_cap_per_run": 10.0,
    # Values below this confidence are flagged "Needs check" and, in hybrid
    # mode, trigger cloud extraction of the page.
    "confidence_threshold": 0.75,
    # Mean OCR confidence below which a page is treated as handwriting / poor scan.
    "low_ocr_conf": 60.0,
    "tesseract_cmd": "",
    # Your own business's name, phone numbers, emails and addresses, one per
    # line. They are printed on your own invoices and letterheads, so they are
    # never taken as a customer's details.
    "own_details": "",
    "ocr_language": "eng",
    "update_repo": "majhailsid/scanledger",  # GitHub owner/repo whose releases are offered as updates
    # Pages are rendered at this maximum long edge for display and cloud use.
    "page_image_max_px": 1800,
}

CLOUD_MODELS = [
    ("claude-haiku-5-5", "Claude Haiku 5.5 (cheapest)"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5 (more accurate)"),
    ("claude-opus-5-5", "Claude Opus 5.5 (most accurate, most expensive)"),
]


def get(key: str) -> Any:
    from .models import AppSetting

    row = AppSetting.objects.filter(key=key).first()
    if row is None:
        return DEFAULTS.get(key)
    return row.value


def set(key: str, value: Any) -> None:  # noqa: A001 - mirrors get()
    from .models import AppSetting

    AppSetting.objects.update_or_create(key=key, defaults={"value": value})


def price(model: str) -> tuple[Decimal, Decimal]:
    pin = get("price_input_per_mtok") or {}
    pout = get("price_output_per_mtok") or {}
    return (
        Decimal(str(pin.get(model, DEFAULTS["price_input_per_mtok"].get(model, 4.0)))),
        Decimal(str(pout.get(model, DEFAULTS["price_output_per_mtok"].get(model, 20.0)))),
    )
