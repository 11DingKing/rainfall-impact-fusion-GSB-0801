"""接入服务测试：幂等去重、批次原子性、缺测/0 落库约束。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.enums import Quality
from app.models import ImpactEvent, Observation
from app.service import ingest_batch

from .factories import hazard, rain, report, water


def _count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def test_duplicate_replay_is_idempotent(session, region):
    r = rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 42.5)
    res1 = ingest_batch(session, [r])
    session.commit()
    res2 = ingest_batch(session, [r, r])  # 重复重放
    session.commit()
    assert len(res1.inserted) == 1
    assert len(res2.inserted) == 0
    assert _count(session, Observation) == 1


def test_same_occurred_diff_received_kept_separately(session, region):
    a = rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 10.0)
    b = rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T09:00:00+08:00", 12.0)
    ingest_batch(session, [a, b])
    session.commit()
    assert _count(session, Observation) == 2


def test_zero_and_missing_coexist_distinctly(session, region):
    zero = rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 0.0)
    miss = rain(region, "2026-08-01T09:00:00+08:00", "2026-08-01T09:05:00+08:00",
                None, quality=Quality.MISSING)
    ingest_batch(session, [zero, miss])
    session.commit()
    rows = session.scalars(select(Observation).order_by(Observation.occurred_at)).all()
    assert rows[0].value == 0.0
    assert rows[1].value is None
    assert rows[1].quality is Quality.MISSING


def test_batch_atomic_rollback_leaves_nothing(session, region):
    """批次中途失败：整批回滚，不留半套观测或聚合结果。

    构造一个在 flush 阶段触发数据库 CHECK 失败的坏观测行，模拟批次中途失败，
    随后回滚并断言库中没有任何观测/影响事件残留。
    """
    from app.enums import Unit

    good = rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 5.0)

    try:
        ingest_batch(session, [good])  # 尚未 commit
        # 人为制造失败：quality!=missing 但 value=None，违反 missing_xor_value。
        session.add(Observation(
            source_type=good.source_type,
            region_code=region,
            occurred_at=good.occurred_at,
            received_at=good.received_at,
            quality=Quality.VERIFIED,
            value=None,  # 违反 CHECK 约束
            unit=Unit.MILLIMETRE,
            raw_value=None, raw_unit=None, attributes={},
            dedup_key="forced-bad-key",
        ))
        session.flush()
        session.commit()
    except IntegrityError:
        session.rollback()

    assert _count(session, Observation) == 0
    assert _count(session, ImpactEvent) == 0


def test_full_five_sources_aggregate(session, region):
    payloads = [
        rain(region, "2026-08-01T08:00:00+08:00", "2026-08-01T08:05:00+08:00", 42.5),
        rain(region, "2026-08-01T09:00:00+08:00", "2026-08-01T09:04:00+08:00",
             None, quality=Quality.MISSING),
        water(region, "2026-08-01T08:30:00+08:00", "2026-08-01T08:33:00+08:00", 5.86),
        report(region, "2026-08-01T08:45:00+08:00", "2026-08-01T08:50:00+08:00", 2,
                category="flooding"),
        hazard(region, "2026-08-01T08:20:00+08:00", "2026-08-01T08:25:00+08:00", 1),
    ]
    ingest_batch(session, payloads)
    session.commit()
    open_ev = session.scalars(
        select(ImpactEvent).where(ImpactEvent.status == "open")
    ).all()
    assert len(open_ev) == 1
    ev = open_ev[0]
    assert ev.summary["max_rainfall_mm"] == 42.5
    assert ev.summary["max_water_level_m"] == 5.86
    assert ev.summary["has_missing"] is True
    assert ev.summary["effective_count"] == 5
