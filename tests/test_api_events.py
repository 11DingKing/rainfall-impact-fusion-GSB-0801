from __future__ import annotations


def _full_batch():
    return {
        "items": [
            {
                "source_type": "rainfall",
                "observation_id": "rain-001",
                "region_code": "330106",
                "occurred_at": "2026-07-15T07:30:00+08:00",
                "received_at": "2026-07-15T07:35:00+08:00",
                "station_id": "STA-001",
                "rainfall": 42.5,
                "unit": "mm",
                "quality": "verified",
            },
            {
                "source_type": "rainfall",
                "observation_id": "rain-002",
                "region_code": "330106",
                "occurred_at": "2026-07-15T08:30:00+08:00",
                "received_at": "2026-07-15T08:35:00+08:00",
                "station_id": "STA-001",
                "rainfall": None,
                "unit": "mm",
                "quality": "missing",
            },
            {
                "source_type": "water_level",
                "observation_id": "wl-001",
                "region_code": "330106",
                "occurred_at": "2026-07-15T10:30:00+08:00",
                "received_at": "2026-07-15T10:32:00+08:00",
                "station_id": "RIV-001",
                "level": 5.86,
                "unit": "m",
                "quality": "provisional",
            },
            {
                "source_type": "field_report",
                "observation_id": "fr-001",
                "region_code": "330106",
                "occurred_at": "2026-07-15T11:00:00+08:00",
                "received_at": "2026-07-15T11:10:00+08:00",
                "report_type": "road_flooding",
                "severity": "warning",
            },
            {
                "source_type": "hazard_point",
                "observation_id": "hp-001",
                "region_code": "330106",
                "occurred_at": "2026-07-15T11:30:00+08:00",
                "received_at": "2026-07-15T11:35:00+08:00",
                "point_id": "HZP-001",
                "hazard_type": "slope",
                "status": "concern",
            },
        ]
    }


def test_seed_data_produces_single_impact_event(client):
    resp = client.post("/api/v1/observations/ingest", json=_full_batch())
    assert resp.status_code == 201, resp.text

    events = client.get("/api/v1/events").json()
    assert len(events["items"]) == 1
    assert events["next_cursor"] is None
    event = events["items"][0]
    assert event["region_code"] == "330106"
    assert event["event_key"] == "330106:2026-07-14T23"
    assert event["started_at"] == "2026-07-14T23:30:00Z"
    assert event["ended_at"] == "2026-07-15T03:30:00Z"
    assert event["version"] > 0


def test_event_summary_aggregates_four_types(client):
    client.post("/api/v1/observations/ingest", json=_full_batch())
    event = client.get("/api/v1/events/330106:2026-07-14T23").json()
    s = event["summary"]
    assert s["rainfall_total_mm"] == 42.5
    assert s["rainfall_max_mm"] == 42.5
    assert s["rainfall_count"] == 2
    assert s["water_level_max_m"] == 5.86
    assert s["water_level_latest_m"] == 5.86
    assert s["water_level_count"] == 1
    assert s["field_report_count"] == 1
    assert s["field_report_types"] == ["road_flooding"]
    assert s["hazard_point_count"] == 1
    assert s["hazard_point_types"] == ["slope"]
    assert s["best_quality"] == "verified"


def test_explanation_chain_orders_by_quality_then_time(client):
    client.post("/api/v1/observations/ingest", json=_full_batch())
    event = client.get("/api/v1/events/330106:2026-07-14T23").json()
    explanation = event["explanation"]
    assert len(explanation) == 5
    ranks = [e["quality_rank"] for e in explanation]
    assert ranks == sorted(ranks, reverse=True)
    first = explanation[0]
    assert first["quality"] == "verified"
    assert first["is_active"] is True
    missing = next(e for e in explanation if e["observation_id"] == "rain-002")
    assert missing["value"] is None
    assert missing["quality"] == "missing"


def test_event_detail_not_found(client):
    resp = client.get("/api/v1/events/nope")
    assert resp.status_code == 404


def test_events_filter_by_region(client):
    client.post("/api/v1/observations/ingest", json=_full_batch())
    resp = client.get("/api/v1/events", params={"region_code": "999999"})
    assert resp.json()["items"] == []
    assert resp.json()["next_cursor"] is None
