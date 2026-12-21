"""Small WebP previews of image and PDF attachments, made on first request and cached.

Thumbnails live in <source>/thumbnails/<sha[:2]>/<sha>-v1-<size>.webp. Attachments are
content-addressed, so one thumbnail serves every email that carries the same file. When a
file cannot be previewed, an empty .none marker is cached so it is not retried on every request.
"""

import threading
import warnings
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from .store import Source, write_atomic

VERSION = "v1"
SIZE = 256
MAX_FILE_BYTES = 60 * 1024 * 1024
IMAGE_FORMATS = ["JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "ICO"]

# Refuse images that would decompress to more than about 64 megapixels (decompression bombs).
Image.MAX_IMAGE_PIXELS = 64_000_000

_workers = threading.BoundedSemaphore(2)            # at most two thumbnails being made at once
_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


def _paths(source: Source, sha: str) -> tuple[Path, Path]:
    folder = source.root / "thumbnails" / sha[:2]
    stem = f"{sha}-{VERSION}-{SIZE}"
    return folder / f"{stem}.webp", folder / f"{stem}.none"


def _from_image(path: Path) -> Image.Image:
    # Pillow only warns between the limit and twice the limit; treat that as a refusal too.
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        return _decode_image(path)


def _decode_image(path: Path) -> Image.Image:
    with Image.open(path, formats=IMAGE_FORMATS) as img:
        img.seek(0)                                  # first frame of animated GIFs
        img = ImageOps.exif_transpose(img)           # phone photos: honour the rotation flag
        img.thumbnail((SIZE, SIZE), Image.Resampling.LANCZOS)
        return img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")


def _from_pdf(path: Path) -> Image.Image:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(path)
    try:
        page = pdf[0]
        width, height = page.get_size()
        bitmap = page.render(scale=SIZE / max(width, height, 1), fill_color=(255, 255, 255, 255))
        img = bitmap.to_pil().convert("RGB")
        page.close()
        return img
    finally:
        pdf.close()


def _render(path: Path) -> bytes | None:
    if path.stat().st_size > MAX_FILE_BYTES:
        return None
    with open(path, "rb") as f:
        is_pdf = f.read(5) == b"%PDF-"
    try:
        img = _from_pdf(path) if is_pdf else _from_image(path)
    except Exception:  # unsupported, encrypted, corrupt or too large: no preview
        return None
    out = BytesIO()
    img.save(out, "WEBP", quality=80, method=4)
    return out.getvalue()


def thumbnail(source: Source, sha: str) -> Path | None:
    """Path to the cached thumbnail for an attachment, making it if needed. None if not previewable."""
    original = source.attachment_file(sha)
    if original is None:
        return None
    done, failed = _paths(source, sha)
    if done.exists():
        return done
    if failed.exists():
        return None
    with _locks[sha], _workers:
        if done.exists():
            return done
        data = _render(original)
        if data is None:
            write_atomic(failed, b"")
            return None
        write_atomic(done, data)
        return done
