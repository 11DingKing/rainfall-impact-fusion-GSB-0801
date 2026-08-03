"""API 输入/输出模型。

- 输入时间一律使用 AwareDatetime（带时区的 RFC 3339），无时区直接 422。
- 输出时间统一序列化为 UTC "Z" 后缀。
- Decimal 在 JSON 中序列化为字符串，保证 42.500 这类精度不漂移。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, field_serializer

SourceType = Literal["rainfall", "water_level", "field_report", "hazard_point"]
Quality = Literal["verified", "provisional", "suspect", "missing"]


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class ObservationIn(BaseModel):
    observation_id: str = Field(min_length=1, max_length=64)
    source_type: SourceType
    region_code: str = Field(min_length=1, max_length=32)
    occurred_at: AwareDatetime
    received_at: AwareDatetime
    quality: Quality
    value: Decimal | None = None
    unit: str = Field(min_length=1, max_length=16)
    corrects: str | None = Field(default=None, max_length=64)
    detail: str | None = None


class BatchIn(BaseModel):
    batch_id: str | None = Field(default=None, max_length=64)
    observations: list[ObservationIn] = Field(min_length=1)


class IngestItemResult(BaseModel):
    observation_id: str
    status: Literal["created", "duplicate", "rejected"]
    quality: str
    quality_notes: list[str]
    conflict_code: str | None = None


class BatchOut(BaseModel):
    batch_id: str
    created: int
    duplicates: int
    rejected: int
    event_ids: list[str]
    results: list[IngestItemResult]


class ObservationOut(BaseModel):
    observation_id: str
    source_type: str
    region_code: str
    occurred_at: datetime
    received_at: datetime
    declared_quality: str
    quality: str
    quality_notes: list[str]
    value: Decimal | None
    unit: str
    raw_value: Decimal | None
    raw_unit: str
    detail: str | None
    corrects: str | None
    corrected_by: str | None
    correction_status: str
    conflict_code: str | None
    batch_id: str
    ingested_at: datetime

    @field_serializer("occurred_at", "received_at", "ingested_at")
    def _ser_dt(self, dt: datetime) -> str:
        return iso_z(dt)


class ObservationPage(BaseModel):
    items: list[ObservationOut]
    next_cursor: str | None


class ImpactEventOut(BaseModel):
    event_id: str
    region_code: str
    window_start: datetime
    window_end: datetime
    version: int
    member_count: int
    peak_rainfall_mm: Decimal | None
    max_water_level_m: Decimal | None
    best_quality: str
    updated_at: datetime
    explanation: dict
    members: list[str]

    @field_serializer("window_start", "window_end", "updated_at")
    def _ser_dt(self, dt: datetime) -> str:
        return iso_z(dt)


class ImpactEventDetail(ImpactEventOut):
    member_observations: list[ObservationOut]


class ImpactEventPage(BaseModel):
    items: list[ImpactEventOut]
    next_cursor: str | None
