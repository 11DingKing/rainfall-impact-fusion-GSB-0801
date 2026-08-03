from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import router
from app.corrections import (
    CORRECTION_CONFLICT_CODE,
    CorrectionConflict,
    submit_correction,
)
from app.database import get_db
from app.enums import SourceType
from app.ingestion import IngestionService
from app.models import Base, Observation

CST = timezone(timedelta(hours=8))


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=eng)
    try:
        yield eng
    finally:
        Base.metadata.drop_all(bind=eng)
        eng.dispose()


@pytest.fixture()
def session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


@pytest.fixture()
def db(session_factory):
    s = session_factory()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture()
def client(engine, session_factory):
    app = FastAPI()
    app.include_router(router)

    def override():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _seed_original(db):
    service = IngestionService(db)
    service.ingest(
        SourceType.RAINFALL,
        [
            {
                "observation_id": "rain-20260731-001",
                "region_code": "330102",
                "station_id": "ST-330102-01",
                "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 3, 35, tzinfo=CST),
                "quality": "provisional",
                "value": 40.0,
                "unit": "mm",
            }
        ],
    )


def _correction_payload(new_id, expected_head, value):
    return {
        "observation_id": new_id,
        "source_type": "rainfall",
        "corrects_observation_id": "rain-20260731-001",
        "expected_predecessor_id": expected_head,
        "region_code": "330102",
        "station_id": "ST-330102-01",
        "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
        "received_at": datetime(2026, 8, 1, 9, 30, tzinfo=CST),
        "quality": "verified",
        "value": value,
        "unit": "mm",
    }


def _correction_json(new_id, expected_head, value):
    payload = _correction_payload(new_id, expected_head, value)
    return {
        **payload,
        "occurred_at": payload["occurred_at"].isoformat(),
        "received_at": payload["received_at"].isoformat(),
    }


def test_only_one_competing_correction_becomes_head(db):
    _seed_original(db)

    winner = submit_correction(
        db,
        SourceType.RAINFALL,
        {
            **_correction_payload("rain-20260731-003", "rain-20260731-001", 43.0),
            "received_at": datetime(2026, 8, 1, 9, 30, tzinfo=CST),
            "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
        },
    )
    assert winner["observation_id"] == "rain-20260731-003"
    assert winner["value"] == 43.0
    assert winner["quality"] == "verified"

    original = db.query(Observation).filter_by(observation_id="rain-20260731-001").one()
    assert original.value == 40.0
    assert original.succeeded_by_observation_id == "rain-20260731-003"

    with pytest.raises(CorrectionConflict) as exc_info:
        submit_correction(
            db,
            SourceType.RAINFALL,
            {
                **_correction_payload("rain-20260731-004", "rain-20260731-001", 41.0),
                "received_at": datetime(2026, 8, 1, 9, 31, tzinfo=CST),
                "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
            },
        )
    err = exc_info.value
    assert err.current_head == "rain-20260731-003"
    assert err.attempted_predecessor == "rain-20260731-001"

    loser = db.query(Observation).filter_by(observation_id="rain-20260731-004").first()
    assert loser is None


def test_competing_corrections_return_stable_conflict_code(client):
    r = client.post(
        "/api/v1/ingest/rainfall",
        json=[
            {
                "observation_id": "rain-20260731-001",
                "region_code": "330102",
                "station_id": "ST-330102-01",
                "occurred_at": "2026-08-01T03:30:00+08:00",
                "received_at": "2026-08-01T03:35:00+08:00",
                "quality": "provisional",
                "value": 40.0,
                "unit": "mm",
            }
        ],
    )
    assert r.status_code == 200

    win = client.post("/api/v1/corrections", json=_correction_json(
        "rain-20260731-003", "rain-20260731-001", 43.0
    ))
    assert win.status_code == 200
    assert win.json()["value"] == 43.0

    lose = client.post("/api/v1/corrections", json=_correction_json(
        "rain-20260731-004", "rain-20260731-001", 41.0
    ))
    assert lose.status_code == 409
    body = lose.json()["detail"]
    assert body["error_code"] == CORRECTION_CONFLICT_CODE
    assert body["current_head_observation_id"] == "rain-20260731-003"
    assert body["attempted_predecessor_id"] == "rain-20260731-001"


