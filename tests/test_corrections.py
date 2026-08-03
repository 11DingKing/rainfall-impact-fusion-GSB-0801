from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.db.session import Base
from app.models.observation import Observation
from app.schemas.observation import IngestRequest, RainfallInput
from app.services.errors import ConflictError
from app.services.ingestion import ingest_batch


def _rainfall(obs_id, value, quality="provisional", corrects=None, expected=None,
              occurred="2026-08-01T03:30:00+08:00", received="2026-08-01T09:30:00+08:00"):
    return RainfallInput(
        observation_id=obs_id,
        region_code="330102",
        occurred_at=occurred,
        received_at=received,
        station_id="STA-330102",
        rainfall=value,
        unit="mm",
        quality=quality,
        corrects_observation_id=corrects,
        expected_active_observation_id=expected,
    )


def _correct_payload(obs_id, value, target, expected, quality="verified"):
    """Build a /correct request body; the item must not carry corrects_observation_id."""
    item = _rainfall(obs_id, value, quality=quality, expected=expected)
    body = item.model_dump(mode="json")
    body.pop("corrects_observation_id", None)
    return {
        "corrects_observation_id": target,
        "expected_active_observation_id": expected,
        "item": body,
    }


def _ingest(session_factory, items):
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", auto_aggregate=True)
    with session_factory() as session:
        return ingest_batch(session, IngestRequest(items=items), settings)


def test_correct_with_expected_predecessor_succeeds(client):
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [_rainfall("rain-20260731-001", 40.0).model_dump(mode="json")]},
    )
    resp = client.post(
        "/api/v1/observations/correct",
        json=_correct_payload(
            "rain-20260731-003", 43.0,
            target="rain-20260731-001", expected="rain-20260731-001",
        ),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["corrected"] == 1


def test_original_record_is_not_overwritten(client):
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [_rainfall("rain-20260731-001", 40.0).model_dump(mode="json")]},
    )
    client.post(
        "/api/v1/observations/correct",
        json=_correct_payload(
            "rain-20260731-003", 43.0,
            target="rain-20260731-001", expected="rain-20260731-001",
        ),
    )
    original = client.get("/api/v1/observations/rain-20260731-001").json()
    corrected = client.get("/api/v1/observations/rain-20260731-003").json()
    assert original["value"] == 40.0
    assert original["corrects_observation_id"] is None
    assert corrected["value"] == 43.0
    assert corrected["corrects_observation_id"] == "rain-20260731-001"


def test_stale_expected_predecessor_returns_stable_conflict_code(client):
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [_rainfall("rain-20260731-001", 40.0).model_dump(mode="json")]},
    )
    client.post(
        "/api/v1/observations/correct",
        json=_correct_payload(
            "rain-20260731-003", 43.0,
            target="rain-20260731-001", expected="rain-20260731-001",
        ),
    )

    stale = _correct_payload(
        "rain-20260731-004", 41.0,
        target="rain-20260731-001", expected="rain-20260731-001",
    )
    resp = client.post("/api/v1/observations/correct", json=stale)
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "stale_active_predecessor"
    assert body["current_active_observation_id"] == "rain-20260731-003"


def test_expected_predecessor_required_on_correct_endpoint(client):
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [_rainfall("rain-20260731-001", 40.0).model_dump(mode="json")]},
    )
    item = _rainfall("rain-20260731-003", 43.0, quality="verified").model_dump(mode="json")
    item.pop("corrects_observation_id", None)
    item.pop("expected_active_observation_id", None)
    resp = client.post(
        "/api/v1/observations/correct",
        json={
            "corrects_observation_id": "rain-20260731-001",
            "item": item,
        },
    )
    assert resp.status_code == 422


def test_event_uses_winning_correction_value(client):
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [_rainfall("rain-20260731-001", 40.0).model_dump(mode="json")]},
    )
    client.post(
        "/api/v1/observations/correct",
        json=_correct_payload(
            "rain-20260731-003", 43.0,
            target="rain-20260731-001", expected="rain-20260731-001",
        ),
    )
    events = client.get("/api/v1/events", params={"region_code": "330102"}).json()
    assert events["items"][0]["summary"]["rainfall_total_mm"] == 43.0


@pytest.fixture
def file_sqlite_factory(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    db_path = tmp_path / "concurrency.db"
    url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    yield factory
    engine.dispose()


def _submit_correction(factory, obs_id, value):
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", auto_aggregate=True)
    with factory() as session:
        try:
            item = _rainfall(
                obs_id, value, quality="verified",
                corrects="rain-20260731-001",
                expected="rain-20260731-001",
            )
            result = ingest_batch(session, IngestRequest(items=[item]), settings)
            return ("ok", result.accepted)
        except ConflictError as exc:
            return ("conflict", exc.code)
        except Exception as exc:  # pragma: no cover - diagnostic
            return ("error", type(exc).__name__)


def test_concurrent_competing_corrections_only_one_wins(file_sqlite_factory):
    _ingest(
        file_sqlite_factory,
        [_rainfall("rain-20260731-001", 40.0)],
    )

    barrier = threading.Barrier(2)
    results: list[tuple] = []

    def worker(obs_id, value):
        barrier.wait()
        settings = Settings(database_url="sqlite+pysqlite:///:memory:", auto_aggregate=True)
        with file_sqlite_factory() as session:
            try:
                item = _rainfall(
                    obs_id, value, quality="verified",
                    corrects="rain-20260731-001",
                    expected="rain-20260731-001",
                )
                ingest_batch(session, IngestRequest(items=[item]), settings)
                results.append(("ok", obs_id))
            except ConflictError as exc:
                results.append(("conflict", exc.code))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [
            pool.submit(worker, "rain-20260731-003", 43.0),
            pool.submit(worker, "rain-20260731-004", 41.0),
        ]
        for f in futs:
            f.result()

    statuses = [r[0] for r in results]
    assert statuses.count("ok") == 1
    assert statuses.count("conflict") == 1
    conflict_code = next(r[1] for r in results if r[0] == "conflict")
    assert conflict_code == "stale_active_predecessor"

    with file_sqlite_factory() as session:
        original = session.scalars(
            select(Observation).where(Observation.observation_id == "rain-20260731-001")
        ).one()
        assert original.value == 40.0
        assert original.corrected_id is None
        total = session.scalar(select(func.count()).select_from(Observation))
        assert total == 2
        active_winner = next(r for r in results if r[0] == "ok")[1]
        all_rows = session.scalars(select(Observation)).all()
        assert any(o.observation_id == active_winner for o in all_rows)
        loser = "rain-20260731-004" if active_winner == "rain-20260731-003" else "rain-20260731-003"
        assert not any(o.observation_id == loser for o in all_rows)
