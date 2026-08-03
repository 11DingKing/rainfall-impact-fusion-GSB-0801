"""标准化与「缺测 vs 0」严格区分测试；单位换算。"""

from __future__ import annotations

import pytest

from app.enums import Quality, SourceType, Unit
from app.normalization import NormalizationError, normalize
from app.schemas import ObservationIn


def _rain(value, quality=Quality.VERIFIED, unit="mm"):
    return ObservationIn(
        source_type=SourceType.RAINFALL, region_code="330100",
        occurred_at="2026-08-01T08:00:00+08:00",
        received_at="2026-08-01T08:05:00+08:00",
        quality=quality, value=value, unit=unit,
    )


def test_rainfall_cm_to_mm():
    n = normalize(_rain(4.25, unit="cm"))
    assert n.value == pytest.approx(42.5)
    assert n.unit is Unit.MILLIMETRE


def test_rainfall_m_to_mm():
    n = normalize(_rain(0.0425, unit="m"))
    assert n.value == pytest.approx(42.5)


def test_water_cm_to_m():
    p = ObservationIn(
        source_type=SourceType.WATER_LEVEL, region_code="330100",
        occurred_at="2026-08-01T08:00:00+08:00",
        received_at="2026-08-01T08:05:00+08:00",
        quality=Quality.PROVISIONAL, value=586, unit="cm",
    )
    n = normalize(p)
    assert n.value == pytest.approx(5.86)
    assert n.unit is Unit.METRE


def test_zero_rainfall_is_kept_as_zero():
    """数值 0 是合法读数，必须保留为 0，不能变 None。"""
    n = normalize(_rain(0.0))
    assert n.value == 0.0
    assert n.value is not None


def test_missing_stays_null_never_zero():
    """缺测：value 恒为 None，绝不被 0 替代。"""
    n = normalize(_rain(None, quality=Quality.MISSING))
    assert n.value is None


def test_missing_with_value_rejected_at_schema():
    with pytest.raises(ValueError):
        _rain(1.0, quality=Quality.MISSING)


def test_non_missing_without_value_rejected():
    with pytest.raises(ValueError):
        _rain(None, quality=Quality.VERIFIED)


def test_unknown_unit_rejected():
    with pytest.raises(NormalizationError):
        normalize(_rain(1.0, unit="inch"))


def test_dedup_key_same_occurred_diff_received_differs():
    a = _rain(1.0)
    b = ObservationIn(
        source_type=SourceType.RAINFALL, region_code="330100",
        occurred_at="2026-08-01T08:00:00+08:00",
        received_at="2026-08-01T09:00:00+08:00",  # 不同接收时间
        quality=Quality.VERIFIED, value=1.0, unit="mm",
    )
    assert normalize(a).dedup_key != normalize(b).dedup_key


def test_dedup_key_identical_records_match():
    assert normalize(_rain(1.0)).dedup_key == normalize(_rain(1.0)).dedup_key
