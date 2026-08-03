from __future__ import annotations

from app.models.enums import Quality, SourceType
from app.services.quality import downgrade, resolve_quality


def test_null_value_forces_missing_regardless_of_claimed_quality():
    assert (
        resolve_quality(SourceType.RAINFALL, Quality.VERIFIED, None, unit_converted=False)
        is Quality.MISSING
    )


def test_declared_missing_with_value_downgraded_to_estimated():
    assert (
        resolve_quality(SourceType.RAINFALL, Quality.MISSING, 0.0, unit_converted=False)
        is Quality.ESTIMATED
    )


def test_zero_value_keeps_quality():
    assert (
        resolve_quality(SourceType.WATER_LEVEL, Quality.VERIFIED, 0.0, unit_converted=False)
        is Quality.VERIFIED
    )


def test_default_quality_per_source():
    assert (
        resolve_quality(SourceType.RAINFALL, None, 1.0, unit_converted=False)
        is Quality.PROVISIONAL
    )
    assert (
        resolve_quality(SourceType.FIELD_REPORT, None, 1.0, unit_converted=False)
        is Quality.VERIFIED
    )
    assert (
        resolve_quality(SourceType.HAZARD_POINT, None, 1.0, unit_converted=False)
        is Quality.PROVISIONAL
    )


def test_unit_conversion_downgrades_one_level():
    assert (
        resolve_quality(SourceType.RAINFALL, Quality.VERIFIED, 1.0, unit_converted=True)
        is Quality.PROVISIONAL
    )
    assert (
        resolve_quality(SourceType.WATER_LEVEL, Quality.PROVISIONAL, 1.0, unit_converted=True)
        is Quality.ESTIMATED
    )


def test_downgrade_never_below_missing():
    assert downgrade(Quality.MISSING, 3) is Quality.MISSING


def test_quality_rank_ordering():
    assert Quality.VERIFIED.rank > Quality.PROVISIONAL.rank
    assert Quality.PROVISIONAL.rank > Quality.ESTIMATED.rank
    assert Quality.ESTIMATED.rank > Quality.MISSING.rank
