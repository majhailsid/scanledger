"""Suggested file names for scans (scanledger never renames files itself)."""

from __future__ import annotations

import re
from pathlib import Path

GENERIC = re.compile(r"^(image|img|scan|scanned|document|doc|page|file|untitled|f p)[\s_\-()\d]*$", re.I)
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def is_generic_name(filename: str) -> bool:
    return bool(GENERIC.match(Path(filename).stem.strip()))


def safe_filename(text: str, max_len: int = 150) -> str:
    text = INVALID.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if text.lower() in RESERVED:
        text = f"_{text}"
    return text[:max_len].rstrip(" .")


def suggest(pattern: str, customer: str, site: str, extension: str) -> str:
    site_part = re.sub(r"\s+", "-", site.strip(), count=1) if site else ""
    values = {"customer": customer.strip(), "site": site_part}
    if not values["customer"] and not values["site"]:
        return ""
    try:
        name = pattern.format(**values)
    except (KeyError, IndexError, ValueError):
        name = "{site} ({customer})".format(**values)
    # Tidy up when one side is missing: "() ", " - " leftovers.
    name = re.sub(r"\(\s*\)", "", name)
    name = re.sub(r"^\s*[-–]\s*|\s*[-–]\s*$", "", name)
    name = safe_filename(name)
    return f"{name}{extension.lower()}" if name else ""
