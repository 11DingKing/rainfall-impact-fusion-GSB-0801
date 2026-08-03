"""跨方言可移植的 SQLAlchemy 类型。

目标：同一套 ORM 模型在本地 SQLite 与生产 PostgreSQL 上行为一致。
* ``GUID``      —— PostgreSQL 用原生 ``UUID``，SQLite 用 ``CHAR(36)``。
* ``UTCDateTime`` —— PostgreSQL 用 ``TIMESTAMP WITH TIME ZONE``，SQLite 存 ISO8601
  文本；两侧读出的都是 UTC-aware datetime，naive 值一律拒绝。
* ``JSONType``  —— PostgreSQL 用 ``JSONB``，SQLite 用 ``JSON``。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CHAR, TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.types import JSON, DateTime

from .timeutil import ensure_aware, parse_rfc3339, to_rfc3339


class GUID(TypeDecorator):
    """平台无关的 UUID 类型。"""

    impl = CHAR
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, uuid.UUID):
            value = uuid.UUID(str(value))
        if dialect.name == "postgresql":
            return value
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


class UTCDateTime(TypeDecorator):
    """始终以 UTC-aware datetime 出入的时间类型；naive 值一律拒绝。"""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(DateTime(timezone=True))
        # SQLite：以 RFC3339 文本存储，避免 DBAPI 丢时区。
        return dialect.type_descriptor(_SqliteISODateTime())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return ensure_aware(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            return parse_rfc3339(value)
        return ensure_aware(value)


class _SqliteISODateTime(TypeDecorator):
    """SQLite 内部使用：把 datetime 以 RFC3339 文本落库。"""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        from sqlalchemy import String

        return dialect.type_descriptor(String(40))

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        return to_rfc3339(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, datetime):
            return ensure_aware(value)
        return parse_rfc3339(value)


class JSONType(TypeDecorator):
    """PostgreSQL 用 JSONB，其它方言退回通用 JSON。"""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())
