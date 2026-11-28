"""The listing's pictures, made once per change: decoded under caps, re-encoded as WebP without their metadata, and
named by the SHA-256 of the result. No creator file is ever served as it was uploaded."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 48_000_000
MAX_SIDE = 8192


class MediaError(Exception):
    pass


def _open(data: bytes) -> Image.Image:
    if not (data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"):
        raise MediaError("PNG or JPEG only")
    try:
        im = Image.open(io.BytesIO(data), formats=["PNG", "JPEG"])
        w, h = im.size
        if w > MAX_SIDE or h > MAX_SIDE or w * h > 40_000_000:
            raise MediaError(f"{w} × {h} is larger than the 40 megapixels a picture may have")
        im.seek(0)
        im.load()
        im = ImageOps.exif_transpose(im)
    except MediaError:
        raise
    except Exception as e:  # a broken or hostile file: Pillow's own errors, the decompression bomb guard
        raise MediaError(f"does not decode ({type(e).__name__})") from None
    alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    return im.convert("RGBA" if alpha else "RGB")


def _webp(im: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=quality, method=6)
    return buf.getvalue()


def _store(out_dir: Path, data: bytes, w: int, h: int) -> dict:
    name = hashlib.sha256(data).hexdigest() + ".webp"
    path = out_dir / name
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    return {"file": name, "width": w, "height": h}


def icon(data: bytes, out_dir: Path) -> dict:
    im = _open(data)
    if im.size[0] != im.size[1] or im.size[0] < 256:
        raise MediaError(f"the icon must be square and at least 256 × 256 ({im.size[0]} × {im.size[1]})")
    im = im.resize((256, 256), Image.LANCZOS)
    return _store(out_dir, _webp(im, 85), 256, 256)


def picture(data: bytes, out_dir: Path) -> tuple[dict, dict]:
    """A gallery picture: the full one (within 1600 × 1600) and its card thumbnail (640 × 360, cut to fit)."""
    im = _open(data)
    if im.size[0] < 16 or im.size[1] < 16:
        raise MediaError("smaller than 16 × 16")
    full = im.copy()
    full.thumbnail((1600, 1600), Image.LANCZOS)
    thumb = ImageOps.fit(im, (640, 360), Image.LANCZOS)
    return (_store(out_dir, _webp(full, 82), *full.size), _store(out_dir, _webp(thumb, 80), 640, 360))
