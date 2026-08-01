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
