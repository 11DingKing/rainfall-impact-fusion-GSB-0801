from __future__ import annotations

from sqlalchemy import func, select

from app import seed
from app.models.observation import ImpactEvent, Observation


def test_seed_loads_five_records_and_builds_event(db_session, monkeypatch):
    monkeypatch.setattr(seed, "SessionLocal", lambda: db_session)
    seed.seed()

    count = db_session.scalar(select(func.count()).select_from(Observation))
    assert count == 5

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

    events = db_session.scalars(select(ImpactEvent)).all()
    assert len(events) == 1
    assert events[0].event_key == "330106:2026-07-14T23"


def test_seed_is_idempotent(db_session, monkeypatch):
    monkeypatch.setattr(seed, "SessionLocal", lambda: db_session)
    seed.seed()
    seed.seed()
    count = db_session.scalar(select(func.count()).select_from(Observation))
    assert count == 5
