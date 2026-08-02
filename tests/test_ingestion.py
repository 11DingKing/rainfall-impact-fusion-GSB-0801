from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.enums import SourceType
from app.ingestion import IngestionService
from app.models import ImpactEvent, Observation

CST = timezone(timedelta(hours=8))


def _rain(oid, when, value=42.5, quality="verified", region="350200", received=None):
    return {
        "observation_id": oid,
        "region_code": region,
        "station_id": f"ST-{oid}",
        "occurred_at": when,
        "received_at": received or (when + timedelta(minutes=5)),
        "quality": quality,
        "value": value,
        "unit": "mm",
    }


def test_seed_data_loads_and_creates_event(db):
    service = IngestionService(db)
    service.ingest(
        SourceType.RAINFALL,
        [
            _rain("rain-seed-001", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 42.5, "verified"),
            _rain("rain-seed-002", datetime(2026, 8, 1, 10, 0, tzinfo=CST), None, "missing"),
        ],
    )
    service.ingest(
        SourceType.WATER_LEVEL,
        [
            {
                "observation_id": "water-seed-001",
                "region_code": "350200",
                "station_id": "ST-WATER-01",
                "occurred_at": datetime(2026, 8, 1, 9, 30, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 9, 36, tzinfo=CST),
                "quality": "provisional",
                "value": 5.86,
                "unit": "m",
            }
        ],
    )
    service.ingest(
        SourceType.FIELD_REPORT,
        [
            {
                "observation_id": "report-seed-001",
                "region_code": "350200",
                "reporter": "chen",
                "occurred_at": datetime(2026, 8, 1, 10, 15, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 10, 20, tzinfo=CST),
                "quality": "provisional",
                "value": "道路积水",
                "severity": "moderate",
            }
        ],
    )
    service.ingest(
        SourceType.HAZARD_POINT,
        [
            {
                "observation_id": "hazard-seed-001",
                "region_code": "350200",
                "point_id": "HP-07",
                "occurred_at": datetime(2026, 8, 1, 10, 45, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 10, 50, tzinfo=CST),
                "quality": "provisional",
                "value": "watch",
            }
        ],
    )

    obs_count = db.query(Observation).count()
    assert obs_count == 5

    missing = db.query(Observation).filter_by(observation_id="rain-seed-002").one()
    assert missing.value is None
    assert missing.quality == "missing"

    zero = db.query(Observation).filter_by(observation_id="rain-seed-001").one()
    assert zero.value == 42.5

    active_events = db.query(ImpactEvent).filter_by(is_active=True).all()
    assert len(active_events) == 1
    evt = active_events[0]
    assert evt.evidence_count == 5
    assert evt.dominant_quality == "verified"
    assert evt.summary["rainfall_mm"] == 42.5
    assert evt.summary["water_level_m"] == 5.86
    assert evt.summary["highest_severity"] == "moderate"
    assert "watch" in evt.summary["hazard_statuses"]


def test_duplicate_does_not_overwrite_original(db):
    service = IngestionService(db)
    r1 = service.ingest(SourceType.RAINFALL, [_rain("dup-1", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 10.0)])
    r2 = service.ingest(SourceType.RAINFALL, [_rain("dup-1", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 99.0)])

    assert any(x["duplicate"] for x in r2["results"])
    obs_list = db.query(Observation).filter_by(observation_id="dup-1").all()
    assert len(obs_list) == 1
    assert obs_list[0].value == 10.0

    active = db.query(ImpactEvent).filter_by(is_active=True).all()
    assert len(active) == 1
    assert active[0].evidence_count == 1


def test_correction_creates_new_record_and_keeps_original(db):
    service = IngestionService(db)
    base = _rain("corr-base", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 10.0)
    service.ingest(SourceType.RAINFALL, [base])

    corrected = _rain("corr-new", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 12.0, "provisional")
    corrected["corrects_observation_id"] = "corr-base"
    service.ingest(SourceType.RAINFALL, [corrected])

    original = db.query(Observation).filter_by(observation_id="corr-base").one()
    new = db.query(Observation).filter_by(observation_id="corr-new").one()
    assert original.value == 10.0
    assert new.value == 12.0
    assert new.is_correction is True
    assert new.quality == "corrected"

    evt = db.query(ImpactEvent).filter_by(is_active=True).one()
    ids = {e.observation_id for e in evt.evidences}
    assert "corr-base" not in ids
    assert "corr-new" in ids


def test_failed_batch_rolls_back(db):
    service = IngestionService(db)
    good = _rain("good-1", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 10.0)
    bad = _rain("bad-1", datetime(2026, 8, 1, 9, 0, tzinfo=CST), -5.0)

    import pytest
    with pytest.raises(Exception):
        service.ingest(SourceType.RAINFALL, [good, bad])

    assert db.query(Observation).count() == 0
    assert db.query(ImpactEvent).count() == 0


def test_window_clustering_splits_distant_events(db):
    service = IngestionService(db)
    service.ingest(
        SourceType.RAINFALL,
        [
            _rain("a", datetime(2026, 8, 1, 9, 0, tzinfo=CST), 10.0),
            _rain("b", datetime(2026, 8, 2, 9, 0, tzinfo=CST), 20.0),
        ],
    )
    events = db.query(ImpactEvent).filter_by(is_active=True).all()
    assert len(events) == 2