def test_chained_correction_followed_by_stale_expected_head_conflicts(db):
    _seed_original(db)
    submit_correction(
        db,
        SourceType.RAINFALL,
        {
            **_correction_payload("rain-20260731-003", "rain-20260731-001", 43.0),
            "received_at": datetime(2026, 8, 1, 9, 30, tzinfo=CST),
            "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
        },
    )
    submit_correction(
        db,
        SourceType.RAINFALL,
        {
            **_correction_payload("rain-20260731-005", "rain-20260731-003", 44.0),
            "expected_predecessor_id": "rain-20260731-003",
            "received_at": datetime(2026, 8, 1, 9, 45, tzinfo=CST),
            "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
        },
    )
    with pytest.raises(CorrectionConflict):
        submit_correction(
            db,
            SourceType.RAINFALL,
            {
                **_correction_payload("rain-20260731-006", "rain-20260731-003", 45.0),
                "expected_predecessor_id": "rain-20260731-003",
                "received_at": datetime(2026, 8, 1, 10, 0, tzinfo=CST),
                "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
            },
        )


def test_keyset_pagination_survives_late_inserts(client):
    base = {
        "region_code": "330102",
        "station_id": "S",
        "received_at": "2026-08-01T09:00:00+08:00",
        "quality": "verified",
        "unit": "mm",
    }
    initial = []
    for i in range(5):
        initial.append(
            {
                **base,
                "observation_id": f"page-r-{i:03d}",
                "occurred_at": f"2026-08-01T0{i+1}:00:00+08:00",
                "value": float(i),
            }
        )
    resp = client.post("/api/v1/ingest/rainfall", json=initial)
    assert resp.status_code == 200

    first = client.get("/api/v1/observations", params={"page_size": 2, "region_code": "330102"})
    assert first.status_code == 200
    first_body = first.json()
    assert [it["observation_id"] for it in first_body["items"]] == ["page-r-000", "page-r-001"]
    assert first_body["has_more"] is True
    cursor = first_body["next_cursor"]
    assert cursor

    late = client.post(
        "/api/v1/ingest/rainfall",
        json=[
            {
                **base,
                "observation_id": "page-late-001",
                "occurred_at": "2026-08-01T00:30:00+08:00",
                "received_at": "2026-08-01T10:00:00+08:00",
                "value": 99.0,
            }
        ],
    )
    assert late.status_code == 200

    seen: set[str] = set(it["observation_id"] for it in first_body["items"])
    pages = 0
    while cursor:
        nxt = client.get(
            "/api/v1/observations",
            params={"page_size": 2, "region_code": "330102", "cursor": cursor},
        )
        assert nxt.status_code == 200
        body = nxt.json()
        for it in body["items"]:
            assert it["observation_id"] not in seen
            seen.add(it["observation_id"])
        cursor = body["next_cursor"]
        pages += 1
        assert pages < 10

    assert "page-r-000" in seen
    assert "page-r-004" in seen
    assert "page-late-001" in seen


def test_cursor_invalidated_when_filters_change(client):
    initial = [
        {
            "observation_id": f"f-{i}",
            "region_code": "330102",
            "station_id": "S",
            "occurred_at": f"2026-08-01T0{i+1}:00:00+08:00",
            "received_at": "2026-08-01T09:00:00+08:00",
            "quality": "verified",
            "value": float(i),
            "unit": "mm",
        }
        for i in range(3)
    ]
    client.post("/api/v1/ingest/rainfall", json=initial)
    first = client.get(
        "/api/v1/observations", params={"page_size": 1, "region_code": "330102"}
    ).json()
    assert first["has_more"] is True
    cursor = first["next_cursor"]
    assert cursor
    changed = client.get(
        "/api/v1/observations",
        params={"page_size": 1, "region_code": "330100", "cursor": cursor},
    )
    assert changed.status_code == 400


