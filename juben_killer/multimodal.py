"""Multimodal image-clue helpers with automatic graceful degradation for text-only models.

Scheme B design:
- Agents inspect whitelisted chapter images on demand via ``inspect_image``.
- Images are resized to a bounded edge and encoded as base64 ``image_url`` blocks.
- If a model/endpoint rejects multimodal content (HTTP 400/422), the endpoint/model pair is
  cached as non-vision, ``image_url`` parts are stripped into text fallbacks, and the request
  is retried transparently without interrupting the game.
"""
from __future__ import annotations

import base64
import copy
import io
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageOps


_MAX_IMAGE_EDGE = 1280
_VISION_CACHE_LOCK = threading.Lock()
_VISION_SUPPORT_CACHE: Dict[Tuple[str, str], bool] = {}

_VISION_ERROR_MARKERS = (
    "image_url",
    "multimodal",
    "vision",
    "image input",
    "images are not supported",
    "does not support image",
    "not support image",
    "content must be a string",
    "expected a string",
    "unsupported content type",
    "invalid content type",
    "unknown variant `image_url`",
    "image is not supported",
)


def vision_cache_key(base_url: str, model: str) -> Tuple[str, str]:
    return (str(base_url or "").strip().lower(), str(model or "").strip().lower())


def is_vision_supported(base_url: str, model: str) -> bool:
    """Return cached vision capability; defaults to True until an endpoint rejects images."""
    key = vision_cache_key(base_url, model)
    with _VISION_CACHE_LOCK:
        return _VISION_SUPPORT_CACHE.get(key, True)


def mark_vision_supported(base_url: str, model: str, supported: bool) -> None:
    key = vision_cache_key(base_url, model)
    with _VISION_CACHE_LOCK:
        _VISION_SUPPORT_CACHE[key] = bool(supported)


def reset_vision_cache() -> None:
    with _VISION_CACHE_LOCK:
        _VISION_SUPPORT_CACHE.clear()


def is_vision_rejection_error(exc: Exception) -> bool:
    """Heuristic detection for upstream models rejecting multimodal image_url payloads."""
    raw_status = getattr(exc, "status_code", None)
    try:
        http_status = int(raw_status) if raw_status is not None else None
    except (TypeError, ValueError):
        http_status = None
    if http_status is not None and http_status not in (400, 415, 422):
        return False
    text = str(exc).lower()
    return any(marker in text for marker in _VISION_ERROR_MARKERS)


def has_multimodal_images(messages: List[Dict[str, Any]]) -> bool:
    for msg in messages or []:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    return True
    return False


def strip_multimodal_images(
    messages: List[Dict[str, Any]],
    fallback_note: str = "[图片线索：当前模型不支持视觉识别，已自动降级为纯文本模式]",
) -> List[Dict[str, Any]]:
    """Convert any multimodal content list with image_url parts into plain text strings."""
    cleaned: List[Dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            cleaned.append(msg)
            continue
        new_msg = copy.deepcopy(msg)
        text_parts: List[str] = []
        saw_image = False
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype == "text":
                text = str(part.get("text") or "").strip()
                if text:
                    text_parts.append(text)
            elif ptype == "image_url":
                saw_image = True
        if saw_image:
            text_parts.append(fallback_note)
        new_msg["content"] = "\n".join(text_parts) if text_parts else fallback_note
        cleaned.append(new_msg)
    return cleaned


def encode_image_data_url(path: str, max_edge: int = _MAX_IMAGE_EDGE) -> str:
    """Read and compact a whitelisted local image file into a base64 data URL."""
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"图片文件不存在：{path}")
    with Image.open(path) as source:
        source.seek(0)
        image = ImageOps.exif_transpose(source)
        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            image = image.convert("RGBA")
            fmt = "PNG"
            mime = "image/png"
            save_kwargs: Dict[str, Any] = {"optimize": True}
        else:
            image = image.convert("RGB")
            fmt = "JPEG"
            mime = "image/jpeg"
            save_kwargs = {"quality": 82, "optimize": True}
        buf = io.BytesIO()
        image.save(buf, format=fmt, **save_kwargs)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_image_inspection_message(
    act: int,
    image_name: str,
    data_url: str,
    *,
    owner_label: str = "",
) -> Dict[str, Any]:
    """Build a multimodal user message carrying one inspected clue image."""
    prefix = f"{owner_label} " if owner_label else ""
    return {
        "role": "user",
        "content": [
            {
                "type": "text",
                "text": (
                    f"[图片线索查看] {prefix}第 {act} 章图片「{image_name}」如下，"
                    "请结合当前剧情仔细观察画面细节与文字信息。"
                ),
            },
            {
                "type": "image_url",
                "image_url": {"url": data_url},
            },
        ],
    }
