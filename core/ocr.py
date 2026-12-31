"""Local OCR with Tesseract (runs on this computer; nothing is uploaded)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

import pytesseract
from PIL import Image, ImageOps

from scanledger.paths import bundle_dir


class OCRUnavailable(RuntimeError):
    pass


@dataclass
class OCRLine:
    text: str
    box: list[int]  # x, y, w, h in the coordinates of the image given to ocr_page
    conf: float
    # Each word with its box [text, x, y, w, h], so table columns can be read.
    words: list[list] | None = None

    def as_json(self) -> dict:
        item = {"text": self.text, "box": self.box, "conf": round(self.conf, 1)}
        if self.words:
            item["words"] = self.words
        return item


def configure(tesseract_cmd: str = "") -> str:
    """Find tesseract: the setting, the bundled copy, then PATH."""
    candidates = [tesseract_cmd] if tesseract_cmd else []
    bundled = bundle_dir() / "tesseract"
    candidates += [str(bundled / "tesseract.exe"), str(bundled / "tesseract")]
    candidates += [r"C:\Program Files\Tesseract-OCR\tesseract.exe"]
    found = shutil.which("tesseract")
    if found:
        candidates.append(found)
    for cand in candidates:
        if cand and Path(cand).is_file():
            pytesseract.pytesseract.tesseract_cmd = cand
            tessdata = Path(cand).parent / "tessdata"
            if tessdata.is_dir():
                import os

                os.environ.setdefault("TESSDATA_PREFIX", str(tessdata))
            return cand
    raise OCRUnavailable(
        "Tesseract OCR was not found. Reinstall scanledger or set its location in Settings."
    )


RULE_RUN = 64  # a dark run this long (in pixels at about 300 dpi) is a ruling line, not a letter


def erase_rulings(image: Image.Image) -> Image.Image | None:
    """The page with table and form ruling lines painted white, or None if it has none.

    Tesseract often skips every word inside a ruled table (it takes the grid
    for a picture). Long straight dark runs are found by shrinking the page
    along one direction: only a run that fills a whole block stays dark. Two
    block offsets are used so the ends of a line are covered too.
    """
    from PIL import ImageChops, ImageFilter

    gray = image.convert("L")
    w, h = gray.size
    if min(w, h) < RULE_RUN * 4:
        return None
    dark = gray.point(lambda v: 255 if v < 128 else 0)  # dark pixels -> 255
    mask = Image.new("L", (w, h), 0)
    found = False
    for horizontal in (True, False):
        for off in (0, RULE_RUN // 2):
            n = ((w if horizontal else h) - off) // RULE_RUN
            if n < 2:
                continue
            box = (off, 0, off + n * RULE_RUN, h) if horizontal else (0, off, w, off + n * RULE_RUN)
            part = dark.crop(box)
            small_size = (n, h) if horizontal else (w, n)
            small = part.resize(small_size, Image.Resampling.BOX).point(lambda v: 255 if v > 235 else 0)
            if small.getbbox() is None:
                continue
            found = True
            big = small.resize(part.size, Image.Resampling.NEAREST)
            layer = Image.new("L", (w, h), 0)
            layer.paste(big, box[:2])
            mask = ImageChops.lighter(mask, layer)
    if not found:
        return None
    mask = mask.filter(ImageFilter.MaxFilter(5))  # cover the line's anti-aliased edges
    cleaned = gray.copy()
    cleaned.paste(255, mask=mask)
    return cleaned


def ocr_page(image: Image.Image, lang: str = "eng") -> tuple[list[OCRLine], float]:
    """Return text lines with boxes and the mean word confidence (0-100).

    A page with ruling lines (tables, forms) is also read with the lines
    erased, and the reading that finds more confident words is kept.
    """
    lines, conf = _ocr(image, lang)
    cleaned = erase_rulings(image)
    if cleaned is not None:
        c_lines, c_conf = _ocr(cleaned, lang)
        if _weight(c_lines, c_conf) > _weight(lines, conf):
            return c_lines, c_conf
    return lines, conf


def _weight(lines: list[OCRLine], conf: float) -> float:
    return sum(len(ln.words or [ln.text]) for ln in lines) * conf


def _ocr(image: Image.Image, lang: str) -> tuple[list[OCRLine], float]:
    work = image
    scale = 1.0
    # Small images OCR badly; upscale so text is roughly 300 dpi sized.
    if max(image.size) < 1600:
        scale = 2.0
        work = image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
    data = pytesseract.image_to_data(
        work, lang=lang, config="--psm 3", output_type=pytesseract.Output.DICT
    )
    grouped: dict[tuple[int, int, int], list[int]] = {}
    for i, word in enumerate(data["text"]):
        if not str(word).strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        grouped.setdefault(key, []).append(i)

    lines: list[OCRLine] = []
    confs: list[float] = []
    for idxs in grouped.values():
        words = [str(data["text"][i]).strip() for i in idxs]
        wconfs = [float(data["conf"][i]) for i in idxs if float(data["conf"][i]) >= 0]
        x0 = min(data["left"][i] for i in idxs)
        y0 = min(data["top"][i] for i in idxs)
        x1 = max(data["left"][i] + data["width"][i] for i in idxs)
        y1 = max(data["top"][i] + data["height"][i] for i in idxs)
        conf = sum(wconfs) / len(wconfs) if wconfs else 0.0
        confs.extend(wconfs)
        box = [round(x0 / scale), round(y0 / scale), round((x1 - x0) / scale), round((y1 - y0) / scale)]
        word_boxes = [
            [str(data["text"][i]).strip()]
            + [round(v / scale) for v in (data["left"][i], data["top"][i], data["width"][i], data["height"][i])]
            for i in idxs
        ]
        lines.append(OCRLine(text=" ".join(words), box=box, conf=conf, words=word_boxes))
    lines.sort(key=lambda ln: (ln.box[1], ln.box[0]))
    mean_conf = sum(confs) / len(confs) if confs else 0.0
    return lines, mean_conf


def detect_rotation(image: Image.Image) -> int:
    """Degrees to turn the page clockwise so text is upright (0, 90, 180, 270).

    Uses Tesseract's orientation detection; returns 0 if it cannot tell.
    """
    try:
        osd = pytesseract.image_to_osd(
            image, config="--psm 0 -c min_characters_to_try=10", output_type=pytesseract.Output.DICT
        )
        angle = int(osd.get("rotate", 0)) % 360
        return angle if angle in (90, 180, 270) else 0
    except (pytesseract.TesseractError, ValueError):
        return 0


def turn(image: Image.Image, angle: int) -> Image.Image:
    """Turn the page clockwise by ``angle`` degrees."""
    return image.rotate(-angle, expand=True) if angle else image


def ocr_page_upright(
    image: Image.Image, lang: str = "eng", low_conf: float = 60.0
) -> tuple[list[OCRLine], float, Image.Image, int]:
    """OCR a page, turning it first if it was scanned sideways or upside down.

    Pages that read well as scanned are not touched. For a poorly read page,
    the orientation Tesseract suggests (and 180 degrees, the commonest scanner
    mistake) is tried, and the most confident reading wins. Returns the lines,
    the mean confidence, the upright image and the angle it was turned by.
    """
    lines, conf = ocr_page(image, lang)
    if conf >= low_conf:
        return lines, conf, image, 0
    best = (lines, conf, image, 0)
    tried = {0}
    # 180 first: a stack fed in the wrong way round is the commonest case, and
    # each extra reading of a full page takes seconds.
    for angle in (180, None):
        if angle is None:
            angle = detect_rotation(image)
        if angle in tried:
            continue
        tried.add(angle)
        turned = turn(image, angle)
        t_lines, t_conf = ocr_page(turned, lang)
        if t_conf > best[1] + 5:
            best = (t_lines, t_conf, turned, angle)
        if best[1] >= low_conf:
            break
    return best


def read_region(image: Image.Image, lang: str = "eng") -> str:
    """Read the text inside a box the reviewer drew on a page, as one line."""
    work = image.convert("L")
    if work.height < 300:  # small crops OCR badly; enlarge like a 300 dpi scan
        factor = max(2, round(300 / max(1, work.height)))
        work = work.resize((work.width * factor, work.height * factor), Image.Resampling.LANCZOS)
    work = ImageOps.expand(work, border=20, fill=255)  # Tesseract misreads text touching the edge
    text = pytesseract.image_to_string(work, lang=lang, config="--psm 6")
    return " ".join(part.strip() for part in text.splitlines() if part.strip())
