from __future__ import annotations

from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ingest_rainfall_and_fetch_event(client):
    payload = [
        {
            "observation_id": "api-r1",
            "region_code": "350200",
            "station_id": "S1",
            "occurred_at": datetime(2026, 8, 1, 9, 0, tzinfo=CST).isoformat(),
            "received_at": datetime(2026, 8, 1, 9, 5, tzinfo=CST).isoformat(),
            "quality": "verified",
            "value": 42.5,
            "unit": "mm",
        },
        {
            "observation_id": "api-r2",
            "region_code": "350200",
            "station_id": "S1",
            "occurred_at": datetime(2026, 8, 1, 10, 0, tzinfo=CST).isoformat(),
            "received_at": datetime(2026, 8, 1, 10, 7, tzinfo=CST).isoformat(),
            "quality": "missing",
            "value": None,
            "unit": "mm",
        },
    ]
    resp = client.post("/api/v1/ingest/rainfall", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["succeeded"] == 2
    assert body["failed"] == 0

    obs = client.get("/api/v1/observations/api-r2").json()
    assert obs["value"] is None
    assert obs["quality"] == "missing"
    occurred_at = obs["occurred_at"]
    assert occurred_at.endswith("+00:00") or occurred_at.endswith("Z")

    events = client.get("/api/v1/events").json()
    assert len(events["items"]) == 1
    event_key = events["items"][0]["event_key"]
    detail = client.get(f"/api/v1/events/{event_key}").json()
    assert detail["evidence_count"] == 2
    roles = {e["observation_id"]: e["role"] for e in detail["evidences"]}
    assert roles["api-r1"] == "primary"
    assert roles["api-r2"] == "supporting"


def test_naive_datetime_rejected_by_api(client):
    payload = [
        {
            "observation_id": "bad-1",
            "region_code": "350200",
            "station_id": "S1",
            "occurred_at": "2026-08-01T09:00:00",
            "received_at": "2026-08-01T09:05:00+08:00",
            "quality": "verified",
            "value": 1.0,
            "unit": "mm",
        }
    ]
    resp = client.post("/api/v1/ingest/rainfall", json=payload)
    assert resp.status_code == 422


def test_search_filter(client):
    base = {
        "region_code": "350200",
        "station_id": "S1",
        "occurred_at": datetime(2026, 8, 1, 9, 0, tzinfo=CST).isoformat(),
        "received_at": datetime(2026, 8, 1, 9, 5, tzinfo=CST).isoformat(),
        "quality": "verified",
        "value": 1.0,
        "unit": "mm",
    }
    client.post("/api/v1/ingest/rainfall", json=[{**base, "observation_id": "f1"}])
    resp = client.get("/api/v1/observations", params={"source_type": "rainfall"})
    assert resp.status_code == 200
    body = resp.json()
    assert any(o["observation_id"] == "f1" for o in body["items"])


def test_openapi_available(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    assert "paths" in resp.json()
