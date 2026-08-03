from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.config import Settings
from app.db.session import Base
from app.main import create_app
from app.models.observation import ImpactEvent, Observation
from app.schemas.observation import (
    IngestRequest,
    RainfallInput,
)
from app.services.errors import ConflictError
from app.services.ingestion import ingest_batch

REGION = "330102"


def _rf(
    obs_id: str,
    value,
    quality: str = "provisional",
    *,
    occurred: str = "2026-08-01T03:00:00+08:00",
    received: str = "2026-08-01T03:05:00+08:00",
    corrects: str | None = None,
    expected: str | None = None,
) -> RainfallInput:
    return RainfallInput(
        observation_id=obs_id,
        region_code=REGION,
        occurred_at=occurred,
        received_at=received,
        station_id="STA-330102",
        rainfall=value,
        unit="mm",
        quality=quality,
        corrects_observation_id=corrects,
        expected_active_observation_id=expected,
    )


@pytest.fixture
def file_engine(tmp_path):
    db_path = tmp_path / "multiround.db"
    url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _):  # type: ignore[no-untyped-def]
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    try:
        yield url, engine, factory
    finally:
        engine.dispose()


def _ingest(factory, items):
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", auto_aggregate=True)
    with factory() as session:
        return ingest_batch(session, IngestRequest(items=items), settings)


def _concurrent_corrections(factory, id_a, id_b):
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", auto_aggregate=True)
    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, str, float]] = []

    def worker(obs_id: str, value: float) -> None:
        barrier.wait()
        with factory() as session:
            try:
                item = _rf(
                    obs_id,
                    value,
                    quality="verified",
                    occurred="2026-08-01T03:30:00+08:00",
                    received="2026-08-01T09:30:00+08:00",
                    corrects="rain-20260731-001",
                    expected="rain-20260731-001",
                )
                ingest_batch(session, IngestRequest(items=[item]), settings)
                outcomes.append(("ok", obs_id, value))
            except ConflictError:
                outcomes.append(("conflict", obs_id, value))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker, id_a, 43.0)
        f2 = pool.submit(worker, id_b, 41.0)
        f1.result()
        f2.result()

    assert sorted(o[0] for o in outcomes) == ["conflict", "ok"]
    winner = next(o for o in outcomes if o[0] == "ok")
    return winner[1], winner[2]  # winner_id, winner_value


