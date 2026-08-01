"""Keyset cursor 分页：带筛选指纹；翻页中途插入迟到数据不重复、不漏。"""
from __future__ import annotations


def _obs(oid, region, occurred, value="1.0"):
    return {
        "observation_id": oid,
        "source_type": "rainfall",
        "region_code": region,
        "occurred_at": occurred,
        "received_at": occurred,
        "quality": "verified",
        "value": value,
        "unit": "mm",
    }


def _post(client, observations):
    resp = client.post("/api/v1/observations/batch", json={"observations": observations})
    assert resp.status_code == 200, resp.text


def _page(client, path, params):
    resp = client.get(path, params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_observation_keyset_no_duplicate_no_miss(client):
    hours = [f"2026-07-31T{h:02d}:00:00Z" for h in (10, 11, 12, 13, 14, 15, 16)]
    _post(client, [_obs(f"k-{i}", "330102", t) for i, t in enumerate(hours)])

    params = {"region_code": "330102", "limit": 3}
    p1 = _page(client, "/api/v1/observations", params)
    assert [o["observation_id"] for o in p1["items"]] == ["k-0", "k-1", "k-2"]

    # 翻页中途插入迟到观测：一条落在已翻过的区间，一条落在未翻区间
    _post(
        client,
        [
            _obs("k-late-behind", "330102", "2026-07-31T11:30:00Z"),
            _obs("k-late-ahead", "330102", "2026-07-31T15:30:00Z"),
        ],
    )

    p2 = _page(client, "/api/v1/observations", {**params, "cursor": p1["next_cursor"]})
    assert [o["observation_id"] for o in p2["items"]] == ["k-3", "k-4", "k-5"]
    p3 = _page(client, "/api/v1/observations", {**params, "cursor": p2["next_cursor"]})
    assert [o["observation_id"] for o in p3["items"]] == ["k-late-ahead", "k-6"]
    assert p3["next_cursor"] is None

    seen = [o["observation_id"] for p in (p1, p2, p3) for o in p["items"]]
    assert len(seen) == len(set(seen))  # 已翻过的记录不重复（k-late-behind 不重发）
    assert set(seen) == {f"k-{i}" for i in range(7)} | {"k-late-ahead"}  # 后续记录不漏


def test_event_keyset_survives_reaggregation(client):
    _post(
        client,
        [
            _obs("e1-a", "330102", "2026-07-31T10:00:00Z"),
            _obs("e2-a", "330102", "2026-07-31T20:00:00Z"),
            _obs("e3-a", "330102", "2026-08-01T10:00:00Z"),
        ],
    )
    params = {"limit": 2}
    p1 = _page(client, "/api/v1/impact-events", params)
    assert len(p1["items"]) == 2
    e1, e2_old = p1["items"]
    assert e1["window_start"] == "2026-07-31T10:00:00Z"
    assert e2_old["window_start"] == "2026-07-31T20:00:00Z"

    # 翻页中途：迟到观测触发聚合重算 —— 一条延长已翻过的事件 E1（向后），
    # 一条延长 cursor 处的事件 E2（向前延伸，换新 event_id）
    _post(
        client,
        [
            _obs("e1-b", "330102", "2026-07-31T10:30:00Z"),
            _obs("e2-b", "330102", "2026-07-31T20:30:00Z"),
        ],
    )

    p2 = _page(client, "/api/v1/impact-events", {**params, "cursor": p1["next_cursor"]})
    assert len(p2["items"]) == 2
    e2_new, e3 = p2["items"]
    # E2 重算后的新版本（新 event_id、window_end 前移）被送达，旧版本不重复
    assert e2_new["event_id"] != e2_old["event_id"]
    assert e2_new["window_end"] == "2026-07-31T20:30:00Z"
    assert e2_new["version"] == 2
    assert e3["window_start"] == "2026-08-01T10:00:00Z"
    assert p2["next_cursor"] is None

    seen = [e["event_id"] for p in (p1, p2) for e in p["items"]]
    assert len(seen) == len(set(seen))  # 无重复（E1 重算后落在 cursor 前，未重发）


def test_cursor_filter_fingerprint_enforced(client):
    _post(
        client,
        [
            _obs("f-1", "330102", "2026-07-31T10:00:00Z"),
            _obs("f-2", "330102", "2026-07-31T11:00:00Z"),
        ],
    )
    p1 = _page(client, "/api/v1/observations", {"region_code": "330102", "limit": 1})
    cursor = p1["next_cursor"]
    assert cursor

    # 同组筛选条件：cursor 可继续使用
    ok = client.get(
        "/api/v1/observations", params={"region_code": "330102", "limit": 1, "cursor": cursor}
    )
    assert ok.status_code == 200
    assert [o["observation_id"] for o in ok.json()["items"]] == ["f-2"]

    # 换 region：拒绝
    other_region = client.get(
        "/api/v1/observations", params={"region_code": "330106", "cursor": cursor}
    )
    assert other_region.status_code == 400
    assert other_region.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"

    # 追加 quality 条件：同样拒绝
    extra_filter = client.get(
        "/api/v1/observations",
        params={"region_code": "330102", "quality": "missing", "cursor": cursor},
    )
    assert extra_filter.status_code == 400
    assert extra_filter.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"

    # 事件列表同样强制指纹
    pe = _page(client, "/api/v1/impact-events", {"region_code": "330102", "limit": 1})
    if pe["next_cursor"]:
        bad = client.get(
            "/api/v1/impact-events",
            params={"region_code": "330106", "cursor": pe["next_cursor"]},
        )
        assert bad.status_code == 400
        assert bad.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"


def test_cursor_invalid(client):
    resp = client.get("/api/v1/observations", params={"cursor": "not-a-cursor"})
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "CURSOR_INVALID"
    resp = client.get("/api/v1/impact-events", params={"cursor": "not-a-cursor"})
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "CURSOR_INVALID"
