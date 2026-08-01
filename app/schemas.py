"""Pydantic 接入/输出模型与校验。

对外时间字段统一使用带时区 RFC 3339 字符串；解析后立即转 UTC。
数值单位在此层完成标准化（降雨 → mm，水位 → m）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .enums import ImpactCategory, ImpactStatus, Quality, SourceType, Unit
from .timeutil import parse_rfc3339, to_rfc3339

RegionCode = Annotated[str, Field(min_length=1, max_length=32)]


def _rfc3339_validator(value: Any) -> datetime:
    if isinstance(value, str):
        return parse_rfc3339(value)
    if isinstance(value, datetime):
        # 直接传 datetime 也要求带时区（naive 会被 ensure_aware 拒绝）。
        from .timeutil import ensure_aware

        return ensure_aware(value)
    raise TypeError("时间字段必须是 RFC 3339 字符串或带时区 datetime")


class ObservationIn(BaseModel):
    """单条证据接入负载（标准化前的原始上报）。"""

    model_config = ConfigDict(extra="forbid")

    source_type: SourceType
    region_code: RegionCode
    occurred_at: datetime
    received_at: datetime
    quality: Quality
    # 缺测时必须显式 value=None；数值 0 是合法读数，二者不可混用。
    value: float | None = None
    unit: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    # 修正链：指向被修正的原始 observation_id（可选）。
    corrects_observation_id: uuid.UUID | None = None
    # 业务外部编号（可选），如 rain-20260731-001。
    external_id: str | None = Field(default=None, max_length=64)

    _v_occurred = field_validator("occurred_at", mode="before")(_rfc3339_validator)
    _v_received = field_validator("received_at", mode="before")(_rfc3339_validator)

    @model_validator(mode="after")
    def _check_missing_semantics(self) -> "ObservationIn":
        if self.quality is Quality.MISSING and self.value is not None:
            raise ValueError("quality=missing 时 value 必须为 null（缺测不得等同数值）")
        if self.quality is not Quality.MISSING and self.value is None:
            raise ValueError("非缺测记录必须提供 value（缺测请显式使用 quality=missing）")
        return self


class ObservationOut(BaseModel):
    """标准化后的观测输出。"""

    model_config = ConfigDict(from_attributes=True)

    observation_id: uuid.UUID
    source_type: SourceType
    region_code: str
    occurred_at: datetime
    received_at: datetime
    quality: Quality
    value: float | None
    unit: Unit
    raw_value: float | None
    raw_unit: str | None
    attributes: dict[str, Any]
    corrects_observation_id: uuid.UUID | None
    external_id: str | None

    @field_validator("occurred_at", "received_at", mode="plain")
    @classmethod
    def _ser_time(cls, v: datetime) -> datetime:  # 校验保持 datetime，序列化见下
        return v

    def model_dump_json_ready(self) -> dict[str, Any]:
        data = self.model_dump()
        data["occurred_at"] = to_rfc3339(self.occurred_at)
        data["received_at"] = to_rfc3339(self.received_at)
        return data


class BatchIngestIn(BaseModel):
    """批量接入：整批原子提交，中途失败不留半套结果。"""

    model_config = ConfigDict(extra="forbid")

    observations: list[ObservationIn] = Field(min_length=1)


class CorrectionIn(BaseModel):
    """提交一条修正记录。

    * ``predecessor_external_id`` 指定被修正的原始记录（业务编号）。
    * ``expected_predecessor_external_id`` 为「预期有效前驱」：必须与该前驱当前
      的有效链头一致（乐观并发）。并发竞争时，只有一个修正能成为有效链头，
      另一个返回稳定的 ``correction_conflict``。
    * ``correction`` 是修正后的新观测负载（append-only，不覆盖原记录）。
    """

    model_config = ConfigDict(extra="forbid")

    predecessor_external_id: str = Field(min_length=1, max_length=64)
    # 预期有效前驱：省略表示“期望前驱尚未被任何修正取代”。
    expected_predecessor_external_id: str | None = Field(default=None, max_length=64)
    correction: ObservationIn


class EvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    observation_id: uuid.UUID
    role: str
    note: str


class ExplanationStep(BaseModel):
    step: int
    kind: str
    detail: str


class ImpactEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_key: str
    version: int
    status: ImpactStatus
    category: ImpactCategory
    region_code: str
    window_start: datetime
    window_end: datetime
    summary: dict[str, Any]
    explanation: list[dict[str, Any]]
    content_hash: str

    def to_json_ready(self, evidence: list[dict[str, Any]]) -> dict[str, Any]:
        data = self.model_dump()
        data["window_start"] = to_rfc3339(self.window_start)
        data["window_end"] = to_rfc3339(self.window_end)
        data["evidence"] = evidence
        return data
