from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import Quality, SourceType
from app.schemas.common import RFC3339DateTime


class _BaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observation_id: str = Field(..., min_length=1, max_length=64)
    region_code: str = Field(..., min_length=1, max_length=16)
    occurred_at: RFC3339DateTime
    received_at: RFC3339DateTime
    quality: Quality | None = None
    corrects_observation_id: str | None = Field(
        default=None,
        description="observation_id of the record this one corrects. The original is kept.",
    )
    expected_active_observation_id: str | None = Field(
        default=None,
        description=(
            "Optimistic-concurrency predecessor: the observation_id this client "
            "believes is the current active head of the correction chain. The server "
            "rejects the correction with code 'stale_active_predecessor' if another "
            "correction has already become active. Required on /observations/correct."
        ),
    )


class RainfallInput(_BaseInput):
    source_type: Literal["rainfall"] = "rainfall"
    station_id: str = Field(..., min_length=1, max_length=64)
    rainfall: float | None = Field(
        default=None,
        description="Rainfall amount in `unit`. null means the reading is missing and is "
        "kept strictly distinct from 0.",
    )
    unit: Literal["mm", "in"] = "mm"


class WaterLevelInput(_BaseInput):
    source_type: Literal["water_level"] = "water_level"
    station_id: str = Field(..., min_length=1, max_length=64)
    level: float | None = Field(
        default=None,
        description="Water level in `unit`. null means missing, distinct from a real 0.00 m.",
    )
    unit: Literal["m", "cm"] = "m"


class FieldReportInput(_BaseInput):
    source_type: Literal["field_report"] = "field_report"
    report_type: str = Field(..., min_length=1, max_length=64)
    location: str | None = Field(default=None, max_length=256)
    description: str | None = Field(default=None, max_length=2000)
    severity: str = Field(default="info", max_length=32)


class HazardPointInput(_BaseInput):
    source_type: Literal["hazard_point"] = "hazard_point"
    point_id: str = Field(..., min_length=1, max_length=64)
    hazard_type: str = Field(..., min_length=1, max_length=64)
    status: str = Field(default="concern", max_length=32)
    description: str | None = Field(default=None, max_length=2000)


ObservationInput = Annotated[
    RainfallInput | WaterLevelInput | FieldReportInput | HazardPointInput,
    Field(discriminator="source_type"),
]


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: str | None = Field(default=None, max_length=64)
    items: list[ObservationInput] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> IngestRequest:
        ids = [item.observation_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("observation_id must be unique within a batch")
        return self


class ObservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    observation_id: str
    source_type: SourceType
    region_code: str
    occurred_at: RFC3339DateTime
    received_at: RFC3339DateTime
    quality: Quality
    value: float | None
    unit: str
    original_payload: dict
    corrects_observation_id: str | None = None
    batch_id: str
    created_at: RFC3339DateTime


class IngestResult(BaseModel):
    batch_id: str
    accepted: int
    duplicates: int
    corrected: int
    event_keys: list[str]


class ObservationPage(BaseModel):
    items: list[ObservationOut]
    next_cursor: str | None = None


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    corrects_observation_id: str
    expected_active_observation_id: str = Field(
        ...,
        min_length=1,
        description=(
            "The observation_id the client currently sees as the active head of "
            "the chain. The server rejects the request with 409 "
            "'stale_active_predecessor' if it no longer matches."
        ),
    )
    item: ObservationInput

    @field_validator("item")
    @classmethod
    def _no_nested_correction(cls, v: ObservationInput) -> ObservationInput:
        if v.corrects_observation_id is not None:
            raise ValueError(
                "Use the top-level corrects_observation_id; nested correction is not allowed."
            )
        return v
