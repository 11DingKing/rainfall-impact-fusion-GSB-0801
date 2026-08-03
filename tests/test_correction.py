"""修正链：有效前驱条件、并发单胜者、稳定冲突码、rejected 记录保留。"""
from __future__ import annotations

import json
import threading

from app.seed import SEED_OBSERVATIONS

CODE = "CORRECTION_PRECONDITION_FAILED"


def _c003():
    return {
        "observation_id": "rain-20260731-003",
        "source_type": "rainfall",
        "region_code": "330102",
        "occurred_at": "2026-08-01T03:30:00+08:00",
        "received_at": "2026-08-01T09:30:00+08:00",
        "quality": "verified",
        "value": "43.0",
        "unit": "mm",
        "corrects": "rain-20260731-001",
        "detail": "迟到修正 43.0mm",
    }


def _c004():
    c = _c003()
    c.update(
        {
            "observation_id": "rain-20260731-004",
            "value": "41.0",
            "detail": "竞争修正 41.0mm",
        }
    )
    return c


def _ingest(client, observations):
    return client.post("/api/v1/observations/batch", json={"observations": observations})


def _event(client):
    return client.get("/api/v1/impact-events").json()["items"][0]


def _roles(event):
    return {m["observation_id"]: m["role"] for m in event["explanation"]["members"]}


def test_correction_precondition_single_winner(client):
    _ingest(client, SEED_OBSERVATIONS)
    r3 = _ingest(client, [_c003()])
    assert r3.status_code == 200, r3.text
    event = _event(client)
    assert event["version"] == 6
    assert event["peak_rainfall_mm"] == "43.000"

    r4 = _ingest(client, [_c004()])
    assert r4.status_code == 409
    assert r4.json()["detail"]["code"] == CODE

    # 失败请求被保留为 rejected 记录，而非静默丢弃/覆盖
    o4 = client.get("/api/v1/observations/rain-20260731-004").json()
    assert o4["correction_status"] == "rejected"
    assert o4["conflict_code"] == CODE
    assert o4["value"] == "41.000"

    # 原观测不被覆盖，corrected_by 只指向被接受的修正
    o1 = client.get("/api/v1/observations/rain-20260731-001").json()
    assert o1["value"] == "42.500"
    assert o1["corrected_by"] == "rain-20260731-003"

    # 解释链三态：effective / superseded / rejected_correction
    event = _event(client)
    assert event["version"] == 7  # rejected 记录也是事件成员（证据留痕）
    assert event["peak_rainfall_mm"] == "43.000"  # rejected 不参与峰值
    roles = _roles(event)
    assert roles["rain-20260731-001"] == "superseded"
    assert roles["rain-20260731-003"] == "effective"
    assert roles["rain-20260731-004"] == "rejected_correction"


def test_rejected_correction_replay_is_stable(client):
    _ingest(client, SEED_OBSERVATIONS)
    _ingest(client, [_c003()])
    first = _ingest(client, [_c004()])
    second = _ingest(client, [_c004()])
    assert first.status_code == second.status_code == 409
    assert first.json()["detail"]["code"] == second.json()["detail"]["code"] == CODE
    obs = client.get("/api/v1/observations", params={"limit": 1000}).json()["items"]
    assert sum(1 for o in obs if o["observation_id"] == "rain-20260731-004") == 1


def test_chain_extension_targets_new_head(client):
    _ingest(client, SEED_OBSERVATIONS)
    _ingest(client, [_c003()])
    c5 = _c003()
    c5.update(
        {
            "observation_id": "rain-20260731-005",
            "value": "44.5",
            "corrects": "rain-20260731-003",  # 指向当前有效链头 -> 接受
        }
    )
    r = _ingest(client, [c5])
    assert r.status_code == 200, r.text
    event = _event(client)
    assert event["peak_rainfall_mm"] == "44.500"
    roles = _roles(event)
    assert roles["rain-20260731-003"] == "superseded"
    assert roles["rain-20260731-005"] == "effective"


def test_correcting_rejected_record_is_rejected(client):
    _ingest(client, SEED_OBSERVATIONS)
    _ingest(client, [_c003()])
    _ingest(client, [_c004()])
    c6 = _c003()
    c6.update({"observation_id": "rain-20260731-006", "corrects": "rain-20260731-004"})
    r = _ingest(client, [c6])
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == CODE


