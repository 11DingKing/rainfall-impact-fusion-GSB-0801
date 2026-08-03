"""标准化与质量降级规则单元测试。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.normalize import (
    ValidationError,
    degrade_quality,
    require_aware,
    standardize_value,
)

UTC = timezone.utc
CST = timezone(timedelta(hours=8))


def test_require_aware_converts_to_utc():
    dt = datetime(2026, 8, 1, 0, 30, tzinfo=CST)
    assert require_aware(dt, "occurred_at") == datetime(2026, 7, 31, 16, 30, tzinfo=UTC)


def test_require_aware_rejects_naive():
    with pytest.raises(ValidationError):
        require_aware(datetime(2026, 8, 1, 0, 30), "occurred_at")


def test_rainfall_cm_converted_to_mm():
    value, unit = standardize_value("rainfall", Decimal("4.25"), "cm")
    assert value == Decimal("42.500")
    assert unit == "mm"


def test_water_level_cm_converted_to_m():
    value, unit = standardize_value("water_level", Decimal("586"), "cm")
    assert value == Decimal("5.860")
    assert unit == "m"


def test_none_value_stays_none_not_zero():
    value, unit = standardize_value("rainfall", None, "mm")
    assert value is None
    assert unit == "mm"


def test_zero_value_stays_zero():
    value, _ = standardize_value("rainfall", Decimal("0"), "mm")
    assert value == Decimal("0.000")
    assert value is not None


def test_unknown_unit_rejected():
    with pytest.raises(ValidationError):
        standardize_value("rainfall", Decimal("1"), "inch")


def test_text_source_rules():
    assert standardize_value("field_report", None, "text") == (None, "text")
    with pytest.raises(ValidationError):
        standardize_value("field_report", Decimal("1"), "text")
    with pytest.raises(ValidationError):
        standardize_value("hazard_point", None, "m")


T0 = datetime(2026, 7, 31, 12, 0, tzinfo=UTC)
T1 = datetime(2026, 7, 31, 12, 5, tzinfo=UTC)


@pytest.mark.parametrize(
    "source,declared,value,occurred,received,expected",
    [
        # R1：数值类 value 为 null -> missing
        ("rainfall", "verified", None, T0, T1, "missing"),
        ("rainfall", "provisional", None, T0, T1, "missing"),
        ("rainfall", "missing", None, T0, T1, "missing"),
        # 数值 0 不是缺测，不触发 R1
        ("rainfall", "verified", Decimal("0"), T0, T1, "verified"),
        ("rainfall", "provisional", Decimal("0.000"), T0, T1, "provisional"),
        # R2：声明 missing 却带数值 -> suspect
        ("rainfall", "missing", Decimal("3.5"), T0, T1, "suspect"),
        # R3：发生时间晚于接收时间 -> 至多 suspect
        ("water_level", "verified", Decimal("5.86"), T1, T0, "suspect"),
        ("water_level", "missing", None, T1, T0, "missing"),  # 不反向升级
        # 文本类证据：value 恒为 null，不触发 R1
        ("field_report", "provisional", None, T0, T1, "provisional"),
        ("hazard_point", "verified", None, T0, T1, "verified"),
    ],
)
def test_degrade_quality_matrix(source, declared, value, occurred, received, expected):
    quality, _ = degrade_quality(source, declared, value, occurred, received)
    assert quality == expected


def test_degrade_notes_explain():
    _, notes = degrade_quality("rainfall", "verified", None, T0, T1)
    assert any("null" in n for n in notes)
