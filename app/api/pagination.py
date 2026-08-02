from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from app.services.errors import ValidationError


def _filter_signature(filters: dict[str, Any]) -> str:
    canonical = json.dumps(filters, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def encode_cursor(position: list[Any], filters: dict[str, Any]) -> str:
    payload = {"p": position, "f": _filter_signature(filters)}
    raw = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, filters: dict[str, Any]) -> list[Any]:
    """Decode an opaque cursor and validate it is bound to these filters.

    Raises ``ValidationError`` (HTTP 422) if the cursor is malformed or was
    issued for a different filter set.  This prevents a cursor from being
    reused across queries -- which could otherwise cause duplicates or skips.
    """
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - surface any decode issue as 422
        raise ValidationError("Malformed pagination cursor.", code="invalid_cursor") from exc

    if not isinstance(payload, dict) or "p" not in payload or "f" not in payload:
        raise ValidationError("Malformed pagination cursor.", code="invalid_cursor")

    if payload["f"] != _filter_signature(filters):
        raise ValidationError(
            "Cursor was issued for a different filter set; restart pagination.",
            code="cursor_filter_mismatch",
        )
    return payload["p"]
