"""影响事件聚合：跨 UTC 日界、间隔分裂、null 与 0 区分、版本与解释链。"""
from __future__ import annotations


def _obs(oid, source, region, occurred, received, quality, value, unit, **kw):
    payload = {
        "observation_id": oid,
        "source_type": source,
        "region_code": region,
        "occurred_at": occurred,
        "received_at": received,
        "quality": quality,
        "value": value,
        "unit": unit,
    }
    payload.update(kw)
    return payload


def _rain(oid, region, occurred, value, quality="verified", received=None):
    return _obs(
        oid, "rainfall", region, occurred,
        received or occurred, quality, value, "mm",
    )


def test_cross_utc_day_boundary_same_event(client):
    obs = [
        _rain("r-day-1", "330102", "2026-07-31T23:59:00Z", "10"),
        _rain("r-day-2", "330102", "2026-08-01T00:01:00Z", "20"),
    ]
    client.post("/api/v1/observations/batch", json={"observations": obs})
    events = client.get("/api/v1/impact-events").json()["items"]
    assert len(events) == 1
    assert events[0]["window_start"] == "2026-07-31T23:59:00Z"
    assert events[0]["window_end"] == "2026-08-01T00:01:00Z"
    assert events[0]["peak_rainfall_mm"] == "20.000"


def test_gap_splits_into_two_events(client):
    obs = [
        _rain("r-gap-1", "330102", "2026-07-31T10:00:00Z", "10"),
        _rain("r-gap-2", "330102", "2026-07-31T16:00:00Z", "20"),  # 间隔 6h > 3h
    ]
    client.post("/api/v1/observations/batch", json={"observations": obs})
    events = client.get("/api/v1/impact-events").json()["items"]
    assert len(events) == 2
    assert all(e["version"] == 1 for e in events)


def test_null_and_zero_are_distinct(client):
    obs = [
        _rain("r-null-1", "330102", "2026-07-31T10:00:00Z", None, quality="missing"),
        _rain("r-zero-1", "330102", "2026-07-31T10:30:00Z", "0"),
    ]
    client.post("/api/v1/observations/batch", json={"observations": obs})
    event = client.get("/api/v1/impact-events").json()["items"][0]
    assert event["peak_rainfall_mm"] == "0.000"  # 0 是有效测量值，不被 null 替代

    obs2 = [_rain("r-null-2", "330106", "2026-07-31T10:00:00Z", None, quality="missing")]
    client.post("/api/v1/observations/batch", json={"observations": obs2})
    event2 = client.get(
        "/api/v1/impact-events", params={"region_code": "330106"}
    ).json()["items"][0]
    assert event2["peak_rainfall_mm"] is None  # 全部缺测 -> null，不伪造为 0


def test_same_occurred_different_received_deterministic(client):
    obs = [
        _rain("r-same-b", "330102", "2026-07-31T10:00:00Z", "10",
              received="2026-07-31T10:40:00Z"),
        _rain("r-same-a", "330102", "2026-07-31T10:00:00Z", "12",
              received="2026-07-31T10:05:00Z"),
    ]
    client.post("/api/v1/observations/batch", json={"observations": obs})
    event = client.get("/api/v1/impact-events").json()["items"][0]
    member_ids = [m["observation_id"] for m in event["explanation"]["members"]]
    assert member_ids == ["r-same-a", "r-same-b"]  # occurred 相同则按 id 排序
    assert event["updated_at"] == "2026-07-31T10:40:00Z"  # 成员最大 received_at


def test_explanation_chain_sorted_and_version_matches(client):
    obs = [
        _rain("r-3", "330102", "2026-07-31T12:00:00Z", "5", quality="provisional"),
        _rain("r-1", "330102", "2026-07-31T10:00:00Z", "15"),
        _rain("r-2", "330102", "2026-07-31T11:00:00Z", "25"),
    ]
    client.post("/api/v1/observations/batch", json={"observations": obs})
    event = client.get("/api/v1/impact-events").json()["items"][0]
    assert event["version"] == event["member_count"] == 3
    members = event["explanation"]["members"]
    assert [m["observation_id"] for m in members] == ["r-1", "r-2", "r-3"]
    assert event["peak_rainfall_mm"] == "25.000"
    assert event["best_quality"] == "verified"
    assert event["explanation"]["quality_priority"] == [
        "verified", "provisional", "suspect", "missing",
    ]
