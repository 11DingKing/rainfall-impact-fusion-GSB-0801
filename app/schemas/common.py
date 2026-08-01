from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema


def _ensure_aware(value: object) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    else:
        raise TypeError(f"Unsupported datetime value: {value!r}")
    if dt.tzinfo is None:
        raise ValueError(
            "Naive datetime is forbidden. Provide an RFC 3339 timestamp with an explicit offset, "
            "e.g. 2026-07-15T08:00:00+08:00."
        )
    return dt.astimezone(UTC)


def _serialize_rfc3339(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Cannot serialize a naive datetime.")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


RFC3339DateTime = Annotated[
    datetime,
    BeforeValidator(_ensure_aware),
    PlainSerializer(_serialize_rfc3339, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "format": "date-time"}, mode="serialization"),
]
