"""Home A2A payloads in A2A v1.0 Parts: one DataPart whose `data.type` names the message.

A DataPart travels as a protobuf Struct, which has only doubles: 42 arrives as 42.0. `plain()`
turns whole-number floats back into ints so that request ids, sequences and small-integer fields
compare and print as the sender wrote them.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Sequence
from typing import Any

from a2a.helpers.proto_helpers import get_data_parts, get_text_parts, new_data_part
from a2a.types.a2a_pb2 import Part

MEDIA_TYPE = "application/json"
_EXACT = 2**53


def plain(value: Any) -> Any:
    """Copy of a decoded DataPart value with whole-number floats as ints (42.0 -> 42)."""
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value) if abs(value) <= _EXACT else value
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def data_part(data: dict[str, Any]) -> Part:
    return new_data_part(data, media_type=MEDIA_TYPE)


def first_data(parts: Sequence[Part]) -> dict[str, Any] | None:
    """The first DataPart that is a JSON object, ints restored; None if there is none."""
    for data in get_data_parts(parts):
        if isinstance(data, dict):
            return plain(data)
    return None


def first_text(parts: Sequence[Part]) -> str | None:
    texts = get_text_parts(parts)
    return texts[0] if texts else None


PHOTO_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
PHOTO_MAX = 3_000_000  # bytes of one photo
PHOTOS_MAX = 3


def audience_of(message: Any) -> str | None:
    """The Hub's chat message `metadata.audience`: "home" when the answer goes to LG Home Agent,
    which tells the person (such an answer carries no record); otherwise the person reads it."""
    try:
        value = message.metadata.fields.get("audience")
    except AttributeError:
        return None
    return "home" if value is not None and value.string_value == "home" else None


def photos_of(parts: Sequence[Part]) -> list[str]:
    """The photos the person sent with their words (A2A file parts: raw bytes and an image
    mediaType), as data: URLs for the LLM; at most PHOTOS_MAX, each at most PHOTO_MAX bytes."""
    found = []
    for part in parts:
        if part.WhichOneof("content") != "raw" or part.media_type not in PHOTO_TYPES:
            continue
        if 0 < len(part.raw) <= PHOTO_MAX:
            data = base64.b64encode(part.raw).decode()
            found.append(f"data:{part.media_type};base64,{data}")
    return found[:PHOTOS_MAX]
