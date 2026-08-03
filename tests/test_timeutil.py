"""时间处理测试：禁止 naive datetime，RFC3339 解析/序列化、UTC 归一。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.timeutil import (
    NaiveDatetimeError,
    ensure_aware,
    parse_rfc3339,
    to_rfc3339,
)


def test_reject_naive_datetime():
    with pytest.raises(NaiveDatetimeError):
        ensure_aware(datetime(2026, 8, 1, 8, 0, 0))


def test_reject_naive_rfc3339_string():
    with pytest.raises(ValueError):
        parse_rfc3339("2026-08-01T08:00:00")  # 无时区偏移


def test_parse_z_suffix_is_utc():
    dt = parse_rfc3339("2026-08-01T08:00:00Z")
    assert dt.tzinfo == timezone.utc
    assert dt.hour == 8


def test_offset_normalized_to_utc():
    dt = parse_rfc3339("2026-08-01T08:00:00+08:00")
    assert dt.tzinfo == timezone.utc
    assert dt.hour == 0  # 08:00+08 == 00:00Z


def test_roundtrip_serialization():
    dt = parse_rfc3339("2026-08-01T08:00:00+08:00")
    text = to_rfc3339(dt)
    assert text.endswith("Z")
    assert parse_rfc3339(text) == dt


def test_ensure_aware_converts_non_utc_offset():
    tz = timezone(timedelta(hours=9))
    dt = datetime(2026, 8, 1, 9, 0, 0, tzinfo=tz)
    out = ensure_aware(dt)
    assert out.tzinfo == timezone.utc
    assert out.hour == 0
