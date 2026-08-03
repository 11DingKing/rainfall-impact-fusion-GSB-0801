from __future__ import annotations

from app.schemas.observation import RainfallInput, WaterLevelInput


def _rainfall(obs_id, idx):
    return RainfallInput(
        observation_id=obs_id,
        region_code="330106",
        occurred_at=f"2026-07-15T0{idx}:00:00+08:00",
        received_at=f"2026-07-15T0{idx}:05:00+08:00",
        station_id="STA",
        rainfall=float(idx),
        unit="mm",
        quality="verified",
    )


def _all_rainfall(client, count, limit=2):
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        resp = client.get("/api/v1/observations", params=params)
        assert resp.status_code == 200, resp.text
        page = resp.json()
        ids = [item["observation_id"] for item in page["items"]]
        # No duplicates within or across pages.
        assert len(ids) == len(set(ids))
        assert not (set(ids) & set(seen))
        seen.extend(ids)
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert pages <= count + 1
    return seen, pages


def test_observations_keyset_pagination_partitions_without_duplicates(client):
    items = [_rainfall(f"r{i:02d}", i + 1) for i in range(7)]
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [i.model_dump(mode="json") for i in items]},
    )
    seen, pages = _all_rainfall(client, len(items), limit=2)
    assert seen == [f"r{i:02d}" for i in range(7)]
    assert pages == 4


def test_keyset_cursor_is_bound_to_filters(client):
    client.post(
        "/api/v1/observations/ingest",
        json={
            "items": [
                _rainfall("r0", 1).model_dump(mode="json"),
                _rainfall("r1", 2).model_dump(mode="json"),
                WaterLevelInput(
                    observation_id="w0",
                    region_code="330106",
                    occurred_at="2026-07-15T02:00:00+08:00",
                    received_at="2026-07-15T02:05:00+08:00",
                    station_id="R",
                    level=5.0,
                    unit="m",
                    quality="provisional",
                ).model_dump(mode="json"),
            ]
        },
    )
    first = client.get(
        "/api/v1/observations",
        params={"limit": 1, "source_type": "rainfall"},
    ).json()
    assert [i["observation_id"] for i in first["items"]] == ["r0"]
    cursor = first["next_cursor"]
    assert cursor is not None

    mismatched = client.get(
        "/api/v1/observations",
        params={"limit": 1, "cursor": cursor, "source_type": "water_level"},
    )
    assert mismatched.status_code == 422
    assert mismatched.json()["code"] == "cursor_filter_mismatch"

    same_filter = client.get(
        "/api/v1/observations",
        params={"limit": 1, "cursor": cursor, "source_type": "rainfall"},
    ).json()
    assert [i["observation_id"] for i in same_filter["items"]] == ["r1"]


def test_late_inserted_record_does_not_duplicate_already_seen_page(client):
    items = [_rainfall(f"r{i:02d}", i + 1) for i in range(5)]
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [i.model_dump(mode="json") for i in items]},
    )

    first = client.get("/api/v1/observations", params={"limit": 2}).json()
    first_ids = [i["observation_id"] for i in first["items"]]
    assert first_ids == ["r00", "r01"]

    late = RainfallInput(
        observation_id="r-late",
        region_code="330106",
        occurred_at="2026-07-15T09:00:00+08:00",
        received_at="2026-07-15T09:30:00+08:00",
        station_id="STA",
        rainfall=99.0,
        unit="mm",
        quality="verified",
    )
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [late.model_dump(mode="json")]},
    )

    seen = list(first_ids)
    cursor = first["next_cursor"]
    while cursor:
        page = client.get(
            "/api/v1/observations", params={"limit": 2, "cursor": cursor}
        ).json()
        ids = [i["observation_id"] for i in page["items"]]
        assert not (set(ids) & set(seen))
        seen.extend(ids)
        cursor = page["next_cursor"]

    assert "r00" in seen and "r01" in seen
    assert "r-late" in seen
    assert len(seen) == len(set(seen))
    assert len(seen) == 6


def test_events_keyset_pagination(client):
    for region in ["330106", "330102", "330100"]:
        item = RainfallInput(
            observation_id=f"r-{region}",
            region_code=region,
            occurred_at="2026-07-15T07:30:00+08:00",
            received_at="2026-07-15T07:35:00+08:00",
            station_id="STA",
            rainfall=10.0,
            unit="mm",
            quality="verified",
        )
        client.post(
            "/api/v1/observations/ingest",
            json={"items": [item.model_dump(mode="json")]},
        )

    seen: list[str] = []
    cursor = None
    while True:
        params: dict = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = client.get("/api/v1/events", params=params).json()
        keys = [e["event_key"] for e in page["items"]]
        assert not (set(keys) & set(seen))
        seen.extend(keys)
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == sorted(seen)
    assert len(seen) == 3


def test_events_pagination_stable_after_recompute(client):
    item = RainfallInput(
        observation_id="r0",
        region_code="330106",
        occurred_at="2026-07-15T07:30:00+08:00",
        received_at="2026-07-15T07:35:00+08:00",
        station_id="STA",
        rainfall=10.0,
        unit="mm",
        quality="provisional",
    )
    client.post(
        "/api/v1/observations/ingest",
        json={"items": [item.model_dump(mode="json")]},
    )
    first = client.get("/api/v1/events", params={"limit": 1}).json()
    assert len(first["items"]) == 1
    key = first["items"][0]["event_key"]

    correction = RainfallInput(
        observation_id="r1",
        region_code="330106",
        occurred_at="2026-07-15T07:30:00+08:00",
        received_at="2026-07-15T09:30:00+08:00",
        station_id="STA",
        rainfall=43.0,
        unit="mm",
        quality="verified",
        expected_active_observation_id="r0",
    )
    item_body = correction.model_dump(mode="json")
    item_body.pop("corrects_observation_id", None)
    client.post(
        "/api/v1/observations/correct",
        json={
            "corrects_observation_id": "r0",
            "expected_active_observation_id": "r0",
            "item": item_body,
        },
    )

    # The event key is unchanged by the correction; paging to the end is stable.
    assert first["next_cursor"] is None
    after = client.get("/api/v1/events", params={"limit": 1}).json()
    assert after["items"][0]["event_key"] == key
    assert after["items"][0]["summary"]["rainfall_total_mm"] == 43.0
