"""Keyset 游标分页测试：翻页途中插入迟到记录并触发重算，不重复、不漏项。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import get_session
from app.db_base import Base
from app.main import app
from app import models  # noqa: F401

REGION = "330103"


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Maker = sessionmaker(bind=engine, expire_on_commit=False)

    def _override():
        s = Maker()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_session] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


def _obs(occurred: str, received: str, value: float, ext: str) -> dict:
    return {
        "source_type": "rainfall", "region_code": REGION,
        "occurred_at": occurred, "received_at": received,
        "quality": "verified", "value": value, "unit": "mm",
        "external_id": ext,
    }


def _seed_observations(client, n: int):
    obs = []
    for i in range(n):
        hh = 0 + i
        obs.append(_obs(
            f"2026-08-{1 + i:02d}T{8:02d}:00:00+08:00",
            f"2026-08-{1 + i:02d}T{8:02d}:{i:02d}:00+08:00",
            float(i), f"obs-{i:03d}",
        ))
    r = client.post("/observations", json={"observations": obs})
    assert r.status_code == 201


def _drain_observations(client, page_size, inject_after=None, inject_payload=None):
    """翻遍所有页，返回收集到的 (observation_id, external_id) 列表（保持顺序）。

    在翻到第 ``inject_after`` 页后插入迟到记录（触发重算），验证不影响已翻/未翻项。
    """
    seen = []
    cursor = None
    page_idx = 0
    while True:
        params = {"region_code": REGION, "page_size": page_size}
        if cursor:
            params["cursor"] = cursor
        r = client.get("/observations", params=params)
        assert r.status_code == 200
        body = r.json()
        seen.extend((item["observation_id"], item["external_id"])
                    for item in body["items"])
        page_idx += 1
        if inject_after is not None and page_idx == inject_after and inject_payload:
            assert client.post("/observations",
                               json={"observations": inject_payload}).status_code == 201
        cursor = body["next_cursor"]
        if cursor is None:
            break
    return seen


def test_observations_pagination_covers_all_without_dup(client):
    _seed_observations(client, 10)
    seen = _drain_observations(client, page_size=3)
    assert len(seen) == 10
    ids = [oid for oid, _ in seen]
    assert len(set(ids)) == 10  # 无重复


def test_late_record_insert_midway_no_dup_no_miss(client):
    _seed_observations(client, 10)
    # 迟到记录：received_at 落在很早（会排在已翻过的位置之前）。
    late_early = _obs("2026-07-31T08:00:00+08:00", "2026-07-31T08:00:00+08:00",
                      99.0, "late-early")
    # 迟到记录：received_at 很晚（排在尚未翻到的尾部）。
    late_late = _obs("2026-09-01T08:00:00+08:00", "2026-09-01T08:00:00+08:00",
                     88.0, "late-late")

    seen = _drain_observations(
        client, page_size=3, inject_after=1,
        inject_payload=[late_early, late_late],
    )
    ids = [oid for oid, _ in seen]
    exts = [e for _, e in seen]
    assert len(set(ids)) == len(ids)  # 绝无重复
    # 已翻过的早位置迟到记录不会被回捞（不倒灌）。
    assert "late-early" not in exts
    # 尾部迟到记录会被后续页自然翻到（不漏项）。
    assert "late-late" in exts
    # 原始 10 条全部覆盖。
    assert {f"obs-{i:03d}" for i in range(10)} <= set(exts)


def test_cursor_bound_to_filters(client):
    _seed_observations(client, 5)
    # 取第一页（带 region 过滤）拿到 cursor。
    r = client.get("/observations", params={"region_code": REGION, "page_size": 2})
    cursor = r.json()["next_cursor"]
    assert cursor
    # 换筛选条件复用旧 cursor → 400 invalid_cursor。
    bad = client.get("/observations",
                     params={"region_code": REGION, "source_type": "water_level",
                             "cursor": cursor, "page_size": 2})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_cursor"


# ---- 影响事件分页（按 event_key 边界，重算稳健） ----

def _event(region, occurred, received, value, ext):
    return {
        "source_type": "rainfall", "region_code": region,
        "occurred_at": occurred, "received_at": received,
        "quality": "verified", "value": value, "unit": "mm",
        "external_id": ext,
    }


def test_impact_events_pagination_by_key_no_dup_after_recompute(client):
    # 造 6 个不同 UTC 日 → 6 个 event_key。
    obs = []
    for i in range(6):
        obs.append(_event(REGION,
                          f"2026-08-{1 + i:02d}T08:00:00+08:00",
                          f"2026-08-{1 + i:02d}T08:05:00+08:00",
                          float(i + 1), f"ev-{i:03d}"))
    assert client.post("/observations", json={"observations": obs}).status_code == 201

    seen_keys = []
    cursor = None
    page_idx = 0
    while True:
        params = {"region_code": REGION, "page_size": 2}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/impact-events", params=params).json()
        seen_keys.extend(it["event_key"] for it in body["items"])
        page_idx += 1
        # 翻到第 1 页后，向一个**已翻过**的 event_key 追加迟到记录 → 触发该 key 重算。
        if page_idx == 1:
            first_key_day = "2026-08-01"  # ev-000 所在 UTC 日（08:00+08 => 00:00Z）
            late = _event(REGION, "2026-08-01T09:00:00+08:00",
                          "2026-08-01T20:00:00+08:00", 50.0, "late-recompute")
            assert client.post("/observations",
                               json={"observations": [late]}).status_code == 201
        cursor = body["next_cursor"]
        if cursor is None:
            break

    # 6 个 key，翻页无重复、无遗漏（重算改变内容但不改 key 排序位置）。
    assert len(seen_keys) == len(set(seen_keys))
    assert len(set(seen_keys)) == 6


def test_replay_correction_midway_page_order_and_aggregation_stable(client):
    """用第 2 轮 cursor 继续翻页并重复投递 005：聚合、链头、页序都不漂移。

    造多个 region（各成一个 event_key）以产生多页；建立 001→003（第 2 轮获胜链头）
    →005 的修正链；拿到第 1 页 cursor 后，重复投递 005（幂等），再用该 cursor 续翻，
    断言页序与已重算 key 的聚合、有效链头均不变。
    """
    corr_region = "330102"

    # 6 个 region → 6 个 event_key，保证分页有多页。
    obs = [_event(f"R{i:03d}", "2026-08-01T08:00:00+08:00",
                  "2026-08-01T08:05:00+08:00", float(i + 1), f"ev-{i:03d}")
           for i in range(6)]
    # 修正链所在 region：001 原始记录。
    obs.append(_event(corr_region, "2026-08-01T03:30:00+08:00",
                      "2026-08-01T03:35:00+08:00", 40.0, "rain-20260731-001"))
    assert client.post("/observations", json={"observations": obs}).status_code == 201

    def _corr(ext, val, recv, pred, expect):
        return {"predecessor_external_id": pred,
                "expected_predecessor_external_id": expect,
                "correction": _event(corr_region, "2026-08-01T03:30:00+08:00",
                                      recv, val, ext)}

    # 第 2 轮获胜链头 003。
    assert client.post("/corrections", json=_corr(
        "rain-20260731-003", 43.0, "2026-08-01T09:30:00+08:00",
        "rain-20260731-001", "rain-20260731-001")).status_code == 201
    # 第 3 轮 005 修正获胜链头 003。
    assert client.post("/corrections", json=_corr(
        "rain-20260731-005", 45.0, "2026-08-01T10:30:00+08:00",
        "rain-20260731-001", "rain-20260731-003")).status_code == 201

    # 全量翻一遍作为基准页序。
    def drain(inject=None):
        keys, cursor, idx = [], None, 0
        while True:
            params = {"page_size": 2}
            if cursor:
                params["cursor"] = cursor
            body = client.get("/impact-events", params=params).json()
            keys.extend(it["event_key"] for it in body["items"])
            idx += 1
            if inject and idx == 1:
                inject()
            cursor = body["next_cursor"]
            if cursor is None:
                break
        return keys

    baseline_keys = drain()

    # 记录修正 region 的有效链头/聚合基准。
    def corr_event():
        return next(it for it in
                    client.get("/impact-events",
                               params={"region_code": corr_region}).json()["items"])
    ev_before = corr_event()
    head_before = ev_before["summary"]["max_rainfall_mm"]
    hash_before = ev_before["content_hash"]

    # 第 2 页 cursor：先取第 1 页拿 cursor。
    first = client.get("/impact-events", params={"page_size": 2}).json()
    round2_cursor = first["next_cursor"]
    assert round2_cursor

    # 用第 2 轮 cursor 续翻，并在翻页中重复投递 005（幂等重放）。
    def replay_005():
        r = client.post("/corrections", json=_corr(
            "rain-20260731-005", 45.0, "2026-08-01T10:30:00+08:00",
            "rain-20260731-001", "rain-20260731-003"))
        assert r.status_code == 201
        assert r.json()["replayed"] is True  # 幂等 no-op

    replay_005()  # 重复投递
    seen = [it["event_key"] for it in first["items"]]
    cursor = round2_cursor
    while cursor:
        body = client.get("/impact-events", params={"page_size": 2, "cursor": cursor}).json()
        seen.extend(it["event_key"] for it in body["items"])
        cursor = body["next_cursor"]

    # 页序与基准完全一致，无重复无漏项。
    assert seen == baseline_keys
    assert len(seen) == len(set(seen))

    # 修正 region 的有效链头与聚合不漂移。
    ev_after = corr_event()
    assert ev_after["summary"]["max_rainfall_mm"] == head_before == 45.0
    assert ev_after["content_hash"] == hash_before

    # 重放未新增观测行（005 仍只有一条）。
    obs_list = client.get("/observations",
                          params={"region_code": corr_region, "page_size": 500}).json()
    ext_ids = [o["external_id"] for o in obs_list["items"]]
    assert ext_ids.count("rain-20260731-005") == 1
    assert {"rain-20260731-001", "rain-20260731-003", "rain-20260731-005"} <= set(ext_ids)