def test_concurrent_competing_corrections(client):
    """003 与 004 并发竞争同一前驱：恰好一个 accepted，另一个稳定 409。"""
    _ingest(client, SEED_OBSERVATIONS)
    barrier = threading.Barrier(2)
    outcomes: dict[str, int] = {}

    def submit(key, payload):
        barrier.wait(timeout=10)
        resp = _ingest(client, [payload])
        for _ in range(2):  # 偶发 SQLite 锁等待导致的 5xx 才重试
            if resp.status_code < 500:
                break
            resp = _ingest(client, [payload])
        outcomes[key] = resp.status_code

    threads = [
        threading.Thread(target=submit, args=("003", _c003())),
        threading.Thread(target=submit, args=("004", _c004())),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert sorted(outcomes.values()) == [200, 409]

    # 原观测不被覆盖；两条修正都在库中，一 accepted 一 rejected
    o1 = client.get("/api/v1/observations/rain-20260731-001").json()
    assert o1["value"] == "42.500"
    s3 = client.get("/api/v1/observations/rain-20260731-003").json()["correction_status"]
    s4 = client.get("/api/v1/observations/rain-20260731-004").json()["correction_status"]
    assert sorted([s3, s4]) == ["accepted", "rejected"]

    event = _event(client)
    roles = _roles(event)
    winner = "rain-20260731-003" if s3 == "accepted" else "rain-20260731-004"
    loser = "rain-20260731-004" if s3 == "accepted" else "rain-20260731-003"
    assert roles["rain-20260731-001"] == "superseded"
    assert roles[winner] == "effective"
    assert roles[loser] == "rejected_correction"
    assert event["peak_rainfall_mm"] == ("43.000" if s3 == "accepted" else "41.000")


def _c005():
    c = _c003()
    c.update(
        {
            "observation_id": "rain-20260731-005",
            "value": "44.5",
            "received_at": "2026-08-01T10:05:00+08:00",
            "corrects": "rain-20260731-003",
            "detail": "对获胜链头的再修正 44.5mm",
        }
    )
    return c


def _c006():
    return {
        "observation_id": "rain-20260731-006",
        "source_type": "rainfall",
        "region_code": "330102",
        "occurred_at": "2026-08-01T04:10:00+08:00",
        "received_at": "2026-08-01T04:15:00+08:00",
        "quality": "verified",
        "value": "0",
        "unit": "mm",
        "detail": "实测无降雨（0 不是缺测）",
    }


def test_redelivery_does_not_drift(client):
    """重复投递获胜修正：聚合、链头、页序均不漂移；0 与 missing 保持可区分。"""
    _ingest(client, SEED_OBSERVATIONS)
    assert _ingest(client, [_c003()]).status_code == 200
    assert _ingest(client, [_c004()]).status_code == 409
    assert _ingest(client, [_c005()]).status_code == 200
    assert _ingest(client, [_c006()]).status_code == 200

    # 0 与 missing 继续可区分
    o6 = client.get("/api/v1/observations/rain-20260731-006").json()
    assert o6["value"] == "0.000" and o6["quality"] == "verified"
    o2 = client.get("/api/v1/observations/rain-20260731-002").json()
    assert o2["value"] is None and o2["quality"] == "missing"

    # 解释链完整保留 001、获胜修正 003、005
    event = _event(client)
    assert event["version"] == 9
    assert event["peak_rainfall_mm"] == "44.500"  # 0 是有效值但不拉低峰值，null 不参与
    roles = _roles(event)
    assert roles["rain-20260731-001"] == "superseded"
    assert roles["rain-20260731-003"] == "superseded"
    assert roles["rain-20260731-004"] == "rejected_correction"
    assert roles["rain-20260731-005"] == "effective"
    assert roles["rain-20260731-006"] == "effective"

    # 链头：003 -> 005，005 无后继
    assert (
        client.get("/api/v1/observations/rain-20260731-003").json()["corrected_by"]
        == "rain-20260731-005"
    )
    assert (
        client.get("/api/v1/observations/rain-20260731-005").json()["corrected_by"] is None
    )

    def full_pages():
        pages, cursor = [], None
        while True:
            params = {"region_code": "330102", "limit": 3}
            if cursor:
                params["cursor"] = cursor
            page = client.get("/api/v1/observations", params=params).json()
            pages.append([o["observation_id"] for o in page["items"]])
            cursor = page["next_cursor"]
            if cursor is None:
                return pages

    def event_snapshot():
        return json.dumps(_event(client), sort_keys=True, ensure_ascii=False)

    pages_before = full_pages()
    assert pages_before == [
        ["rain-20260731-001", "rain-20260731-003", "rain-20260731-004"],
        ["rain-20260731-005", "rain-20260731-006", "rain-20260731-002"],
        ["river-20260731-001", "rpt-20260731-001", "hz-20260731-001"],
    ]
    snapshot_before = event_snapshot()

    # 重复投递 005（幂等）
    again = _ingest(client, [_c005()])
    assert again.status_code == 200
    body = again.json()
    assert body["created"] == 0 and body["duplicates"] == 1 and body["rejected"] == 0

    # 聚合、链头、页序零漂移
    assert event_snapshot() == snapshot_before
    assert full_pages() == pages_before
    assert (
        client.get("/api/v1/observations/rain-20260731-003").json()["corrected_by"]
        == "rain-20260731-005"
    )
