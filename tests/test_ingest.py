"""接入 API：幂等、冲突、修正链、事务原子性、时区校验、检索过滤。"""
from __future__ import annotations

import copy

from app.seed import SEED_OBSERVATIONS


def _ingest(client, observations, batch_id=None):
    payload = {"observations": observations}
    if batch_id:
        payload["batch_id"] = batch_id
    return client.post("/api/v1/observations/batch", json=payload)


def test_ingest_seed_creates_single_event(client):
    resp = _ingest(client, SEED_OBSERVATIONS, batch_id="seed-1")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] == 5
    assert body["duplicates"] == 0
    assert len(body["event_ids"]) == 1

    event = client.get(f"/api/v1/impact-events/{body['event_ids'][0]}").json()
    assert event["version"] == 5
    assert event["member_count"] == 5
    assert event["peak_rainfall_mm"] == "42.500"
    assert event["max_water_level_m"] == "5.860"
    assert event["best_quality"] == "verified"
    # 跨 UTC 日界：窗口从 7-31 (UTC) 跨到 8-01 (UTC)
    assert event["window_start"] == "2026-07-31T19:30:00Z"
    assert event["window_end"] == "2026-08-01T00:00:00Z"


def test_reingest_is_idempotent(client):
    first = _ingest(client, SEED_OBSERVATIONS).json()
    second = _ingest(client, SEED_OBSERVATIONS).json()
    assert second["created"] == 0
    assert second["duplicates"] == 5
    assert second["event_ids"] == first["event_ids"]

    events = client.get("/api/v1/impact-events", params={"limit": 1000}).json()["items"]
    assert len(events) == 1
    assert events[0]["version"] == 5


def test_same_id_different_content_conflict_keeps_original(client):
    _ingest(client, SEED_OBSERVATIONS)
    tampered = copy.deepcopy(SEED_OBSERVATIONS[0])
    tampered["value"] = "99.9"
    resp = _ingest(client, [tampered])
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "ID_CONFLICT"

    original = client.get("/api/v1/observations/rain-20260731-001").json()
    assert original["value"] == "42.500"  # 原记录未被覆盖
    events = client.get("/api/v1/impact-events").json()["items"]
    assert events[0]["version"] == 5  # 聚合结果未变


def test_correction_appends_without_overwriting(client):
    _ingest(client, SEED_OBSERVATIONS)
    correction = {
        "observation_id": "river-20260731-002",
        "source_type": "water_level",
        "region_code": "330102",
        "occurred_at": "2026-08-01T05:00:00+08:00",
        "received_at": "2026-08-01T05:20:00+08:00",
        "quality": "verified",
        "value": "5.97",
        "unit": "m",
        "corrects": "river-20260731-001",
        "detail": "复核后修正水位",
    }
    resp = _ingest(client, [correction])
    assert resp.status_code == 200, resp.text

    events = client.get("/api/v1/impact-events").json()["items"]
    assert len(events) == 1
    event = events[0]
    assert event["version"] == 6  # 版本 = 成员数，随修正单调递增
    assert event["max_water_level_m"] == "5.970"  # 峰值采用修正值

    original = client.get("/api/v1/observations/river-20260731-001").json()
    assert original["value"] == "5.860"  # 原记录保留
    assert original["corrected_by"] == "river-20260731-002"

    roles = {m["observation_id"]: m["role"] for m in event["explanation"]["members"]}
    assert roles["river-20260731-001"] == "superseded"
    assert roles["river-20260731-002"] == "effective"


def test_naive_datetime_rejected(client):
    bad = copy.deepcopy(SEED_OBSERVATIONS[0])
    bad["observation_id"] = "rain-naive-001"
    bad["occurred_at"] = "2026-08-01T03:30:00"  # 无时区
    resp = _ingest(client, [bad])
    assert resp.status_code == 422


def test_batch_failure_rolls_back_everything(client):
    good = copy.deepcopy(SEED_OBSERVATIONS[0])
    good["observation_id"] = "rain-atomic-001"
    bad = copy.deepcopy(SEED_OBSERVATIONS[0])
    bad["observation_id"] = "rain-atomic-002"
    bad["unit"] = "inch"  # 不支持的单位 -> 批次中途失败
    resp = _ingest(client, [good, bad])
    assert resp.status_code == 422, resp.text
    # 不留半套数据：观测与聚合都为空
    assert client.get("/api/v1/observations").json()["items"] == []
    assert client.get("/api/v1/impact-events").json()["items"] == []


def test_text_source_with_value_rejected(client):
    bad = copy.deepcopy(SEED_OBSERVATIONS[3])
    bad["observation_id"] = "rpt-bad-001"
    bad["value"] = "3"
    resp = _ingest(client, [bad])
    assert resp.status_code == 422


def test_timezone_normalized_to_utc(client):
    _ingest(client, SEED_OBSERVATIONS)
    obs = client.get("/api/v1/observations/rain-20260731-001").json()
    assert obs["occurred_at"] == "2026-07-31T19:30:00Z"
    assert obs["received_at"] == "2026-07-31T19:38:00Z"


def test_list_filters(client):
    _ingest(client, SEED_OBSERVATIONS)
    rain = client.get("/api/v1/observations", params={"source_type": "rainfall"}).json()["items"]
    assert len(rain) == 2
    missing = client.get("/api/v1/observations", params={"quality": "missing"}).json()["items"]
    assert [o["observation_id"] for o in missing] == ["rain-20260731-002"]
    ranged = client.get(
        "/api/v1/observations",
        params={"occurred_from": "2026-07-31T21:00:00Z", "occurred_to": "2026-07-31T23:00:00Z"},
    ).json()["items"]
    assert [o["observation_id"] for o in ranged] == ["river-20260731-001", "rpt-20260731-001"]
    empty = client.get("/api/v1/observations", params={"region_code": "000000"}).json()["items"]
    assert empty == []


def test_openapi_available(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    paths = resp.json()["paths"]
    assert "/api/v1/observations/batch" in paths
    assert "/api/v1/impact-events" in paths
