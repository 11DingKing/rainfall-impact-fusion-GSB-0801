from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.enums import QualityGrade, SourceType
from app.standardizer import ValidationError, standardize

CST = timezone(timedelta(hours=8))
UTC = timezone.utc


def _base():
    return {
        "observation_id": "obs-1",
        "region_code": "350200",
        "station_id": "S1",
        "occurred_at": datetime(2026, 8, 1, 9, 0, tzinfo=CST),
        "received_at": datetime(2026, 8, 1, 9, 5, tzinfo=CST),
        "quality": "verified",
        "value": 42.5,
        "unit": "mm",
    }


def test_rainfall_verified_to_utc_mm():
    out = standardize(SourceType.RAINFALL, _base())
    assert out["value"] == 42.5
    assert out["unit"] == "mm"
    assert out["quality"] is QualityGrade.VERIFIED
    assert out["occurred_at"].tzinfo is UTC
    assert out["occurred_at"] == datetime(2026, 8, 1, 1, 0, tzinfo=UTC)


def test_missing_rainfall_preserves_null_not_zero():
    payload = _base()
    payload.update({"quality": "missing", "value": None, "observation_id": "obs-missing"})
    out = standardize(SourceType.RAINFALL, payload)
    assert out["value"] is None
    assert out["quality"] is QualityGrade.MISSING


def test_zero_rainfall_is_numeric_zero_not_missing():
    payload = _base()
    payload.update({"value": 0, "quality": "verified", "observation_id": "obs-zero"})
    out = standardize(SourceType.RAINFALL, payload)
    assert out["value"] == 0.0
    assert out["value"] is not None


def test_water_level_cm_converted_to_m():
    payload = _base()
    payload.update(
        {
            "source_type": "water_level",
            "value": 586,
            "unit": "cm",
            "observation_id": "wl-1",
        }
    )
    out = standardize(SourceType.WATER_LEVEL, payload)
    assert out["value"] == pytest.approx(5.86)
    assert out["unit"] == "m"


def test_naive_datetime_rejected():
    payload = _base()
    payload["occurred_at"] = datetime(2026, 8, 1, 9, 0)
    with pytest.raises(ValidationError):
        standardize(SourceType.RAINFALL, payload)


def test_received_before_occurred_rejected():
    payload = _base()
    payload["received_at"] = datetime(2026, 8, 1, 8, 0, tzinfo=CST)
    with pytest.raises(ValidationError):
        standardize(SourceType.RAINFALL, payload)


def test_correction_preserves_declared_quality():
    payload = _base()
    payload.update(
        {
            "observation_id": "obs-corr",
            "corrects_observation_id": "obs-1",
            "quality": "provisional",
            "value": 45.0,
        }
    )
    out = standardize(SourceType.RAINFALL, payload)
    assert out["quality"] is QualityGrade.PROVISIONAL
    assert out["is_correction"] is True


def test_correction_rejects_missing_quality():
    payload = _base()
    payload.update(
        {
            "observation_id": "obs-corr-missing",
            "corrects_observation_id": "obs-1",
            "quality": "missing",
            "value": None,
        }
    )
    with pytest.raises(ValidationError):
        standardize(SourceType.RAINFALL, payload)


def test_hazard_status_validation():
    payload = {
        "observation_id": "hz-1",
        "region_code": "350200",
        "occurred_at": datetime(2026, 8, 1, 9, 0, tzinfo=CST),
        "received_at": datetime(2026, 8, 1, 9, 5, tzinfo=CST),
        "quality": "provisional",
        "value": "invalid_status",
    }
    with pytest.raises(ValidationError):
        standardize(SourceType.HAZARD_POINT, payload)


def test_negative_rainfall_rejected():
    payload = _base()
    payload["value"] = -1.0
    with pytest.raises(ValidationError):
        standardize(SourceType.RAINFALL, payload)
