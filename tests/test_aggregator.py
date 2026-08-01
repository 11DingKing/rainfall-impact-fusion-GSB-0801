from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models.enums import Quality, SourceType
from app.services.aggregator import (
    Evidence,
    aggregate,
    build_correction_chains,
    select_active,
)


def _dt(hour: int, minute: int = 0, day: int = 15) -> datetime:
    return datetime(2026, 7, day, hour, minute, tzinfo=UTC)


def _ev(
    eid: int,
    obs_id: str,
    source: SourceType,
    occurred: datetime,
    received: datetime | None = None,
    quality: Quality = Quality.VERIFIED,
    value: float | None = 1.0,
    corrected_pk: int | None = None,
    payload: dict | None = None,
) -> Evidence:
    return Evidence(
        id=eid,
        observation_id=obs_id,
        source_type=source,
        region_code="330106",
        occurred_at=occurred,
        received_at=received or occurred + timedelta(minutes=5),
        quality=quality,
        value=value,
        unit={
            SourceType.RAINFALL: "mm",
            SourceType.WATER_LEVEL: "m",
            SourceType.FIELD_REPORT: "report",
            SourceType.HAZARD_POINT: "hazard",
        }[source],
        corrected_pk=corrected_pk,
        original_payload=payload or {},
    )


def test_single_event_clusters_nearby_evidence():
    records = [
        _ev(1, "r1", SourceType.RAINFALL, _dt(0, 0)),
        _ev(2, "w1", SourceType.WATER_LEVEL, _dt(2, 0)),
        _ev(3, "f1", SourceType.FIELD_REPORT, _dt(3, 0)),
    ]
    events = aggregate(records, gap_minutes=360)
    assert len(events) == 1
    assert events[0]["summary"]["rainfall_count"] == 1
    assert events[0]["summary"]["water_level_count"] == 1
    assert events[0]["summary"]["field_report_count"] == 1


def test_gap_starts_new_event():
    records = [
        _ev(1, "r1", SourceType.RAINFALL, _dt(0, 0)),
        _ev(2, "r2", SourceType.RAINFALL, _dt(10, 0)),
    ]
    events = aggregate(records, gap_minutes=360)
    assert len(events) == 2


def test_crosses_utc_midnight():
    records = [
        _ev(1, "r1", SourceType.RAINFALL, datetime(2026, 7, 14, 23, 30, tzinfo=UTC)),
        _ev(2, "r2", SourceType.RAINFALL, datetime(2026, 7, 15, 0, 30, tzinfo=UTC)),
    ]
    events = aggregate(records, gap_minutes=360)
    assert len(events) == 1
    assert events[0]["started_at"].day == 14
    assert events[0]["ended_at"].day == 15
    assert events[0]["event_key"] == "330106:2026-07-14T23"


def test_missing_value_distinct_from_zero_in_summary():
    records = [
        _ev(1, "r-missing", SourceType.RAINFALL, _dt(0), quality=Quality.MISSING, value=None),
        _ev(2, "r-zero", SourceType.RAINFALL, _dt(1), quality=Quality.VERIFIED, value=0.0),
    ]
    events = aggregate(records, gap_minutes=360)
    summary = events[0]["summary"]
    assert summary["rainfall_count"] == 2
    assert summary["rainfall_total_mm"] == 0.0
    assert summary["rainfall_max_mm"] == 0.0
    explanation_ids = [e["observation_id"] for e in events[0]["explanation"]]
    assert "r-missing" in explanation_ids
    missing_entry = next(e for e in events[0]["explanation"] if e["observation_id"] == "r-missing")
    assert missing_entry["value"] is None
    assert missing_entry["quality"] == "missing"


def test_correction_does_not_overwrite_original():
    original = _ev(
        1, "r-orig", SourceType.RAINFALL, _dt(0), value=10.0, quality=Quality.PROVISIONAL
    )
    correction = _ev(
        2,
        "r-corr",
        SourceType.RAINFALL,
        _dt(0),
        received=original.received_at + timedelta(minutes=10),
        value=12.0,
        quality=Quality.VERIFIED,
        corrected_pk=1,
    )
    events = aggregate([original, correction], gap_minutes=360)
    assert len(events) == 1
    chain = build_correction_chains([original, correction])
    assert len(chain) == 1
    active = select_active(chain[1])
    assert active.observation_id == "r-corr"
    assert events[0]["summary"]["rainfall_total_mm"] == 12.0
    explanation = events[0]["explanation"]
    roles = {e["observation_id"]: e["role"] for e in explanation}
    assert roles["r-orig"] == "original"
    assert roles["r-corr"] == "correction"
    assert next(e for e in explanation if e["observation_id"] == "r-orig")["is_active"] is False
    assert next(e for e in explanation if e["observation_id"] == "r-corr")["is_active"] is True


def test_lower_quality_correction_cannot_downgrade_original():
    original = _ev(1, "r-orig", SourceType.RAINFALL, _dt(0), value=10.0, quality=Quality.VERIFIED)
    correction = _ev(
        2,
        "r-corr",
        SourceType.RAINFALL,
        _dt(0),
        received=original.received_at + timedelta(minutes=10),
        value=None,
        quality=Quality.MISSING,
        corrected_pk=1,
    )
    events = aggregate([original, correction], gap_minutes=360)
    active = select_active(build_correction_chains([original, correction])[1])
    assert active.observation_id == "r-orig"
    assert events[0]["summary"]["rainfall_total_mm"] == 10.0


def test_same_occurred_at_different_received_at_deterministic():
    records_a = [
        _ev(1, "r-late", SourceType.RAINFALL, _dt(0), received=_dt(0, 30), value=5.0),
        _ev(2, "r-early", SourceType.RAINFALL, _dt(0), received=_dt(0, 10), value=6.0),
    ]
    records_b = list(reversed(records_a))
    events_a = aggregate(records_a, gap_minutes=360)
    events_b = aggregate(records_b, gap_minutes=360)
    assert events_a[0]["version_hash"] == events_b[0]["version_hash"]
    assert events_a[0]["explanation"][0]["observation_id"] == "r-early"
    assert events_b[0]["explanation"][0]["observation_id"] == "r-early"


def test_event_version_is_content_addressed_and_order_independent():
    base = [
        _ev(1, "r1", SourceType.RAINFALL, _dt(0), value=10.0),
        _ev(2, "w1", SourceType.WATER_LEVEL, _dt(2), value=5.86, quality=Quality.PROVISIONAL),
        _ev(3, "f1", SourceType.FIELD_REPORT, _dt(3), payload={"report_type": "road_flooding"}),
    ]
    import random

    rng = random.Random(42)
    hashes = set()
    for _ in range(10):
        shuffled = base[:]
        rng.shuffle(shuffled)
        hashes.add(aggregate(shuffled, gap_minutes=360)[0]["version_hash"])
    assert len(hashes) == 1


def test_multiple_regions_produce_separate_events():
    records = [
        _ev(1, "r1", SourceType.RAINFALL, _dt(0)),
        Evidence(
            id=2,
            observation_id="r2",
            source_type=SourceType.RAINFALL,
            region_code="330100",
            occurred_at=_dt(0),
            received_at=_dt(0, 5),
            quality=Quality.VERIFIED,
            value=1.0,
            unit="mm",
            corrected_pk=None,
            original_payload={},
        ),
    ]
    events = aggregate(records, gap_minutes=360)
    assert len(events) == 2
    assert {e["region_code"] for e in events} == {"330106", "330100"}
