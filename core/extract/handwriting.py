"""Read the handwritten boxes of a known printed form with TrOCR, on this computer.

Optional: needs `pip install -r requirements-handwriting.txt` (PyTorch and
transformers). The model (about 2 GB) downloads on first use. Without these,
form pages are left to the rules, and to the cloud in Hybrid mode.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from importlib.util import find_spec

import pytesseract
from PIL import Image

from ..template_schema import FormSpec, TemplateSpec
from .base import FieldDraft, RecordDraft

logger = logging.getLogger(__name__)

MODEL_ID = "microsoft/trocr-large-handwritten"
MODEL_REVISION = "e68501f437cd2587ae5d68ee457964cac824ddee"  # pinned: a changed model on the hub is never picked up silently
# TrOCR gives no calibrated score, so every handwritten value goes to review.
CONFIDENCE = 0.6
# shortcut: notes beyond this many lines in one free-writing area are left to review; raise if notes run long.
MAX_LINES = 12
_model = None


def available() -> bool:
    return bool(find_spec("torch") and find_spec("transformers"))


def _read(image: Image.Image) -> str:
    global _model
    if _model is None:
        from transformers import TrOCRProcessor, VisionEncoderDecoderModel

        _model = (
            TrOCRProcessor.from_pretrained(MODEL_ID, revision=MODEL_REVISION),
            VisionEncoderDecoderModel.from_pretrained(MODEL_ID, revision=MODEL_REVISION).eval(),
        )
    processor, model = _model
    ids = model.generate(processor(images=image, return_tensors="pt").pixel_values, max_new_tokens=64)
    return processor.batch_decode(ids, skip_special_tokens=True)[0]


def _locate(image: Image.Image, form: FormSpec) -> Callable[[float, float], tuple[int, int]] | None:
    """Find the form's two printed anchor words. Returns form coordinates -> page pixels, or None."""
    small = image.convert("L")
    small.thumbnail((max(form.size), max(form.size)))
    data = pytesseract.image_to_data(small, output_type=pytesseract.Output.DICT)
    (word_a, ref_a), (word_b, ref_b) = form.anchors.items()
    hits: dict[str, list[tuple[int, int]]] = {word_a: [], word_b: []}
    for i, word in enumerate(data["text"]):
        if word.strip() in hits and float(data["conf"][i]) > 60:
            hits[word.strip()].append((data["left"][i], data["top"][i]))
    ref_v = (ref_b[0] - ref_a[0], ref_b[1] - ref_a[1])
    expected = small.width / form.size[0]
    best = None
    # The same word can be printed twice; keep the pair whose distance and direction fit the form.
    for pa in hits[word_a]:
        for pb in hits[word_b]:
            v = (pb[0] - pa[0], pb[1] - pa[1])
            scale = math.hypot(*v) / math.hypot(*ref_v)
            err = abs(scale / expected - 1) + abs(math.atan2(v[1], v[0]) - math.atan2(ref_v[1], ref_v[0]))
            if err < 0.15 and (best is None or err < best[0]):
                best = (err, pa, scale)
    if best is None:
        return None
    _, (ax, ay), scale = best
    k = image.width / small.width
    return lambda x, y: (round((ax + (x - ref_a[0]) * scale) * k), round((ay + (y - ref_a[1]) * scale) * k))


def _has_ink(crop: Image.Image) -> bool:
    """Skip empty boxes: the model invents text for them. Edges are left out (box lines, labels)."""
    w, h = crop.size
    hist = crop.convert("L").crop((round(w * 0.03), round(h * 0.3), round(w * 0.97), round(h * 0.8))).histogram()
    total = max(1, sum(hist))
    paper = next(i for i in range(256) if sum(hist[: i + 1]) * 2 >= total)  # median shade
    # Relative to this box's own paper, so faint pencil and grey scans still count.
    return sum(hist[: max(0, paper - 40)]) / total > 0.02


