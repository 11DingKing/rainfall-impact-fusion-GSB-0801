"""标准化规则：时区、单位、质量降级。

- 时间：输入必须为带时区的 RFC 3339，统一换算为 UTC；无时区 datetime 一律拒绝。
- 单位：降雨量统一毫米(mm)，水位统一米(m)；换算用十进制并量化到 0.001。
- 缺测：value=None 表示缺测，与数值 0 严格区分，禁止互相替代。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from .models import QUALITY_RANK

QUANT = Decimal("0.001")

# 数值类证据：单位换算因子 -> 标准单位
NUMERIC_UNITS: dict[str, tuple[dict[str, Decimal], str]] = {
    "rainfall": ({"mm": Decimal("1"), "cm": Decimal("10"), "m": Decimal("1000")}, "mm"),
    "water_level": ({"m": Decimal("1"), "cm": Decimal("0.01"), "mm": Decimal("0.001")}, "m"),
}
# 文本类证据：不携带数值
TEXT_SOURCES = ("field_report", "hazard_point")


class ValidationError(ValueError):
    """业务校验失败（路由层映射为 HTTP 422）。"""


def require_aware(dt: datetime, field: str) -> datetime:
    """校验带时区并换算为 UTC。"""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValidationError(f"{field} 必须是带时区的 RFC 3339 时间，禁止无时区 datetime")
    return dt.astimezone(timezone.utc)


def standardize_value(
    source_type: str, value: Decimal | None, unit: str
) -> tuple[Decimal | None, str]:
    """单位标准化。返回 (标准值, 标准单位)。None 原样保留（缺测≠0）。"""
    if source_type in TEXT_SOURCES:
        if value is not None:
            raise ValidationError(f"{source_type} 为文本类证据，value 必须为 null")
        if unit != "text":
            raise ValidationError(f"{source_type} 的 unit 必须为 'text'")
        return None, "text"
    if source_type not in NUMERIC_UNITS:
        raise ValidationError(f"未知 source_type: {source_type!r}")
    factors, canonical = NUMERIC_UNITS[source_type]
    if unit not in factors:
        raise ValidationError(
            f"{source_type} 不支持单位 {unit!r}，允许：{sorted(factors)}"
        )
    if value is None:
        return None, canonical
    converted = (Decimal(str(value)) * factors[unit]).quantize(QUANT)
    return converted, canonical


def degrade_quality(
    source_type: str,
    declared: str,
    value: Decimal | None,
    occurred_at: datetime,
    received_at: datetime,
) -> tuple[str, list[str]]:
    """质量降级规则（确定性）。返回 (最终质量, 降级说明)。"""
    quality = declared
    notes: list[str] = []
    numeric = source_type in NUMERIC_UNITS
    if numeric and value is None and quality != "missing":
        quality = "missing"
        notes.append("数值为 null（缺测），质量等级降为 missing；null 与数值 0 严格区分")
    if numeric and value is not None and declared == "missing":
        quality = "suspect"
        notes.append("声明 missing 但携带数值，质量等级调整为 suspect")
    if occurred_at > received_at and QUALITY_RANK[quality] > QUALITY_RANK["suspect"]:
        quality = "suspect"
        notes.append("occurred_at 晚于 received_at，质量等级降为 suspect")
    return quality, notes
