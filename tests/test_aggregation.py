"""聚合引擎测试：质量优先级、版本轴、修正不覆盖、跨 UTC 日界、解释链。"""

from __future__ import annotations

from sqlalchemy import select

from app.enums import ImpactStatus, Quality
from app.models import ImpactEvent, Observation
from app.service import ingest_batch

from .factories import rain, water


def _open_events(session, region):
    return session.scalars(
        select(ImpactEvent)
        .where(ImpactEvent.region_code == region,
               ImpactEvent.status == ImpactStatus.OPEN)
    ).all()


def _all_versions(session, region):
    return session.scalars(
        select(ImpactEvent)
        .where(ImpactEvent.region_code == region)
        .order_by(ImpactEvent.event_key, ImpactEvent.version)
    ).all()


def test_version_axis_from_distinct_received(session, region):
    """3 个不同 received_at → 3 个版本，最新为 OPEN，其余 SUPERSEDED。"""
    payloads = [
        rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 10.0),
        rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T09:05:00+08:00", 20.0),
        water(region, "2026-08-01T08:30:00+08:00", "2026-08-01T10:00:00+08:00", 3.0),
    ]
    ingest_batch(session, payloads)
    session.commit()
    versions = _all_versions(session, region)
    assert [v.version for v in versions] == [1, 2, 3]
    assert [v.status for v in versions][-1] is ImpactStatus.OPEN
    assert all(v.status is ImpactStatus.SUPERSEDED for v in versions[:-1])


def test_best_quality_priority(session, region):
    payloads = [
        rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 10.0,
             quality=Quality.ESTIMATED),
        rain(region, "2026-08-01T08:10:00+08:00", "2026-08-01T08:05:00+08:00", 12.0,
             quality=Quality.VERIFIED),
    ]
    ingest_batch(session, payloads)
    session.commit()
    ev = _open_events(session, region)[0]
    assert ev.summary["best_quality"] == "verified"


def test_correction_does_not_overwrite_original(session, region):
    """修正记录是新行；原始行保留，有效值以修正为准。"""
    original = rain(region, "2026-08-01T08:00:00+08:00",
                    "2026-08-01T08:05:00+08:00", 42.5)
    res = ingest_batch(session, [original])
    session.commit()
    orig_id = res.inserted[0].observation_id

    correction = rain(region, "2026-08-01T08:00:00+08:00",
                      "2026-08-01T10:00:00+08:00", 55.0)
    correction.corrects_observation_id = orig_id
    ingest_batch(session, [correction])
    session.commit()

    # 原始行仍在。
    kept = session.get(Observation, orig_id)
    assert kept is not None and kept.value == 42.5

    ev = _open_events(session, region)[0]
    # 有效值取修正后的 55.0。
    assert ev.summary["max_rainfall_mm"] == 55.0
    roles = {e.role for e in ev.evidence}
    assert "superseded" in roles and "correction" in roles


def test_cross_utc_day_boundary_grouping(session, region):
    """两条 UTC 同日但本地跨日的记录聚到同一事件；真正跨 UTC 日分成两个事件。"""
    # 2026-08-01T07:00+08:00 => 2026-07-31T23:00Z (UTC 7/31)
    # 2026-08-01T09:00+08:00 => 2026-08-01T01:00Z (UTC 8/1)
    a = rain(region, "2026-08-01T07:00:00+08:00", "2026-08-01T07:05:00+08:00", 5.0)
    b = rain(region, "2026-08-01T09:00:00+08:00", "2026-08-01T09:05:00+08:00", 6.0)
    ingest_batch(session, [a, b])
    session.commit()
    keys = {e.event_key for e in _open_events(session, region)}
    assert len(keys) == 2  # 跨 UTC 日 => 两个事件


def test_explanation_chain_ordered(session, region):
    payloads = [
        rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 10.0),
        water(region, "2026-08-01T08:30:00+08:00", "2026-08-01T08:33:00+08:00", 3.0),
    ]
    ingest_batch(session, payloads)
    session.commit()
    ev = _open_events(session, region)[0]
    steps = ev.explanation
    assert [s["step"] for s in steps] == list(range(1, len(steps) + 1))
    # 解释链按 received_at 单调不减。
    recvs = [s["received_at"] for s in steps]
    assert recvs == sorted(recvs)