def _split_lines(crop: Image.Image, unit: float) -> list[Image.Image]:
    """Cut a free-writing area into its handwritten lines, by where the ink is.

    Printed ruled lines (dark across most of the width) are ignored, so writing
    that wanders across them is still read whole. ``unit`` is page pixels per form unit.
    """
    gray = crop.convert("L")
    hist = gray.histogram()
    total = max(1, sum(hist))
    paper = next(i for i in range(256) if sum(hist[: i + 1]) * 2 >= total)
    dark = max(0, paper - 40)
    ink = gray.point(lambda v: 255 if v < dark else 0)
    profile = [v / 255 for v in ink.resize((1, gray.height), Image.Resampling.BOX).tobytes()]
    gap_max, min_height, pad = 6 * unit, 12 * unit, round(6 * unit)
    bands: list[tuple[int, int]] = []
    start = end = None
    for y, share in enumerate(profile):
        if 0.015 < share < 0.5:
            start = y if start is None else start
            end = y
        elif start is not None and y - end > gap_max:
            bands.append((start, end))
            start = None
    if start is not None:
        bands.append((start, end))

    def cut(a: int, b: int) -> list[tuple[int, int]]:
        # Lines touching through descenders: split a tall band at its least-inked row.
        if b - a <= 75 * unit:
            return [(a, b)]
        y = min(range(a + round(25 * unit), b - round(25 * unit)), key=lambda r: profile[r])
        return cut(a, y) + cut(y, b)

    lines = [band for a, b in bands for band in cut(a, b)]
    return [
        gray.crop((0, max(0, a - pad), gray.width, min(gray.height, b + pad + 1)))
        for a, b in lines
        if b - a >= min_height
    ][:MAX_LINES]


def find_form(image: Image.Image, ocr_text: str, forms: list[FormSpec], page_index: int):
    """Which of ``forms`` the page is, by its words and printed anchors (OCR only, no
    handwriting model). Returns (form, turned image, form -> page mapping) or None."""
    text = ocr_text.casefold()
    for form in forms:
        if not all(m.casefold() in text for m in form.match):
            continue
        for angle in (0, 90, 270, 180):  # forms are often scanned sideways
            turned = image.rotate(angle, expand=True) if angle else image
            to_page = _locate(turned, form)
            if to_page:
                return form, turned, to_page
        logger.info("Page %s has the words of form '%s' but its anchors were not found", page_index + 1, form.name)
    return None


def read_page(image: Image.Image, ocr_text: str, spec: TemplateSpec, page_index: int) -> list[RecordDraft]:
    """Read one page if it is one of the template's forms; [] otherwise."""
    found = find_form(image, ocr_text, spec.forms, page_index)
    if not found or found[0].ignore:
        return []
    form, turned, to_page = found
    return read_form(turned, form, to_page, page_index)


def read_form(image, form: FormSpec, to_page, page_index: int) -> list[RecordDraft]:
    texts: dict[tuple[str, str], list[str]] = {}
    crops: dict[tuple[str, str], list[dict]] = {}
    unit = (to_page(form.size[0], 0)[0] - to_page(0, 0)[0]) / form.size[0]
    for rt, key, (x0, y0, x1, y1), split in form.boxes:
        crop = image.crop((*to_page(x0, y0), *to_page(x1, y1))).convert("RGB")
        pieces = _split_lines(crop, unit) if split else ([crop] if _has_ink(crop) else [])
        for piece in pieces:
            pad = piece.height // 3  # white margin, like the handwriting lines the model was trained on
            framed = Image.new("RGB", (piece.width + 2 * pad, piece.height + 2 * pad), "white")
            framed.paste(piece.convert("RGB"), (pad, pad))
            value = _read(framed).strip(" .")
            if sum(ch.isalnum() for ch in value) >= 2:  # a stray mark is read as "0" or "#"
                texts.setdefault((rt, key), []).append(value)
                crops.setdefault((rt, key), []).append({"image": framed.convert("L"), "text": value})
    records: dict[str, RecordDraft] = {}
    for (rt, key), parts in texts.items():
        rec = records.setdefault(rt, RecordDraft(record_type=rt, page_index=page_index))
        rec.fields[key] = FieldDraft(
            value=" ".join(parts)[:500],
            confidence=CONFIDENCE,
            page_index=page_index,
            evidence=f"Handwriting read by TrOCR ({form.name})",
            extractor="handwriting",
            lines=crops[(rt, key)],
        )
    return list(records.values())
