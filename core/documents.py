"""Reading scanned documents without ever modifying them.

Source files are opened read-only. Pages are rendered into memory; a reduced
copy of each page image is kept in scanledger's own data folder for display
in the review screen.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

from PIL import Image, ImageOps, ImageSequence

from scanledger import paths

SUPPORTED_EXTENSIONS = {".tif", ".tiff", ".jpg", ".jpeg", ".png", ".pdf"}

# Scans can be large; allow up to ~200 megapixels per page while keeping
# Pillow's protection against decompression bombs.
Image.MAX_IMAGE_PIXELS = 200_000_000

PDF_RENDER_DPI = 250


def is_supported(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_EXTENSIONS and not path.name.startswith(("~$", "."))


def discover(root: Path) -> Iterator[Path]:
    """Yield supported files under ``root``, sorted, without following links."""
    own = paths.data_dir().resolve()  # the app's saved page images are never scans to read
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and (Path(dirpath) / d).resolve() != own)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            if is_supported(path):
                yield path


def sha256_of(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def iter_pages(path: Path) -> Iterator[Image.Image]:
    """Yield each page as a grayscale PIL image (in memory)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(str(path))
        try:
            for i in range(len(pdf)):
                page = pdf[i]
                bitmap = page.render(scale=PDF_RENDER_DPI / 72)
                image = bitmap.to_pil().convert("L")
                page.close()
                yield image
        finally:
            pdf.close()
        return

    with open(path, "rb") as fh, Image.open(fh) as img:
        for frame in ImageSequence.Iterator(img):
            page = ImageOps.exif_transpose(frame.copy())
            if page.mode not in ("L", "1") or page.mode == "1":
                page = page.convert("L")
            yield page


def save_preview(image: Image.Image, dest: Path, max_px: int) -> tuple[float, int, int]:
    """Save a reduced JPEG copy for display. Returns (scale, width, height)."""
    scale = min(1.0, max_px / max(image.size))
    preview = image
    if scale < 1.0:
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        preview = image.resize(size, Image.Resampling.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    preview.save(dest, "JPEG", quality=80, optimize=True)
    return scale, preview.width, preview.height
