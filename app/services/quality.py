from __future__ import annotations

from datetime import datetime

from app.models.enums import Quality, SourceType

DEFAULT_QUALITY: dict[SourceType, Quality] = {
    SourceType.RAINFALL: Quality.PROVISIONAL,
    SourceType.WATER_LEVEL: Quality.PROVISIONAL,
    SourceType.FIELD_REPORT: Quality.VERIFIED,
    SourceType.HAZARD_POINT: Quality.PROVISIONAL,
}

_DOWNGRADE_ORDER: list[Quality] = [
    Quality.VERIFIED,
    Quality.PROVISIONAL,
    Quality.ESTIMATED,
    Quality.MISSING,
]


def downgrade(quality: Quality, levels: int = 1) -> Quality:
    """Lower a quality by `levels` steps, never below MISSING."""
    idx = _DOWNGRADE_ORDER.index(quality)
    return _DOWNGRADE_ORDER[min(idx + levels, len(_DOWNGRADE_ORDER) - 1)]


def resolve_quality(
    source_type: SourceType,
    declared: Quality | None,
    value: float | None,
    *,
    unit_converted: bool,
) -> Quality:
    """Apply the canonical quality rules.

    Rules (order matters):
      1. A null numeric value is *missing* regardless of what the source claims.
         Missing is kept strictly distinct from a real measurement of 0.0.
      2. A source that claims ``missing`` yet supplies a non-null value is
         inconsistent; it is downgraded to ``estimated``.
      3. When no quality is declared, the source-type default is used.
      4. A non-calibrated unit conversion (legacy/unknown unit) downgrades the
         result by one level. Exact conversions between known units (in->mm,
         cm->m) are exact and do not downgrade.
    """
    if value is None:
        return Quality.MISSING

    if declared is Quality.MISSING:
        return Quality.ESTIMATED

    quality = declared if declared is not None else DEFAULT_QUALITY[source_type]

    if unit_converted and source_type in (SourceType.RAINFALL, SourceType.WATER_LEVEL):
        quality = downgrade(quality, 1)

    return quality


def active_record_key(
    quality_rank: int, received_at: datetime, record_id: int
) -> tuple[int, datetime, int]:
    """Sort key for choosing the active record in a correction chain.

    Priority: highest quality rank, then latest ``received_at``, then the
    highest primary key.  The ``id`` tiebreaker guarantees a later correction
    (always inserted after the original) supersedes the original when quality
    and receipt time are equal, and keeps the choice fully deterministic.
    """
    return (quality_rank, received_at, record_id)
