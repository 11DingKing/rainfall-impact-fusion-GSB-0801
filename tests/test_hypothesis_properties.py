from __future__ import annotations

from datetime import datetime, timedelta, timezone
from random import Random

from hypothesis import given, settings, HealthCheck
from hypothesis import strategies as st

from app.enums import SourceType
from app.ingestion import IngestionService
from app.models import EventEvidence, ImpactEvent, Observation

CST = timezone(timedelta(hours=8))
UTC = timezone.utc

QUALITIES = ["verified", "corrected", "provisional", "estimated", "missing"]


def _build_dataset(rng: Random, n: int) -> list[tuple[SourceType, dict]]:
    base = datetime(2026, 8, 1, 23, 0, tzinfo=CST)
    records: list[tuple[SourceType, dict]] = []
    for i in range(n):
        offset_min = rng.randint(0, 60 * 10)
        when = base + timedelta(minutes=offset_min)
        source = rng.choice(
            [SourceType.RAINFALL, SourceType.WATER_LEVEL, SourceType.FIELD_REPORT, SourceType.HAZARD_POINT]
        )
        quality = rng.choice(QUALITIES)
        if source is SourceType.RAINFALL:
            payload = {
                "observation_id": f"h-r-{i}",
                "region_code": "350200",
                "station_id": f"S-{i % 3}",
                "occurred_at": when,
                "received_at": when + timedelta(minutes=5),
                "quality": quality,
                "value": None if quality == "missing" else round(rng.uniform(0, 80), 2),
                "unit": "mm",
            }
        elif source is SourceType.WATER_LEVEL:
            payload = {
                "observation_id": f"h-w-{i}",
                "region_code": "350200",
                "station_id": f"W-{i % 3}",
                "occurred_at": when,
                "received_at": when + timedelta(minutes=5),
                "quality": quality,
                "value": None if quality == "missing" else round(rng.uniform(0, 10), 2),
                "unit": "m",
            }
        elif source is SourceType.FIELD_REPORT:
            payload = {
                "observation_id": f"h-f-{i}",
                "region_code": "350200",
                "reporter": f"r{i}",
                "occurred_at": when,
                "received_at": when + timedelta(minutes=5),
                "quality": "provisional",
                "value": f"report text {i}",
                "severity": rng.choice(["minor", "moderate", "major"]),
            }
        else:
            payload = {
                "observation_id": f"h-h-{i}",
                "region_code": "350200",
                "point_id": f"HP-{i % 4}",
                "occurred_at": when,
                "received_at": when + timedelta(minutes=5),
                "quality": "provisional",
                "value": rng.choice(["watch", "attention", "alert", "cleared"]),
            }
        records.append((source, payload))
    return records


def _snapshot(db) -> list[dict]:
    events = (
        db.query(ImpactEvent)
        .filter_by(is_active=True)
        .order_by(ImpactEvent.event_key)
        .all()
    )
    out = []
    for e in events:
        out.append(
            {
                "event_key": e.event_key,
                "started_at": e.started_at.isoformat(),
                "ended_at": e.ended_at.isoformat(),
                "count": e.evidence_count,
                "dominant": e.dominant_quality,
                "ids": sorted(ev.observation_id for ev in e.evidences),
                "chain": [
                    {"oid": c["observation_id"], "role": c["role"]}
                    for c in e.explanation_chain
                ],
                "summary": e.summary,
            }
        )
    return out


def _reset(db) -> None:
    db.query(EventEvidence).delete()
    db.query(ImpactEvent).delete()
    db.query(Observation).delete()
    db.commit()


def _ingest(db, records):
    service = IngestionService(db)
    for source, payload in records:
        service.ingest(source, [payload])


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.integers(min_value=3, max_value=12), st.integers(min_value=0, max_value=10_000))
def test_order_invariance_with_hypothesis(db, n, seed):
    rng = Random(seed)
    records = _build_dataset(rng, n)

    _reset(db)
    forward = list(records)
    _ingest(db, forward)
    expected = _snapshot(db)

    _reset(db)
    reversed_order = list(reversed(records))
    _ingest(db, reversed_order)
    actual = _snapshot(db)

    assert actual == expected

    _reset(db)
    shuffled = list(records)
    rng.shuffle(shuffled)
    _ingest(db, shuffled)
    shuffled_snap = _snapshot(db)
    assert shuffled_snap == expected
