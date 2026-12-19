"""Small, cached image variants for browser clue pages."""
from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
from typing import Literal
from urllib.parse import quote

from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps

ImageVariant = Literal["full", "preview"]

PREVIEW_MAX_SIZE = (1920, 1080)
_PREVIEW_CACHE_DIR = os.path.join(tempfile.gettempdir(), "juben-image-previews")


def quote_image_name(name: str) -> str:
    """Quote a whitelisted image name while preserving nested path slashes."""
    return "/".join(
        quote(part, safe="")
        for part in str(name or "").replace("\\", "/").split("/")
    )


def _preview_path(path: str) -> str:
    stat = os.stat(path)
    cache_key = (
        f"{os.path.realpath(path)}\0{stat.st_mtime_ns}\0{stat.st_size}\0"
        f"{PREVIEW_MAX_SIZE[0]}x{PREVIEW_MAX_SIZE[1]}\0webp-82"
    )
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()
    return os.path.join(_PREVIEW_CACHE_DIR, f"{digest}.webp")


def _build_preview(path: str) -> str:
    destination = _preview_path(path)
    if os.path.isfile(destination):
        return destination

    os.makedirs(_PREVIEW_CACHE_DIR, exist_ok=True)
    temporary = f"{destination}.{uuid.uuid4().hex}.tmp"
    try:
        with Image.open(path) as source:
            source.seek(0)
            image = ImageOps.exif_transpose(source)
            image.thumbnail(PREVIEW_MAX_SIZE, Image.Resampling.LANCZOS)
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                image = image.convert("RGBA")
            else:
                image = image.convert("RGB")
            image.save(temporary, format="WEBP", quality=82, method=6)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return destination


def image_response(
    path: str,
    variant: ImageVariant,
    media_type: str,
) -> Response:
    """Return the original file or a 1080p-bounded WebP preview."""
    if variant == "preview":
        return FileResponse(
            _build_preview(path),
            media_type="image/webp",
            headers={"Cache-Control": "private, max-age=86400"},
        )
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )
