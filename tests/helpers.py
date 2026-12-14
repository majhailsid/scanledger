"""Build realistic test scans (multi-page TIFF) with real printed text."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",  # Linux
    r"C:\Windows\Fonts\arial.ttf",  # Windows
    "/System/Library/Fonts/Supplemental/Arial.ttf",  # macOS
]
FONT = next((f for f in _FONTS if Path(f).is_file()), _FONTS[0])


def _page(lines: list[str]) -> Image.Image:
    img = Image.new("L", (2550, 3300), 255)  # Letter at 300 dpi
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, 44)
    y = 200
    for line in lines:
        draw.text((180, y), line, fill=0, font=font)
        y += 90
    return img


COVER = [
    "CLIENT FOLDER",
    "Customer: Maple Grove Strata",
    "Contact: Jane Smith",
    "Phone: 604-555-0142",
    "Email: jane.smith@example.com",
    "Site address: 1234 Oak Street",
]

BACKFLOW = [
    "BACKFLOW ASSEMBLY TEST REPORT",
    "Test date: 2023-03-15",
    "Assembly serial: RP12345",
    "Location: Mechanical room",
    "Result: Pass",
    "Assembly serial: DC77881",
    "Location: Irrigation",
]

INVOICE = [
    "INVOICE",
    "Invoice No: 10442",
    "Service date: 2022-11-02",
    "Work performed: Annual boiler service and cleaning",
    "We recommend replacing the expansion tank next visit.",
]


def make_client_tiff(path: Path, pages: list[list[str]] | None = None, upside_down: bool = False) -> Path:
    pages = pages or [COVER, BACKFLOW, INVOICE]
    images = [_page(p) for p in pages]
    if upside_down:  # like a stack fed into the scanner the wrong way round
        images = [im.rotate(180) for im in images]
    path.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(path, save_all=True, append_images=images[1:], compression="tiff_lzw", dpi=(300, 300))
    return path
