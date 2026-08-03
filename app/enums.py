from __future__ import annotations

from enum import Enum


class SourceType(str, Enum):
    RAINFALL = "rainfall"
    WATER_LEVEL = "water_level"
    FIELD_REPORT = "field_report"
    HAZARD_POINT = "hazard_point"


class QualityGrade(str, Enum):
    VERIFIED = "verified"
    CORRECTED = "corrected"
    PROVISIONAL = "provisional"
    ESTIMATED = "estimated"
    MISSING = "missing"
    REJECTED = "rejected"


QUALITY_PRIORITY: dict[QualityGrade, int] = {
    QualityGrade.VERIFIED: 5,
    QualityGrade.CORRECTED: 4,
    QualityGrade.PROVISIONAL: 3,
    QualityGrade.ESTIMATED: 2,
    QualityGrade.MISSING: 1,
    QualityGrade.REJECTED: 0,
}


STANDARD_UNITS: dict[SourceType, str] = {
    SourceType.RAINFALL: "mm",
    SourceType.WATER_LEVEL: "m",
    SourceType.FIELD_REPORT: "report",
    SourceType.HAZARD_POINT: "status",
}


NUMERIC_SOURCES = {SourceType.RAINFALL, SourceType.WATER_LEVEL}
