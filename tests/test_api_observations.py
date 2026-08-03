from __future__ import annotations


def _rainfall(obs_id: str, value, quality: str = "verified", occurred="2026-07-15T08:00:00+08:00"):
    return {
        "source_type": "rainfall",
        "observation_id": obs_id,
        "region_code": "330106",
        "occurred_at": occurred,
        "received_at": "2026-07-15T08:05:00+08:00",
        "station_id": "STA-001",
        "rainfall": value,
        "unit": "mm",
        "quality": quality,
    }


def test_ingest_and_get_observation(client):
    payload = {"items": [_rainfall("r1", 42.5, "verified")]}
    resp = client.post("/api/v1/observations/ingest", json=payload)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["accepted"] == 1
    assert body["duplicates"] == 0

    detail = client.get("/api/v1/observations/r1").json()
    assert detail["value"] == 42.5
    assert detail["quality"] == "verified"
    assert detail["unit"] == "mm"
    assert detail["occurred_at"].endswith("Z")
    assert detail["occurred_at"] == "2026-07-15T00:00:00Z"


def test_missing_rainfall_value_is_null(client):
    payload = {"items": [_rainfall("r-missing", None, "missing")]}
    resp = client.post("/api/v1/observations/ingest", json=payload)
    assert resp.status_code == 201
    detail = client.get("/api/v1/observations/r-missing").json()
    assert detail["value"] is None
    assert detail["quality"] == "missing"


def test_duplicate_is_idempotent(client):
    payload = {"items": [_rainfall("r1", 42.5)]}
    client.post("/api/v1/observations/ingest", json=payload)
    resp = client.post("/api/v1/observations/ingest", json=payload)
    assert resp.status_code == 201
    assert resp.json()["duplicates"] == 1
    assert resp.json()["accepted"] == 0


def test_conflicting_observation_id_rejected(client):
    client.post("/api/v1/observations/ingest", json={"items": [_rainfall("r1", 42.5)]})
    resp = client.post(
        "/api/v1/observations/ingest", json={"items": [_rainfall("r1", 99.9)]}
    )
    assert resp.status_code == 409


def test_correction_creates_new_record_preserving_original(client):
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [_rainfall("r1", 10.0, "provisional")]},
    )
    correction = _rainfall("r2", 12.0, "verified")
    correction["corrects_observation_id"] = "r1"
    resp = client.post(
        "/api/v1/observations/ingest", json={"items": [correction]}
    )
    assert resp.status_code == 201
    assert resp.json()["corrected"] == 1

    original = client.get("/api/v1/observations/r1").json()
    corrected = client.get("/api/v1/observations/r2").json()
    assert original["value"] == 10.0
    assert original["corrects_observation_id"] is None
    assert corrected["value"] == 12.0
    assert corrected["corrects_observation_id"] == "r1"


def test_correction_of_missing_returns_404(client):
    correction = _rainfall("r2", 12.0, "verified")
    correction["corrects_observation_id"] = "does-not-exist"
    resp = client.post("/api/v1/observations/ingest", json={"items": [correction]})
    assert resp.status_code == 404


def test_naive_datetime_rejected(client):
    bad = _rainfall("r1", 1.0)
    bad["occurred_at"] = "2026-07-15T08:00:00"
    resp = client.post("/api/v1/observations/ingest", json={"items": [bad]})
    assert resp.status_code == 422


def test_search_filters(client):
    client.post(
        "/api/v1/observations/ingest",
        json={
            "items": [
                _rainfall("r1", 1.0, occurred="2026-07-15T08:00:00+08:00"),
                {
                    "source_type": "water_level",
                    "observation_id": "w1",
                    "region_code": "330106",
                    "occurred_at": "2026-07-15T10:00:00+08:00",
                    "received_at": "2026-07-15T10:05:00+08:00",
                    "station_id": "R1",
                    "level": 5.86,
                    "unit": "m",
                    "quality": "provisional",
                },
            ]
        },
    )
    rainfall = client.get("/api/v1/observations", params={"source_type": "rainfall"}).json()
    assert len(rainfall["items"]) == 1
    assert rainfall["items"][0]["observation_id"] == "r1"

    by_region = client.get("/api/v1/observations", params={"region_code": "330106"}).json()
    assert len(by_region["items"]) == 2


def test_batch_id_must_be_unique(client):
    payload = {"batch_id": "b1", "items": [_rainfall("r1", 1.0)]}
    assert client.post("/api/v1/observations/ingest", json=payload).status_code == 201
    resp = client.post("/api/v1/observations/ingest", json=payload)
    assert resp.status_code == 409
