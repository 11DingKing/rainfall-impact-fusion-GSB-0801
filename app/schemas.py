from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.enums import QualityGrade, SourceType


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware (RFC 3339, e.g. 2026-08-01T10:00:00+08:00)")
    return value.astimezone(timezone.utc)


class StrictUTCModel(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    @field_validator("occurred_at", "received_at", check_fields=False)
    @classmethod
    def _validate_tz(cls, v: datetime) -> datetime:
        return _ensure_utc(v)


class RainfallIngest(StrictUTCModel):
    observation_id: str = Field(min_length=1, max_length=128)
    region_code: str = Field(min_length=1, max_length=32)
    station_id: str | None = Field(default=None, max_length=128)
    occurred_at: datetime
    received_at: datetime
    quality: QualityGrade
    value: float | None = None
    unit: str | None = None
    raw_value: Any | None = None
    raw_unit: str | None = None
    corrects_observation_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class WaterLevelIngest(StrictUTCModel):
    observation_id: str = Field(min_length=1, max_length=128)
    region_code: str = Field(min_length=1, max_length=32)
    station_id: str | None = Field(default=None, max_length=128)
    occurred_at: datetime
    received_at: datetime
    quality: QualityGrade
    value: float | None = None
    unit: str | None = None
    raw_value: Any | None = None
    raw_unit: str | None = None
    corrects_observation_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class FieldReportIngest(StrictUTCModel):
    observation_id: str = Field(min_length=1, max_length=128)
    region_code: str = Field(min_length=1, max_length=32)
    reporter: str | None = Field(default=None, max_length=128)
    occurred_at: datetime
    received_at: datetime
    quality: QualityGrade = QualityGrade.PROVISIONAL
    value: str
    severity: str | None = None
    location: str | None = None
    corrects_observation_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class HazardPointIngest(StrictUTCModel):
    observation_id: str = Field(min_length=1, max_length=128)
    region_code: str = Field(min_length=1, max_length=32)
    point_id: str | None = Field(default=None, max_length=128)
    occurred_at: datetime
    received_at: datetime
    quality: QualityGrade = QualityGrade.PROVISIONAL
    value: str = "watch"
    corrects_observation_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class ObservationOut(BaseModel):
    observation_id: str
    source_type: str
    region_code: str
    station_id: str | None
    occurred_at: datetime
    received_at: datetime
    quality: str
    value: Any
    unit: str
    is_duplicate: bool
    is_correction: bool
    corrects_observation_id: str | None
    succeeded_by_observation_id: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class EventEvidenceOut(BaseModel):
    observation_id: str
    source_type: str
    occurred_at: datetime
    quality: str
    role: str

    model_config = ConfigDict(from_attributes=True)


class ImpactEventOut(BaseModel):
    event_key: str
    version: int
    region_code: str
    started_at: datetime
    ended_at: datetime
    generated_at: datetime
    is_active: bool
    evidence_count: int
    dominant_quality: str
    summary: dict[str, Any]
    explanation_chain: list[dict[str, Any]]
    evidences: list[EventEvidenceOut] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class IngestResultItem(BaseModel):
    observation_id: str
    accepted: bool
    duplicate: bool = False
    correction: bool = False
    quality: str
    value: Any
    unit: str
    error: str | None = None


class IngestResponse(BaseModel):
    batch_id: str
    status: str
    total: int
    succeeded: int
    failed: int
    results: list[IngestResultItem]


class CorrectionRequest(StrictUTCModel):
    observation_id: str = Field(min_length=1, max_length=128)
    source_type: SourceType
    corrects_observation_id: str = Field(min_length=1, max_length=128)
    expected_predecessor_id: str = Field(
        min_length=1,
        max_length=128,
        description="Caller believes this observation is currently the valid chain head.",
    )
    region_code: str = Field(min_length=1, max_length=32)
    station_id: str | None = Field(default=None, max_length=128)
    occurred_at: datetime
    received_at: datetime
    quality: QualityGrade
    value: float | None = None
    unit: str | None = None
    raw_value: Any | None = None
    raw_unit: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class CorrectionResult(BaseModel):
    observation_id: str
    corrects_observation_id: str
    previous_head_observation_id: str
    quality: str
    value: Any
    unit: str
    explanation: list[str] = Field(default_factory=list)


class ConflictError(BaseModel):
    error_code: str
    message: str
    current_head_observation_id: str
    attempted_predecessor_id: str


class ObservationPage(BaseModel):
    items: list[ObservationOut]
    next_cursor: str | None = None
    has_more: bool
    page_size: int


class ImpactEventPage(BaseModel):
    items: list[ImpactEventOut]
    next_cursor: str | None = None
    has_more: bool
    page_size: int
