"""领域枚举。

集中定义证据来源类型、质量等级、影响事件状态与类别。
质量优先级顺序在这里唯一定义，供聚合引擎与降级规则复用。
"""

from __future__ import annotations

import enum


class SourceType(str, enum.Enum):
    """四类接入证据。"""

    RAINFALL = "rainfall"          # 雨量站
    WATER_LEVEL = "water_level"    # 河道水位
    FIELD_REPORT = "field_report"  # 现场快报
    HAZARD_POINT = "hazard_point"  # 隐患点


class Quality(str, enum.Enum):
    """观测质量等级。

    ``MISSING`` 表示缺测——它与数值 0 有本质区别，禁止互相替代。
    """

    VERIFIED = "verified"      # 已验证
    PROVISIONAL = "provisional"  # 临时 / 未复核
    ESTIMATED = "estimated"    # 推算 / 插补
    MISSING = "missing"        # 缺测（无有效数值）


# 质量优先级：数字越小优先级越高。用于确定性排序与降级判定。
QUALITY_PRIORITY: dict[Quality, int] = {
    Quality.VERIFIED: 0,
    Quality.PROVISIONAL: 1,
    Quality.ESTIMATED: 2,
    Quality.MISSING: 3,
}


def quality_rank(quality: Quality) -> int:
    return QUALITY_PRIORITY[quality]


class Unit(str, enum.Enum):
    """标准化后的存储单位。"""

    MILLIMETRE = "mm"   # 降雨量统一毫米
    METRE = "m"         # 水位统一米
    NONE = "none"       # 快报 / 隐患点等无量纲证据


class ImpactStatus(str, enum.Enum):
    OPEN = "open"
    SUPERSEDED = "superseded"  # 被新版本取代（保留历史，不覆盖）


class ImpactCategory(str, enum.Enum):
    """影响事件类别（由参与证据推导）。"""

    FLOODING = "flooding"          # 内涝 / 积水
    RIVER_RISING = "river_rising"  # 河道涨水
    GEOHAZARD = "geohazard"        # 地质灾害 / 边坡
    GENERAL = "general"            # 一般综合影响
