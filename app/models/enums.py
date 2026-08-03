from __future__ import annotations

from enum import StrEnum


class SourceType(StrEnum):
    RAINFALL = "rainfall"
    WATER_LEVEL = "water_level"
    FIELD_REPORT = "field_report"
    HAZARD_POINT = "hazard_point"


class Quality(StrEnum):
    """Data-quality levels ordered from lowest to highest priority.

    The integer rank is used as the canonical, order-independent priority: a
    higher rank always wins when observations in a correction chain or an
    event summary are compared.
    """

    MISSING = "missing"
    ESTIMATED = "estimated"
    PROVISIONAL = "provisional"
    VERIFIED = "verified"

    @property
    def rank(self) -> int:
        return _QUALITY_RANK[self]


_QUALITY_RANK: dict[Quality, int] = {
    Quality.MISSING: 0,
    Quality.ESTIMATED: 1,
    Quality.PROVISIONAL: 2,
    Quality.VERIFIED: 3,
}

# Canonical storage units per source type.
CANONICAL_UNITS: dict[SourceType, str] = {
    SourceType.RAINFALL: "mm",
    SourceType.WATER_LEVEL: "m",
    SourceType.FIELD_REPORT: "report",
    SourceType.HAZARD_POINT: "hazard",
}


class BatchStatus(StrEnum):
    PENDING = "pending"
    COMMITTED = "committed"
    FAILED = "failed"
