"""测试用证据构造助手。"""

from __future__ import annotations

from typing import Any

from app.enums import Quality, SourceType
from app.schemas import ObservationIn


def rain(region: str, occurred: str, received: str, value: float | None,
         quality: Quality = Quality.VERIFIED, unit: str = "mm",
         **attrs: Any) -> ObservationIn:
    return ObservationIn(
        source_type=SourceType.RAINFALL, region_code=region,
        occurred_at=occurred, received_at=received,
        quality=quality, value=value, unit=unit, attributes=attrs,
    )


def water(region: str, occurred: str, received: str, value: float | None,
          quality: Quality = Quality.PROVISIONAL, unit: str = "m",
          **attrs: Any) -> ObservationIn:
    return ObservationIn(
        source_type=SourceType.WATER_LEVEL, region_code=region,
        occurred_at=occurred, received_at=received,
        quality=quality, value=value, unit=unit, attributes=attrs,
    )


def report(region: str, occurred: str, received: str, value: float = 1,
           quality: Quality = Quality.PROVISIONAL, **attrs: Any) -> ObservationIn:
    return ObservationIn(
        source_type=SourceType.FIELD_REPORT, region_code=region,
        occurred_at=occurred, received_at=received,
        quality=quality, value=value, unit=None, attributes=attrs,
    )


def hazard(region: str, occurred: str, received: str, value: float = 1,
           quality: Quality = Quality.PROVISIONAL, **attrs: Any) -> ObservationIn:
    return ObservationIn(
        source_type=SourceType.HAZARD_POINT, region_code=region,
        occurred_at=occurred, received_at=received,
        quality=quality, value=value, unit=None, attributes=attrs,
    )