def test_round3_correction_zero_observation_and_idempotent_redelivery(client):
    client.post(
        "/api/v1/ingest/rainfall",
        json=[
            {
                "observation_id": "rain-20260731-001",
                "region_code": "330102",
                "station_id": "ST-330102-01",
                "occurred_at": "2026-08-01T03:30:00+08:00",
                "received_at": "2026-08-01T03:35:00+08:00",
                "quality": "provisional",
                "value": 40.0,
                "unit": "mm",
            }
        ],
    )

    first = client.post(
        "/api/v1/corrections",
        json=_correction_json(
            "rain-20260731-003", "rain-20260731-001", 43.0
        ),
    )
    assert first.status_code == 200

    competing = client.post(
        "/api/v1/corrections",
        json=_correction_json(
            "rain-20260731-004", "rain-20260731-001", 41.0
        ),
    )
    assert competing.status_code == 409
    assert competing.json()["detail"]["current_head_observation_id"] == "rain-20260731-003"

    round3 = client.post(
        "/api/v1/corrections",
        json={
            **_correction_json(
                "rain-20260731-005", "rain-20260731-003", 43.5
            ),
            "corrects_observation_id": "rain-20260731-003",
            "expected_predecessor_id": "rain-20260731-003",
        },
    )
    assert round3.status_code == 200
    assert round3.json()["quality"] == "verified"

    zero = client.post(
        "/api/v1/ingest/rainfall",
        json=[
            {
                "observation_id": "rain-20260731-006",
                "region_code": "330102",
                "station_id": "ST-330102-01",
                "occurred_at": "2026-08-01T03:30:00+08:00",
                "received_at": "2026-08-01T09:45:00+08:00",
                "quality": "verified",
                "value": 0,
                "unit": "mm",
            }
        ],
    )
    assert zero.status_code == 200

    zero_row = client.get("/api/v1/observations/rain-20260731-006").json()
    assert zero_row["value"] == 0
    assert zero_row["value"] is not None
    assert zero_row["quality"] == "verified"

    event = client.get(
        "/api/v1/events", params={"region_code": "330102", "page_size": 5}
    ).json()
    assert len(event["items"]) == 1
    active = event["items"][0]
    chain_ids = [c["observation_id"] for c in active["explanation_chain"]]
    for oid in ("rain-20260731-001", "rain-20260731-003", "rain-20260731-005"):
        assert oid in chain_ids
    assert chain_ids.index("rain-20260731-001") < chain_ids.index("rain-20260731-003")
    assert chain_ids.index("rain-20260731-003") < chain_ids.index("rain-20260731-005")

    roles = {c["observation_id"]: c["role"] for c in active["explanation_chain"]}
    assert roles["rain-20260731-005"] == "primary"
    assert roles["rain-20260731-003"] == "lineage"
    assert roles["rain-20260731-001"] == "lineage"

    first_page = client.get(
        "/api/v1/observations",
        params={"page_size": 2, "region_code": "330102", "include_superseded": True},
    ).json()
    cursor = first_page["next_cursor"]
    page_one_ids = [it["observation_id"] for it in first_page["items"]]

    redeliver = client.post(
        "/api/v1/corrections",
        json={
            **_correction_json(
                "rain-20260731-005", "rain-20260731-003", 43.5
            ),
            "corrects_observation_id": "rain-20260731-003",
            "expected_predecessor_id": "rain-20260731-003",
        },
    )
    assert redeliver.status_code == 200
    assert "idempotent" in " ".join(redeliver.json().get("explanation", []))

    after_event = client.get(
        "/api/v1/events", params={"region_code": "330102", "page_size": 5}
    ).json()
    after_chain_ids = [c["observation_id"] for c in after_event["items"][0]["explanation_chain"]]
    assert after_chain_ids == chain_ids
    assert after_event["items"][0]["version"] == active["version"]

    second_page = client.get(
        "/api/v1/observations",
        params={
            "page_size": 2,
            "region_code": "330102",
            "include_superseded": True,
            "cursor": cursor,
        },
    ).json()
    page_two_ids = [it["observation_id"] for it in second_page["items"]]
    assert not (set(page_one_ids) & set(page_two_ids))

    all_seen = set(page_one_ids) | set(page_two_ids)
    while second_page["next_cursor"]:
        second_page = client.get(
            "/api/v1/observations",
            params={
                "page_size": 2,
                "region_code": "330102",
                "include_superseded": True,
                "cursor": second_page["next_cursor"],
            },
        ).json()
        ids = [it["observation_id"] for it in second_page["items"]]
        assert not (all_seen & set(ids))
        all_seen.update(ids)

    assert {"rain-20260731-001", "rain-20260731-003", "rain-20260731-005", "rain-20260731-006"} <= all_seen
