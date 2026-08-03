from __future__ import annotations

from sqlalchemy import func, select

from app import seed
from app.models.observation import ImpactEvent, Observation


def test_seed_loads_records_and_builds_events(db_session, monkeypatch):
    monkeypatch.setattr(seed, "SessionLocal", lambda: db_session)
    seed.seed()

    count = db_session.scalar(select(func.count()).select_from(Observation))
    assert count == 6

    by_id = {
        o.observation_id: o
        for o in db_session.scalars(select(Observation)).all()
    }
    assert by_id["rain-001"].value == 42.5
    assert by_id["rain-001"].quality.value == "verified"
    assert by_id["rain-002"].value is None
    assert by_id["rain-002"].quality.value == "missing"
    assert by_id["wl-001"].value == 5.86
    assert by_id["wl-001"].quality.value == "provisional"
    assert by_id["fr-001"].original_payload["report_type"] == "road_flooding"
    assert by_id["hp-001"].original_payload["hazard_type"] == "slope"
    assert by_id["rain-20260731-001"].value == 40.0
    assert by_id["rain-20260731-001"].region_code == "330102"

    events = db_session.scalars(select(ImpactEvent).order_by(ImpactEvent.event_key)).all()
    assert len(events) == 2
    assert events[0].event_key == "330102:2026-07-31T19"
    assert events[1].event_key == "330106:2026-07-14T23"


def test_seed_is_idempotent(db_session, monkeypatch):
    monkeypatch.setattr(seed, "SessionLocal", lambda: db_session)
    seed.seed()
    seed.seed()
    count = db_session.scalar(select(func.count()).select_from(Observation))
    assert count == 6
