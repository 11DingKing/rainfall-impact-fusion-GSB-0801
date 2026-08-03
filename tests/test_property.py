"""属性测试：无论证据重放顺序如何，聚合结果必须一致。

覆盖：
- 随机打乱证据顺序、随机分批投递；
- 混入重复记录（幂等去重）；
- 跨 UTC 日界的发生时间；
- 发生时间相同但接收时间不同的记录；
- 断言质量优先级、事件版本、解释链在两个重放顺序下完全一致。

observation_id 由内容哈希派生：同内容同 id（真重复），不同内容不同 id（合法新证据），
保证生成的场景不会触发 409 冲突。
"""
from __future__ import annotations

import copy
import hashlib
import json
import random
from datetime import datetime, timedelta, timezone

import hypothesis.strategies as st
from hypothesis import HealthCheck, given, settings

OCCURRED_POOL = [
    datetime(2026, 7, 31, 22, 0, tzinfo=timezone.utc),
    datetime(2026, 7, 31, 23, 0, tzinfo=timezone.utc),
    datetime(2026, 7, 31, 23, 59, tzinfo=timezone.utc),
    datetime(2026, 8, 1, 0, 1, tzinfo=timezone.utc),
    datetime(2026, 8, 1, 1, 30, tzinfo=timezone.utc),
    datetime(2026, 8, 1, 2, 45, tzinfo=timezone.utc),
]


def _fmt(dt: datetime, offset_hours: int) -> str:
    if offset_hours == 0:
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return dt.astimezone(timezone(timedelta(hours=offset_hours))).isoformat()


@st.composite
def observation(draw):
    source = draw(
        st.sampled_from(["rainfall", "water_level", "field_report", "hazard_point"])
    )
    occurred = draw(st.sampled_from(OCCURRED_POOL))
    received = occurred + timedelta(minutes=draw(st.integers(min_value=0, max_value=45)))
    quality = draw(st.sampled_from(["verified", "provisional", "suspect", "missing"]))
    if source in ("field_report", "hazard_point"):
        value, unit = None, "text"
    else:
        unit = draw(st.sampled_from(["mm", "cm"] if source == "rainfall" else ["m", "cm"]))
        value = draw(st.sampled_from([None, "0", "0.5", "42.5", "5.86", "120"]))
    payload = {
        "source_type": source,
        "region_code": draw(st.sampled_from(["330102", "330106"])),
        "occurred_at": _fmt(occurred, draw(st.sampled_from([0, 8]))),
        "received_at": _fmt(received, draw(st.sampled_from([0, 8]))),
        "quality": quality,
        "value": value,
        "unit": unit,
        "detail": "property-test",
    }
    key = json.dumps(payload, sort_keys=True)
    payload["observation_id"] = "obs-" + hashlib.sha1(key.encode()).hexdigest()[:12]
    return payload


def _snapshot(client) -> str:
    obs = client.get("/api/v1/observations", params={"limit": 1000}).json()["items"]
    for o in obs:  # 墙钟相关字段不参与一致性比较
        o.pop("ingested_at")
        o.pop("batch_id")
    events = client.get("/api/v1/impact-events", params={"limit": 1000}).json()["items"]
    return json.dumps(
        {"observations": obs, "events": events}, sort_keys=True, ensure_ascii=False
    )


def _run_scenario(client, reset, items, seed: int) -> str:
    reset()
    rng = random.Random(seed)
    batch_items = copy.deepcopy(items)
    for _ in range(rng.randint(1, 3)):  # 混入重复记录
        batch_items.append(copy.deepcopy(rng.choice(batch_items)))
    rng.shuffle(batch_items)  # 打乱证据顺序
    n_batches = rng.randint(1, 3)
    for i in range(n_batches):
        resp = client.post(
            "/api/v1/observations/batch",
            json={"observations": batch_items[i::n_batches]},
        )
        assert resp.status_code == 200, resp.text
    return _snapshot(client)


_unique_key = lambda d: json.dumps(d, sort_keys=True)  # noqa: E731


@given(
    items=st.lists(
        observation(), min_size=4, max_size=12, unique_by=_unique_key
    )
)
# 每个场景内部都会显式 reset() 数据库，function-scoped fixture 复用是安全的
@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
def test_replay_order_determinism(client, reset, items):
    snap_a = _run_scenario(client, reset, items, seed=20260731)
    snap_b = _run_scenario(client, reset, items, seed=20260801)
    assert snap_a == snap_b  # 质量优先级、事件版本、解释链整体一致

    data = json.loads(snap_a)
    for event in data["events"]:
        # 版本恒等于成员数
        assert event["version"] == event["member_count"]
        assert event["version"] == len(event["explanation"]["members"])
        # 解释链按 (occurred_at, observation_id) 排序
        keys = [
            (m["occurred_at"], m["observation_id"])
            for m in event["explanation"]["members"]
        ]
        assert keys == sorted(keys)
        # 事件 id 只由 region + 成员集合决定
        from app.aggregate import compute_event_id

        assert event["event_id"] == compute_event_id(
            event["region_code"], sorted(event["members"])
        )
