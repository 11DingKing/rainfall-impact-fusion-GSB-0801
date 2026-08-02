from __future__ import annotations

from datetime import datetime, timedelta, timezone
from itertools import permutations

from app.aggregator import recompute_events
from app.enums import SourceType
from app.ingestion import IngestionService
from app.models import EventEvidence, ImpactEvent, Observation

CST = timezone(timedelta(hours=8))
UTC = timezone.utc


def _make_records():
    return {
        "rain_verified": {
            "source": SourceType.RAINFALL,
            "payload": {
                "observation_id": "rain-1",
                "region_code": "350200",
                "station_id": "S1",
                "occurred_at": datetime(2026, 8, 1, 23, 30, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 23, 35, tzinfo=CST),
                "quality": "verified",
                "value": 42.5,
                "unit": "mm",
            },
        },
        "water_provisional": {
            "source": SourceType.WATER_LEVEL,
            "payload": {
                "observation_id": "water-1",
                "region_code": "350200",
                "station_id": "W1",
                "occurred_at": datetime(2026, 8, 2, 0, 15, tzinfo=CST),
                "received_at": datetime(2026, 8, 2, 0, 20, tzinfo=CST),
                "quality": "provisional",
                "value": 5.86,
                "unit": "m",
            },
        },
        "report": {
            "source": SourceType.FIELD_REPORT,
            "payload": {
                "observation_id": "report-1",
                "region_code": "350200",
                "reporter": "chen",
                "occurred_at": datetime(2026, 8, 2, 0, 45, tzinfo=CST),
                "received_at": datetime(2026, 8, 2, 0, 50, tzinfo=CST),
                "quality": "provisional",
                "value": "道路积水",
                "severity": "moderate",
            },
        },
        "hazard": {
            "source": SourceType.HAZARD_POINT,
            "payload": {
                "observation_id": "hazard-1",
                "region_code": "350200",
                "point_id": "HP-1",
                "occurred_at": datetime(2026, 8, 2, 1, 30, tzinfo=CST),
                "received_at": datetime(2026, 8, 2, 1, 35, tzinfo=CST),
                "quality": "provisional",
                "value": "watch",
            },
        },
    }


def _active_event_snapshot(db) -> list[dict]:
    events = (
        db.query(ImpactEvent)
        .filter_by(is_active=True)
        .order_by(ImpactEvent.event_key)
        .all()
    )
    snapshot = []
    for e in events:
        snapshot.append(
            {
                "event_key": e.event_key,
                "region_code": e.region_code,
                "started_at": e.started_at.isoformat(),
                "ended_at": e.ended_at.isoformat(),
                "dominant_quality": e.dominant_quality,
                "evidence_count": e.evidence_count,
                "evidence_ids": sorted(ev.observation_id for ev in e.evidences),
                "explanation_chain": [
                    {"observation_id": c["observation_id"], "role": c["role"]}
                    for c in e.explanation_chain
                ],
                "summary": e.summary,
            }
        )
    return snapshot


def test_order_independence_across_ingestion_orders(db):
    records = _make_records()
    keys = list(records.keys())

    baseline = None
    for order in permutations(keys):
        db.query(EventEvidence).delete()
        db.query(ImpactEvent).delete()
        db.query(Observation).delete()
        db.commit()

        service = IngestionService(db)
        for k in order:
            rec = records[k]
            service.ingest(rec["source"], [rec["payload"]])

        snap = _active_event_snapshot(db)
        if baseline is None:
            baseline = snap
        else:
            assert snap == baseline, f"mismatch for order {order}"


def test_cross_utc_day_boundary_clusters_correctly(db):
    service = IngestionService(db)
    records = _make_records()
    for rec in records.values():
        service.ingest(rec["source"], [rec["payload"]])

    events = db.query(ImpactEvent).filter_by(is_active=True).all()
    assert len(events) == 1
    evt = events[0]
    assert evt.started_at == datetime(2026, 8, 1, 15, 30, tzinfo=UTC)
    assert evt.ended_at == datetime(2026, 8, 1, 17, 30, tzinfo=UTC)
    assert evt.evidence_count == 4


def test_same_occurred_at_different_received_at_deterministic(db):
    base_time = datetime(2026, 8, 1, 10, 0, tzinfo=CST)
    items_a = [
        {
            "observation_id": "r1",
            "region_code": "350200",
            "station_id": "S1",
            "occurred_at": base_time,
            "received_at": base_time + timedelta(minutes=1),
            "quality": "verified",
            "value": 10.0,
            "unit": "mm",
        },
        {
            "observation_id": "r2",
            "region_code": "350200",
            "station_id": "S2",
            "occurred_at": base_time,
            "received_at": base_time + timedelta(minutes=10),
            "quality": "provisional",
            "value": 20.0,
            "unit": "mm",
        },
    ]

    snapshots = []
    for order in [items_a, list(reversed(items_a))]:
        db.query(EventEvidence).delete()
        db.query(ImpactEvent).delete()
        db.query(Observation).delete()
        db.commit()
        service = IngestionService(db)
        service.ingest(SourceType.RAINFALL, order)
        snapshots.append(_active_event_snapshot(db))
    assert snapshots[0] == snapshots[1]


def test_recompute_is_idempotent(db):
    service = IngestionService(db)
    records = _make_records()
    for rec in records.values():
        service.ingest(rec["source"], [rec["payload"]])

    snap1 = _active_event_snapshot(db)
    recompute_events(db)
    db.commit()
    snap2 = _active_event_snapshot(db)

    assert snap1 == snap2


def test_version_increments_on_new_evidence(db):
    service = IngestionService(db)
    records = _make_records()
    service.ingest(records["rain_verified"]["source"], [records["rain_verified"]["payload"]])
    v1 = db.query(ImpactEvent).filter_by(is_active=True).one()

    service.ingest(records["water_provisional"]["source"], [records["water_provisional"]["payload"]])
    active = db.query(ImpactEvent).filter_by(is_active=True).one()
    assert active.version == v1.version + 1
    assert active.event_key == v1.event_key

    v1 = db.query(ImpactEvent).filter_by(id=v1.id).one()
    assert v1.is_active is False
    assert v1.superseded_by_id == active.id
