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

    def as_json(self) -> dict:
        return {"text": self.text, "box": self.box, "conf": round(self.conf, 1)}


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


def ocr_page(image: Image.Image, lang: str = "eng") -> tuple[list[OCRLine], float]:
    """Return text lines with boxes and the mean word confidence (0-100)."""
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
        lines.append(OCRLine(text=" ".join(words), box=box, conf=conf))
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
