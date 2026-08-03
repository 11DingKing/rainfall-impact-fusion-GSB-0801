"""Portable SQLAlchemy types.

`UTCDateTime` guarantees that *every* datetime persisted or read back is
timezone-aware and normalized to UTC.  On PostgreSQL it is backed by
``TIMESTAMP WITH TIME ZONE``; on SQLite it is stored as an RFC 3339 string so
the offset is never silently lost.  Naive datetimes are rejected outright --
the domain forbids them.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, String, TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(40))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: datetime | None, dialect: Any) -> Any:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(
                "Naive datetime is forbidden; all timestamps must carry an explicit timezone."
            )
        value_utc = value.astimezone(UTC)
        if dialect.name == "sqlite":
            return value_utc.isoformat()
        return value_utc

    def process_result_value(self, value: Any, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value.astimezone(UTC)
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC)
        raise TypeError(f"Unexpected value for UTCDateTime: {value!r}")
