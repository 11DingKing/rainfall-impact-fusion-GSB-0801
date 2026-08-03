from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.models.enums import Quality, SourceType
from app.schemas.common import RFC3339DateTime


class EvidenceItem(BaseModel):
    observation_id: str
    source_type: SourceType
    region_code: str
    occurred_at: RFC3339DateTime
    received_at: RFC3339DateTime
    quality: Quality
    quality_rank: int
    value: float | None
    unit: str
    is_active: bool
    role: str
    corrects_observation_id: str | None = None


class EventSummary(BaseModel):
    rainfall_total_mm: float | None = None
    rainfall_max_mm: float | None = None
    rainfall_count: int = 0
    water_level_max_m: float | None = None
    water_level_latest_m: float | None = None
    water_level_count: int = 0
    field_report_count: int = 0
    field_report_types: list[str] = []
    hazard_point_count: int = 0
    hazard_point_types: list[str] = []
    best_quality: Quality


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_key: str
    region_code: str
    started_at: RFC3339DateTime
    ended_at: RFC3339DateTime
    version: int
    version_hash: str
    status: str
    summary: EventSummary
    explanation: list[EvidenceItem]
    created_at: RFC3339DateTime
    updated_at: RFC3339DateTime


class EventPage(BaseModel):
    items: list[EventOut]
    next_cursor: str | None = None
