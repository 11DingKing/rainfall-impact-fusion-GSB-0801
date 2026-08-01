"""属性测试：重放顺序无关性、幂等、修正不覆盖的确定性。

不管证据以何种顺序到达、是否重复、是否分批，最终的影响事件版本、质量优先级、
解释链与内容散列都应一致。
"""

from __future__ import annotations

import random

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import select

from app.enums import ImpactStatus, Quality, SourceType
from app.models import ImpactEvent
from app.schemas import ObservationIn
from app.service import ingest_batch

# 固定的候选证据池：含跨 UTC 日界、发生时间相同接收时间不同、缺测等情形。
_OCCURRED = [
    "2026-08-01T07:00:00+08:00",  # UTC 7/31
    "2026-08-01T08:00:00+08:00",  # UTC 8/1
    "2026-08-01T08:00:00+08:00",  # 同 occurred，不同 received（见下）
    "2026-08-01T09:30:00+08:00",
]
_RECEIVED = [
    "2026-08-01T07:05:00+08:00",
    "2026-08-01T08:05:00+08:00",
    "2026-08-01T09:00:00+08:00",
    "2026-08-01T10:00:00+08:00",
]


def _pool(region: str) -> list[ObservationIn]:
    return [
        ObservationIn(source_type=SourceType.RAINFALL, region_code=region,
                      occurred_at=_OCCURRED[0], received_at=_RECEIVED[0],
                      quality=Quality.VERIFIED, value=12.0, unit="mm"),
        ObservationIn(source_type=SourceType.RAINFALL, region_code=region,
                      occurred_at=_OCCURRED[1], received_at=_RECEIVED[1],
                      quality=Quality.PROVISIONAL, value=42.5, unit="mm"),
        ObservationIn(source_type=SourceType.RAINFALL, region_code=region,
                      occurred_at=_OCCURRED[2], received_at=_RECEIVED[2],
                      quality=Quality.MISSING, value=None, unit="mm"),
        ObservationIn(source_type=SourceType.WATER_LEVEL, region_code=region,
                      occurred_at=_OCCURRED[1], received_at=_RECEIVED[2],
                      quality=Quality.PROVISIONAL, value=5.86, unit="m"),
        ObservationIn(source_type=SourceType.FIELD_REPORT, region_code=region,
                      occurred_at=_OCCURRED[3], received_at=_RECEIVED[3],
                      quality=Quality.PROVISIONAL, value=2, unit=None,
                      attributes={"category": "flooding"}),
    ]


def _canonical_state(session, region) -> list[tuple]:
    """把某地区的全部影响事件版本抽取为可比较的规范快照。"""
    rows = session.scalars(
        select(ImpactEvent)
        .where(ImpactEvent.region_code == region)
        .order_by(ImpactEvent.event_key, ImpactEvent.version)
    ).all()
    snap = []
    for r in rows:
        # 用解释链中的稳定引用（evidence_ref = dedup_key）与角色比较，
        # 避开随机 observation_id 代理键。
        chain = tuple((s["evidence_ref"], s["kind"]) for s in r.explanation)
        snap.append((
            r.event_key, r.version, r.status.value, r.category.value,
            r.content_hash, chain,
        ))
    return snap


def _ingest_in_chunks(session, payloads, chunk_sizes):
    i = 0
    for size in chunk_sizes:
        chunk = payloads[i:i + size]
        if chunk:
            ingest_batch(session, chunk)
            session.commit()
        i += size
    if i < len(payloads):
        ingest_batch(session, payloads[i:])
        session.commit()


@settings(max_examples=40, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(seed=st.integers(min_value=0, max_value=10_000),
       dup=st.integers(min_value=0, max_value=3))
def test_replay_order_and_duplicates_are_deterministic(
    session_factory, region, seed, dup
):
    base = _pool(region)

    # 参考顺序：原始顺序，单批。
    ref = session_factory()
    ingest_batch(ref, base)
    ref.commit()
    expected = _canonical_state(ref, region)
    ref.close()

    # 打乱 + 注入重复 + 分批。
    rng = random.Random(seed)
    shuffled = base[:]
    rng.shuffle(shuffled)
    for _ in range(dup):
        shuffled.insert(rng.randrange(len(shuffled) + 1), rng.choice(base))

    other = session_factory()
    # 随机分批大小，验证批次划分不影响最终态。
    chunk_sizes = []
    remaining = len(shuffled)
    while remaining > 0:
        c = rng.randint(1, 3)
        chunk_sizes.append(c)
        remaining -= c
    _ingest_in_chunks(other, shuffled, chunk_sizes)
    got = _canonical_state(other, region)
    other.close()

    assert got == expected


@settings(max_examples=30, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(seed=st.integers(min_value=0, max_value=10_000))
def test_only_one_open_version_per_key(session_factory, region, seed):
    base = _pool(region)
    rng = random.Random(seed)
    shuffled = base[:]
    rng.shuffle(shuffled)

    s = session_factory()
    for p in shuffled:  # 逐条到达
        ingest_batch(s, [p])
        s.commit()
    open_rows = s.scalars(
        select(ImpactEvent).where(
            ImpactEvent.region_code == region,
            ImpactEvent.status == ImpactStatus.OPEN,
        )
    ).all()
    keys = [r.event_key for r in open_rows]
    s.close()
    assert len(keys) == len(set(keys))  # 每个 key 至多一个 OPEN
