from __future__ import annotations

import os
import random

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.db.session import Base
from app.models.observation import ImpactEvent, Observation
from app.schemas.observation import IngestRequest, RainfallInput, WaterLevelInput
from app.services.ingestion import ingest_batch

PG_URL = os.environ.get("PG_TEST_URL")
pytestmark = pytest.mark.skipif(
    not PG_URL, reason="PG_TEST_URL not set; skipping PostgreSQL integration tests"
)


def _rainfall(obs_id, value, quality="verified", corrects=None, expected=None):
    return RainfallInput(
        observation_id=obs_id,
        region_code="330106",
        occurred_at="2026-07-15T07:30:00+08:00",
        received_at="2026-07-15T07:35:00+08:00",
        station_id="STA",
        rainfall=value,
        unit="mm",
        quality=quality,
        corrects_observation_id=corrects,
        expected_active_observation_id=expected,
    )


def _water(obs_id, value, quality="provisional"):
    return WaterLevelInput(
        observation_id=obs_id,
        region_code="330106",
        occurred_at="2026-07-15T10:30:00+08:00",
        received_at="2026-07-15T10:32:00+08:00",
        station_id="RIV",
        level=value,
        unit="m",
        quality=quality,
    )


@pytest.fixture
def pg_engine():
    engine = create_engine(PG_URL, future=True)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _respect_dependencies(items, seed):
    """Shuffle while keeping every correction after its target."""
    by_id = {it.observation_id: i for i, it in enumerate(items)}
    rng = random.Random(seed)
    order = list(range(len(items)))
    rng.shuffle(order)
    placed: set[int] = set()
    result: list[int] = []
    pending = list(order)
    while pending:
        progressed = False
        rest: list[int] = []
        for idx in pending:
            dep = items[idx].corrects_observation_id
            if dep is not None and by_id[dep] not in placed:
                rest.append(idx)
                continue
            result.append(idx)
            placed.add(idx)
            progressed = True
        if not progressed:
            result.extend(rest)
            break
        pending = rest
    return [items[i] for i in result]


def _run(pg_engine, items, seed):
    ordered = _respect_dependencies(items, seed)
    Session = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    settings = Settings(database_url=PG_URL, auto_aggregate=True)
    with Session() as session:
        ingest_batch(session, IngestRequest(items=ordered), settings)
        events = session.scalars(select(ImpactEvent).order_by(ImpactEvent.event_key)).all()
        return {
            e.event_key: (e.version, e.version_hash, e.started_at, e.ended_at, e.summary)
            for e in events
        }


def test_pg_schema_creates_and_seed_data_aggregates(pg_engine):
    Session = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    settings = Settings(database_url=PG_URL, auto_aggregate=True)
    items = [
        _rainfall("rain-001", 42.5, "verified"),
        _rainfall("rain-002", None, "missing"),
        _water("wl-001", 5.86, "provisional"),
    ]
    with Session() as session:
        result = ingest_batch(session, IngestRequest(items=items), settings)
        assert result.accepted == 3
        assert result.event_keys == ["330106:2026-07-14T23"]
        event = session.scalars(select(ImpactEvent)).one()
        assert event.summary["rainfall_total_mm"] == 42.5
        assert event.summary["rainfall_count"] == 2
        missing = next(
            o for o in session.scalars(select(Observation)).all() if o.observation_id == "rain-002"
        )
        assert missing.value is None
        assert missing.quality.value == "missing"


def test_pg_order_invariance(pg_engine):
    items = [
        _rainfall("r0", 10.0, "verified"),
        _rainfall("r1", None, "missing"),
        _water("w0", 5.86),
        _rainfall("r2", 12.0, "verified", corrects="r0"),
    ]
    a = _run(pg_engine, items, seed=1)
    Base.metadata.drop_all(bind=pg_engine)
    Base.metadata.create_all(bind=pg_engine)
    b = _run(pg_engine, items, seed=2)
    assert a == b


def test_pg_batch_atomicity(pg_engine):
    Session = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    settings = Settings(database_url=PG_URL, auto_aggregate=True)
    good = _rainfall("r0", 1.0)
    bad = _rainfall("r1", 2.0, corrects="ghost")
    with Session() as session, pytest.raises(Exception):  # noqa: B017 - any failure must roll back
        ingest_batch(session, IngestRequest(items=[good, bad]), settings)
    with Session() as session:
        assert session.query(Observation).count() == 0


def test_pg_concurrent_corrections_only_one_wins(pg_engine):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from app.services.errors import ConflictError

    Session = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    settings = Settings(database_url=PG_URL, auto_aggregate=True)
    with Session() as session:
        ingest_batch(session, IngestRequest(items=[_rainfall("orig", 40.0)]), settings)

    results: list[str] = []

    def worker(obs_id: str, value: float) -> None:
        with Session() as session:
            try:
                item = _rainfall(
                    obs_id, value, quality="verified",
                    corrects="orig", expected="orig",
                )
                ingest_batch(session, IngestRequest(items=[item]), settings)
                results.append("ok")
            except ConflictError:
                results.append("conflict")

    barrier = threading.Barrier(2)

    def synced(obs_id: str, value: float) -> None:
        barrier.wait()
        worker(obs_id, value)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(synced, "corr-a", 43.0)
        f2 = pool.submit(synced, "corr-b", 41.0)
        f1.result()
        f2.result()

    assert sorted(results) == ["conflict", "ok"]
    with Session() as session:
        original = session.scalars(
            select(Observation).where(Observation.observation_id == "orig")
        ).one()
        assert original.value == 40.0
        assert session.query(Observation).count() == 2
