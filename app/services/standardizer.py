from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.models.enums import CANONICAL_UNITS, Quality, SourceType
from app.schemas.observation import (
    FieldReportInput,
    HazardPointInput,
    ObservationInput,
    RainfallInput,
    WaterLevelInput,
)
from app.services.quality import resolve_quality

_MM_PER_INCH = 25.4
_M_PER_CM = 0.01


@dataclass(frozen=True, slots=True)
class StandardizedRecord:
    observation_id: str
    source_type: SourceType
    region_code: str
    occurred_at: datetime
    received_at: datetime
    quality: Quality
    value: float | None
    unit: str
    original_payload: dict
    corrects_observation_id: str | None
    expected_active_observation_id: str | None


def _standardize_rainfall(item: RainfallInput) -> tuple[float | None, str, bool, dict]:
    payload = {
        "station_id": item.station_id,
        "rainfall": item.rainfall,
        "source_unit": item.unit,
    }
    if item.rainfall is None:
        return None, CANONICAL_UNITS[SourceType.RAINFALL], False, payload
    if item.unit == "in":
        return (
            round(item.rainfall * _MM_PER_INCH, 4),
            CANONICAL_UNITS[SourceType.RAINFALL],
            True,
            payload,
        )
    return float(item.rainfall), CANONICAL_UNITS[SourceType.RAINFALL], False, payload


def _standardize_water_level(item: WaterLevelInput) -> tuple[float | None, str, bool, dict]:
    payload = {
        "station_id": item.station_id,
        "level": item.level,
        "source_unit": item.unit,
    }
    if item.level is None:
        return None, CANONICAL_UNITS[SourceType.WATER_LEVEL], False, payload
    if item.unit == "cm":
        return (
            round(item.level * _M_PER_CM, 4),
            CANONICAL_UNITS[SourceType.WATER_LEVEL],
            True,
            payload,
        )
    return float(item.level), CANONICAL_UNITS[SourceType.WATER_LEVEL], False, payload


def _standardize_field_report(item: FieldReportInput) -> tuple[float | None, str, bool, dict]:
    payload = {
        "report_type": item.report_type,
        "location": item.location,
        "description": item.description,
        "severity": item.severity,
    }
    return 1.0, CANONICAL_UNITS[SourceType.FIELD_REPORT], False, payload


def _standardize_hazard_point(item: HazardPointInput) -> tuple[float | None, str, bool, dict]:
    payload = {
        "point_id": item.point_id,
        "hazard_type": item.hazard_type,
        "status": item.status,
        "description": item.description,
    }
    return 1.0, CANONICAL_UNITS[SourceType.HAZARD_POINT], False, payload


def standardize(item: ObservationInput) -> StandardizedRecord:
    """Convert any source input into the canonical observation shape.

    * Timestamps are already parsed as timezone-aware UTC by Pydantic.
    * Units are normalized to mm / m / report / hazard.
    * Quality rules are applied and null vs 0 is preserved distinctly.
    """
    if item.source_type == "rainfall":
        value, unit, converted, payload = _standardize_rainfall(item)
        source_type = SourceType.RAINFALL
    elif item.source_type == "water_level":
        value, unit, converted, payload = _standardize_water_level(item)
        source_type = SourceType.WATER_LEVEL
    elif item.source_type == "field_report":
        value, unit, converted, payload = _standardize_field_report(item)
        source_type = SourceType.FIELD_REPORT
    elif item.source_type == "hazard_point":
        value, unit, converted, payload = _standardize_hazard_point(item)
        source_type = SourceType.HAZARD_POINT
    else:  # pragma: no cover - discriminated union prevents this
        raise ValueError(f"Unsupported source_type: {item.source_type}")

    quality = resolve_quality(
        source_type, item.quality, value, unit_converted=converted
    )

    return StandardizedRecord(
        observation_id=item.observation_id,
        source_type=source_type,
        region_code=item.region_code,
        occurred_at=item.occurred_at,
        received_at=item.received_at,
        quality=quality,
        value=value,
        unit=unit,
        original_payload=payload,
        corrects_observation_id=item.corrects_observation_id,
        expected_active_observation_id=item.expected_active_observation_id,
    )
