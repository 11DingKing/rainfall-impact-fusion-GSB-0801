from __future__ import annotations

from datetime import UTC

from app.models.enums import Quality, SourceType
from app.schemas.observation import (
    FieldReportInput,
    HazardPointInput,
    RainfallInput,
    WaterLevelInput,
)
from app.services.standardizer import standardize


def test_rainfall_mm_verified_preserved():
    rec = standardize(
        RainfallInput(
            observation_id="r1",
            region_code="330106",
            occurred_at="2026-07-15T08:00:00+08:00",
            received_at="2026-07-15T08:05:00+08:00",
            station_id="S1",
            rainfall=42.5,
            unit="mm",
            quality="verified",
        )
    )
    assert rec.source_type is SourceType.RAINFALL
    assert rec.value == 42.5
    assert rec.unit == "mm"
    assert rec.quality is Quality.VERIFIED
    assert rec.occurred_at.tzinfo == UTC
    assert rec.occurred_at.hour == 0


def test_rainfall_missing_value_is_none_not_zero():
    rec = standardize(
        RainfallInput(
            observation_id="r2",
            region_code="330106",
            occurred_at="2026-07-15T09:00:00+08:00",
            received_at="2026-07-15T09:05:00+08:00",
            station_id="S1",
            rainfall=None,
            unit="mm",
            quality="missing",
        )
    )
    assert rec.value is None
    assert rec.quality is Quality.MISSING


def test_zero_rainfall_is_not_missing():
    rec = standardize(
        RainfallInput(
            observation_id="r3",
            region_code="330106",
            occurred_at="2026-07-15T09:00:00+08:00",
            received_at="2026-07-15T09:05:00+08:00",
            station_id="S1",
            rainfall=0.0,
            unit="mm",
            quality="verified",
        )
    )
    assert rec.value == 0.0
    assert rec.quality is Quality.VERIFIED


def test_rainfall_inches_converted_to_mm():
    rec = standardize(
        RainfallInput(
            observation_id="r4",
            region_code="330106",
            occurred_at="2026-07-15T08:00:00+08:00",
            received_at="2026-07-15T08:05:00+08:00",
            station_id="S1",
            rainfall=1.0,
            unit="in",
            quality="verified",
        )
    )
    assert rec.unit == "mm"
    assert rec.value == 25.4


def test_water_level_cm_converted_to_m():
    rec = standardize(
        WaterLevelInput(
            observation_id="w1",
            region_code="330106",
            occurred_at="2026-07-15T10:30:00+08:00",
            received_at="2026-07-15T10:32:00+08:00",
            station_id="R1",
            level=586.0,
            unit="cm",
            quality="provisional",
        )
    )
    assert rec.unit == "m"
    assert rec.value == 5.86


def test_water_level_missing_is_none():
    rec = standardize(
        WaterLevelInput(
            observation_id="w2",
            region_code="330106",
            occurred_at="2026-07-15T10:30:00+08:00",
            received_at="2026-07-15T10:32:00+08:00",
            station_id="R1",
            level=None,
            unit="m",
            quality="missing",
        )
    )
    assert rec.value is None
    assert rec.quality is Quality.MISSING


def test_field_report_standardized():
    rec = standardize(
        FieldReportInput(
            observation_id="f1",
            region_code="330106",
            occurred_at="2026-07-15T11:00:00+08:00",
            received_at="2026-07-15T11:10:00+08:00",
            report_type="road_flooding",
            severity="warning",
        )
    )
    assert rec.source_type is SourceType.FIELD_REPORT
    assert rec.unit == "report"
    assert rec.value == 1.0
    assert rec.quality is Quality.VERIFIED
    assert rec.original_payload["report_type"] == "road_flooding"


def test_hazard_point_standardized():
    rec = standardize(
        HazardPointInput(
            observation_id="h1",
            region_code="330106",
            occurred_at="2026-07-15T11:30:00+08:00",
            received_at="2026-07-15T11:35:00+08:00",
            point_id="HZP-1",
            hazard_type="slope",
            status="concern",
        )
    )
    assert rec.source_type is SourceType.HAZARD_POINT
    assert rec.unit == "hazard"
    assert rec.value == 1.0
    assert rec.quality is Quality.PROVISIONAL


def test_timezone_converted_to_utc():
    rec = standardize(
        RainfallInput(
            observation_id="r5",
            region_code="330106",
            occurred_at="2026-07-15T07:30:00+08:00",
            received_at="2026-07-15T07:35:00+08:00",
            station_id="S1",
            rainfall=1.0,
            unit="mm",
            quality="verified",
        )
    )
    assert rec.occurred_at.isoformat() == "2026-07-14T23:30:00+00:00"
