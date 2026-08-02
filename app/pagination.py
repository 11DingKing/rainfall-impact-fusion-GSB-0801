from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from pydantic import BaseModel

_CURSOR_VERSION = 1


class InvalidCursor(ValueError):
    pass


def encode_cursor(payload: dict[str, Any]) -> str:
    body = {"v": _CURSOR_VERSION, **payload}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    try:
        padding = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + padding)
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise InvalidCursor(f"malformed cursor: {exc}") from exc
    if not isinstance(data, dict) or data.get("v") != _CURSOR_VERSION:
        raise InvalidCursor("cursor version mismatch")
    return data


def filter_fingerprint(filters: dict[str, Any]) -> str:
    canonical = json.dumps(filters, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]


class Page(BaseModel):
    items: list[Any]
    next_cursor: str | None = None
    page_size: int
    has_more: bool


def keyset_page(
    items: list[Any],
    cursor_payload: dict[str, Any],
    page_size: int,
    cursor_builder,
) -> tuple[list[Any], str | None]:
    if len(items) <= page_size:
        return items, None
    page = items[:page_size]
    last = page[-1]
    nxt = encode_cursor(cursor_builder(last, cursor_payload))
    return page, nxt