def test_multi_round_correction_cursor_and_idempotent_redelivery(file_engine):
    url, engine, factory = file_engine

    # ---- Round 1: original ----
    _ingest(factory, [_rf("rain-20260731-001", 40.0, "provisional")])

    # ---- Round 2: two competing corrections, exactly one wins ----
    winner_id, winner_value = _concurrent_corrections(
        factory, "rain-20260731-003", "rain-20260731-004"
    )
    loser_id = "rain-20260731-004" if winner_id == "rain-20260731-003" else "rain-20260731-003"

    with factory() as session:
        rows = session.scalars(select(Observation).order_by(Observation.id)).all()
        assert [r.observation_id for r in rows] == [
            "rain-20260731-001",
            winner_id,
        ]
        original = next(r for r in rows if r.observation_id == "rain-20260731-001")
        assert original.value == 40.0
        assert original.corrected_id is None
        assert loser_id not in [r.observation_id for r in rows]

    # ---- Round 2 cursor (page size 1 so a cursor exists) ----
    app = create_app()

    def _override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)

    page1 = client.get(
        "/api/v1/observations",
        params={"region_code": REGION, "limit": 1},
    ).json()
    assert [i["observation_id"] for i in page1["items"]] == ["rain-20260731-001"]
    round2_cursor = page1["next_cursor"]
    assert round2_cursor is not None

    def _event_snapshot():
        with factory() as session:
            event = session.scalars(
                select(ImpactEvent).where(ImpactEvent.region_code == REGION)
            ).one()
            return {
                "version": event.version,
                "version_hash": event.version_hash,
                "started_at": event.started_at,
                "ended_at": event.ended_at,
                "summary": event.summary,
                "explanation_ids": [e["observation_id"] for e in event.explanation],
            }

    snapshot_before = _event_snapshot()

    # ---- Round 3: 005 corrects the round-2 winner; 006 is a verified 0.0 ----
    round3 = [
        _rf(
            "rain-20260731-005",
            44.0,
            quality="verified",
            occurred="2026-08-01T03:30:00+08:00",
            received="2026-08-01T10:30:00+08:00",
            corrects=winner_id,
            expected=winner_id,
        ),
        _rf(
            "rain-20260731-006",
            0.0,
            quality="verified",
            occurred="2026-08-01T04:00:00+08:00",
            received="2026-08-01T10:35:00+08:00",
        ),
    ]
    result = _ingest(factory, round3)
    assert result.accepted == 2
    assert result.corrected == 1

    # ---- Continue paging with the round-2 cursor ----
    seen: list[str] = []
    cursor = round2_cursor
    while cursor:
        page = client.get(
            "/api/v1/observations",
            params={"region_code": REGION, "limit": 1, "cursor": cursor},
        ).json()
        seen.extend(i["observation_id"] for i in page["items"])
        cursor = page["next_cursor"]

    # 001 was already on page 1; the cursor continues through winner, 005, 006
    assert seen == [winner_id, "rain-20260731-005", "rain-20260731-006"]

    # Full paging pass from scratch to confirm stable order
    full_order: list[str] = []
    cursor = None
    while True:
        params: dict = {"region_code": REGION, "limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = client.get("/api/v1/observations", params=params).json()
        full_order.extend(i["observation_id"] for i in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert full_order == [
        "rain-20260731-001",
        winner_id,
        "rain-20260731-005",
        "rain-20260731-006",
    ]

    # ---- 0 vs missing: 006 is a verified 0.0, not None/missing ----
    zero_rec = client.get("/api/v1/observations/rain-20260731-006").json()
    assert zero_rec["value"] == 0.0
    assert zero_rec["quality"] == "verified"
    assert zero_rec["corrects_observation_id"] is None

    with factory() as session:
        chain_rows = session.scalars(
            select(Observation).order_by(Observation.id)
        ).all()
        chain_ids = [r.observation_id for r in chain_rows]
        assert chain_ids == [
            "rain-20260731-001",
            winner_id,
            "rain-20260731-005",
            "rain-20260731-006",
        ]
        # Original and winner are preserved (not overwritten)
        assert next(r for r in chain_rows if r.observation_id == "rain-20260731-001").value == 40.0
        winner_row = next(r for r in chain_rows if r.observation_id == winner_id)
        assert winner_row.value == winner_value
        head = next(r for r in chain_rows if r.observation_id == "rain-20260731-005")
        assert head.value == 44.0
        assert head.corrected_id == winner_row.id

    # ---- Event explanation chain preserves 001, winner, 005 (+ 006) ----
    snapshot_after = _event_snapshot()
    explanation_ids = snapshot_after["explanation_ids"]
    assert "rain-20260731-001" in explanation_ids
    assert winner_id in explanation_ids
    assert "rain-20260731-005" in explanation_ids
    assert "rain-20260731-006" in explanation_ids

    summary = snapshot_after["summary"]
    assert summary["rainfall_total_mm"] == 44.0  # active head 44.0 + 0.0
    assert summary["rainfall_max_mm"] == 44.0
    assert summary["rainfall_count"] == 2  # one active chain head + 006
    assert summary["best_quality"] == "verified"
    assert snapshot_after["started_at"] == snapshot_before["started_at"]

    # ---- Re-deliver 005 (exact duplicate): no new row, no drift ----
    redeliver = _ingest(factory, [round3[0]])
    assert redeliver.accepted == 0
    assert redeliver.duplicates == 1
    assert redeliver.corrected == 0

    snapshot_redeliver = _event_snapshot()
    assert snapshot_redeliver == snapshot_after

    with factory() as session:
        count = session.query(Observation).count()
        assert count == 4

    # ---- Re-page from the round-2 cursor: order unchanged, no dup/miss ----
    seen_again: list[str] = []
    cursor = round2_cursor
    while cursor:
        page = client.get(
            "/api/v1/observations",
            params={"region_code": REGION, "limit": 1, "cursor": cursor},
        ).json()
        seen_again.extend(i["observation_id"] for i in page["items"])
        cursor = page["next_cursor"]
    assert seen_again == seen == [
        winner_id,
        "rain-20260731-005",
        "rain-20260731-006",
    ]

    # ---- Re-deliver via /correct with stale expected also idempotent ----
    # Because 005 already exists with identical content, the duplicate is skipped
    # before the expected-predecessor lock check.
    correct_body = {
        "corrects_observation_id": winner_id,
        "expected_active_observation_id": winner_id,
        "item": {
            "source_type": "rainfall",
            "observation_id": "rain-20260731-005",
            "region_code": REGION,
            "occurred_at": "2026-08-01T03:30:00+08:00",
            "received_at": "2026-08-01T10:30:00+08:00",
            "station_id": "STA-330102",
            "rainfall": 44.0,
            "unit": "mm",
            "quality": "verified",
        },
    }
    resp = client.post("/api/v1/observations/correct", json=correct_body)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["accepted"] == 0
    assert body["duplicates"] == 1

    app.dependency_overrides.clear()
