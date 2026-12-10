"""Validate uploads and turn pages into JPEG images."""
import hashlib
import io
import threading

import pymupdf
from PIL import Image, ImageOps

RENDER_DPI = 200
THUMB_DPI = 40
MAX_SIDE = 2400
Image.MAX_IMAGE_PIXELS = 60_000_000


# PyMuPDF does not support use from several threads, so every call takes turns.
PDF_LOCK = threading.Lock()


class BadUpload(ValueError):
    pass


def sniff(data: bytes) -> str:
    """Decide the type from the file's content, not its name."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    raise BadUpload("Only PDF, JPG and PNG files are accepted.")


def page_count(path, kind: str, max_pages: int) -> int:
    try:
        if kind == "pdf":
            with PDF_LOCK, pymupdf.open(path, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise BadUpload("Password-protected PDFs are not supported.")
                count = doc.page_count
        else:
            with Image.open(path) as image:
                image.load()
            count = 1
    except BadUpload:
        raise
    except Exception as exc:
        raise BadUpload("The file is damaged or too large to open.") from exc
    if not 1 <= count <= max_pages:
        raise BadUpload(f"The file must have between 1 and {max_pages} pages.")
    return count


def _to_jpeg(image: Image.Image, max_side: int) -> bytes:
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=88)
    return out.getvalue()


def render_page(path, kind: str, number: int, thumbnail: bool = False) -> bytes:
    if kind == "pdf":
        with PDF_LOCK, pymupdf.open(path) as doc:
            page = doc[number - 1]
            dpi = THUMB_DPI if thumbnail else RENDER_DPI
            # Cap the size so a huge page cannot exhaust memory.
            longest = max(page.rect.width, page.rect.height) or 1
            zoom = min(dpi / 72, MAX_SIDE / longest)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    else:
        image = ImageOps.exif_transpose(Image.open(path))
    return _to_jpeg(image, 360 if thumbnail else MAX_SIDE)


def crop(image_path, x: float, y: float, width: float, height: float) -> bytes:
    with Image.open(image_path) as image:
        w, h = image.size
        box = (int(x * w), int(y * h), int(min(1, x + width) * w), int(min(1, y + height) * h))
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            raise BadUpload("The selected area is too small.")
        return _to_jpeg(image.crop(box), 1200)


def pdf_to_images(data: bytes, dpi: int = 90) -> list[bytes]:
    with PDF_LOCK, pymupdf.open(stream=data, filetype="pdf") as doc:
        return [page.get_pixmap(dpi=dpi, alpha=False).tobytes("png") for page in doc]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
