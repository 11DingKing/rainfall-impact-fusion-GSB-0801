"""标准化：把四类原始上报统一到「毫米 / 米 / 无量纲」与稳定 dedup 键。

降雨量：mm 直存；cm→×10；m→×1000。
水位：m 直存；cm→÷100；mm→÷1000。
现场快报 / 隐患点：无量纲（unit=none），value 表示等级/强度或缺测。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime

from .enums import Quality, SourceType, Unit
from .schemas import ObservationIn
from .timeutil import to_rfc3339

# 每类来源的标准单位。
STANDARD_UNIT: dict[SourceType, Unit] = {
    SourceType.RAINFALL: Unit.MILLIMETRE,
    SourceType.WATER_LEVEL: Unit.METRE,
    SourceType.FIELD_REPORT: Unit.NONE,
    SourceType.HAZARD_POINT: Unit.NONE,
}

# 原始单位 → 标准单位的乘法因子。
_RAINFALL_FACTORS = {"mm": 1.0, "millimetre": 1.0, "毫米": 1.0, "cm": 10.0, "m": 1000.0}
_WATER_FACTORS = {"m": 1.0, "metre": 1.0, "米": 1.0, "cm": 0.01, "mm": 0.001}


class NormalizationError(ValueError):
    """标准化失败（单位不识别、量纲不匹配等）。"""


@dataclass(frozen=True)
class Normalized:
    source_type: SourceType
    region_code: str
    occurred_at: datetime
    received_at: datetime
    quality: Quality
    value: float | None
    unit: Unit
    raw_value: float | None
    raw_unit: str | None
    attributes: dict
    corrects_observation_id: uuid.UUID | None
    dedup_key: str


def _convert(value: float, raw_unit: str, factors: dict[str, float]) -> float:
    key = raw_unit.strip().lower()
    if key not in factors:
        raise NormalizationError(f"无法识别的单位 {raw_unit!r}")
    return value * factors[key]


def normalize(payload: ObservationIn) -> Normalized:
    """把单条接入负载标准化。缺测记录保持 value=None，绝不填 0。"""
    std_unit = STANDARD_UNIT[payload.source_type]
    raw_unit = payload.unit
    value = payload.value

    if payload.quality is Quality.MISSING:
        std_value: float | None = None  # 缺测：数值恒为 None
    elif payload.source_type is SourceType.RAINFALL:
        std_value = _convert(value, raw_unit or "mm", _RAINFALL_FACTORS)
    elif payload.source_type is SourceType.WATER_LEVEL:
        std_value = _convert(value, raw_unit or "m", _WATER_FACTORS)
    else:
        # 无量纲证据：原样保留数值（可为 0），单位置 none。
        std_value = value

    dedup_key = _dedup_key(payload)
    return Normalized(
        source_type=payload.source_type,
        region_code=payload.region_code,
        occurred_at=payload.occurred_at,
        received_at=payload.received_at,
        quality=payload.quality,
        value=std_value,
        unit=std_unit,
        raw_value=payload.value,
        raw_unit=raw_unit,
        attributes=dict(payload.attributes),
        corrects_observation_id=payload.corrects_observation_id,
        dedup_key=dedup_key,
    )


def _dedup_key(payload: ObservationIn) -> str:
    """稳定幂等键。

    同一逻辑记录（来源/地区/发生/接收/质量/数值/修正目标一致）映射到同一键，
    重复重放只落一行；但「发生时间相同、接收时间不同」→ 键不同，各自保留。
    """
    parts = [
        payload.source_type.value,
        payload.region_code,
        to_rfc3339(payload.occurred_at),
        to_rfc3339(payload.received_at),
        payload.quality.value,
        "NULL" if payload.value is None else repr(float(payload.value)),
        str(payload.corrects_observation_id or ""),
    ]
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return digest[:32]
