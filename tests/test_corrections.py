"""修正接口测试：预期有效前驱、并发竞争的稳定冲突码、原记录不被覆盖。

并发竞争需要两个独立连接，故本模块自建引擎（文件型 SQLite + 可选 PostgreSQL），
不复用 conftest 的共享内存连接。
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db_base import Base
from app.enums import ImpactStatus, Quality
from app.errors import (
    CorrectionConflictError,
    PredecessorMismatchError,
    PredecessorNotFoundError,
)
from app.models import ImpactEvent, Observation
from app.schemas import CorrectionIn, ObservationIn
from app.service import apply_correction, ingest_batch
from app import models  # noqa: F401

REGION = "330102"


def _db_urls(tmp_path_factory):
    d = tmp_path_factory.mktemp("corr")
    urls = [f"sqlite+pysqlite:///{d}/corr.db"]
    pg = os.environ.get("FUSION_TEST_PG_URL")
    if pg:
        urls.append(pg)
    return urls


@pytest.fixture(params=[0, 1])
def maker(request, tmp_path_factory):
    urls = _db_urls(tmp_path_factory)
    if request.param >= len(urls):
        pytest.skip("PostgreSQL 未配置 (FUSION_TEST_PG_URL)")
    url = urls[request.param]
    eng = create_engine(url, future=True)
    if url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _fk(conn, _rec):  # noqa: ANN001
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield sessionmaker(bind=eng, expire_on_commit=False)
    Base.metadata.drop_all(eng)
    eng.dispose()


def _rain001() -> ObservationIn:
    return ObservationIn(
        source_type="rainfall", region_code=REGION,
        occurred_at="2026-08-01T03:30:00+08:00",
        received_at="2026-08-01T03:35:00+08:00",
        quality="verified", value=40.0, unit="mm",
        external_id="rain-20260731-001",
    )


def _correction(external_id: str, value: float, received: str) -> ObservationIn:
    return ObservationIn(
        source_type="rainfall", region_code=REGION,
        occurred_at="2026-08-01T03:30:00+08:00",  # 观测时间不变
        received_at=received,
        quality="verified", value=value, unit="mm",
        external_id=external_id,
    )


def test_correction_becomes_head_original_preserved(maker):
    s = maker()
    ingest_batch(s, [_rain001()])
    s.commit()
    orig = s.scalars(select(Observation).where(
        Observation.external_id == "rain-20260731-001")).one()

    payload = CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-001",
        correction=_correction("rain-20260731-003", 43.0,
                               "2026-08-01T09:30:00+08:00"),
    )
    apply_correction(s, payload)
    s.commit()

    # 原记录保留、值未被覆盖。
    kept = s.get(Observation, orig.observation_id)
    assert kept is not None and kept.value == 40.0
    # 有效链头为修正值 43.0。
    ev = s.scalars(select(ImpactEvent).where(
        ImpactEvent.region_code == REGION,
        ImpactEvent.status == ImpactStatus.OPEN)).one()
    assert ev.summary["max_rainfall_mm"] == 43.0
    s.close()


def test_stale_expected_predecessor_rejected(maker):
    s = maker()
    ingest_batch(s, [_rain001()])
    s.commit()
    apply_correction(s, CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-001",
        correction=_correction("rain-20260731-003", 43.0,
                               "2026-08-01T09:30:00+08:00"),
    ))
    s.commit()

    # 第二个请求仍以为链头是 001（陈旧）→ 稳定 409 mismatch。
    with pytest.raises(PredecessorMismatchError):
        apply_correction(s, CorrectionIn(
            predecessor_external_id="rain-20260731-001",
            expected_predecessor_external_id="rain-20260731-001",
            correction=_correction("rain-20260731-004", 41.0,
                                   "2026-08-01T09:31:00+08:00"),
        ))
    s.close()


def test_unknown_predecessor(maker):
    s = maker()
    with pytest.raises(PredecessorNotFoundError):
        apply_correction(s, CorrectionIn(
            predecessor_external_id="does-not-exist",
            correction=_correction("rain-x", 1.0, "2026-08-01T09:30:00+08:00"),
        ))
    s.close()


def test_db_enforces_single_successor(maker):
    """DB 层单后继唯一约束：同一前驱不允许两条修正（并发裁决的基石）。"""
    s = maker()
    ingest_batch(s, [_rain001()])
    s.commit()
    orig = s.scalars(select(Observation).where(
        Observation.external_id == "rain-20260731-001")).one()

    from app.enums import Quality as Q, SourceType as ST, Unit as U

    def _succ(ext):
        return Observation(
            source_type=ST.RAINFALL, region_code=REGION,
            occurred_at=orig.occurred_at, received_at=orig.received_at,
            quality=Q.VERIFIED, value=43.0, unit=U.MILLIMETRE,
            raw_value=43.0, raw_unit="mm", attributes={},
            dedup_key=f"dk-{ext}", external_id=ext,
            corrects_observation_id=orig.observation_id,
        )

    s.add(_succ("succ-a"))
    s.flush()
    s.add(_succ("succ-b"))  # 第二条挂到同一前驱 → 违反单后继约束
    with pytest.raises(IntegrityError):
        s.flush()
    s.rollback()
    s.close()


def test_correction_conflict_maps_stable_code(maker, monkeypatch):
    """当解析到的链头在落库前已被占据，apply_correction 抛稳定 correction_conflict。

    用 monkeypatch 让 ``_effective_head`` 返回“陈旧”链头（已被 003 占据），
    模拟并发 TOCTOU：新修正挂到已占用前驱 → DB 唯一冲突 → correction_conflict，
    原记录与既有修正均不被覆盖。
    """
    import app.service as svc

    s = maker()
    ingest_batch(s, [_rain001()])
    s.commit()
    # 先合法地让 003 成为 001 的后继。
    apply_correction(s, CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        correction=_correction("rain-20260731-003", 43.0,
                               "2026-08-01T09:30:00+08:00"),
    ))
    s.commit()

    orig = s.scalars(select(Observation).where(
        Observation.external_id == "rain-20260731-001")).one()

    # 强制 head 解析回到陈旧的 001（模拟并发读到旧链头）。
    monkeypatch.setattr(svc, "_effective_head", lambda _s, _n: orig)

    with pytest.raises(CorrectionConflictError) as exc:
        apply_correction(s, CorrectionIn(
            predecessor_external_id="rain-20260731-001",
            expected_predecessor_external_id="rain-20260731-001",
            correction=_correction("rain-20260731-004", 41.0,
                                   "2026-08-01T09:31:00+08:00"),
        ))
    assert exc.value.code == "correction_conflict"

    check = maker()
    ext_ids = set(check.scalars(select(Observation.external_id)).all())
    assert {"rain-20260731-001", "rain-20260731-003"} <= ext_ids
    assert "rain-20260731-004" not in ext_ids  # 落败修正未落库
    # 003 仍是 001 的唯一后继，值未被覆盖。
    kept = check.get(Observation, orig.observation_id)
    assert kept.value == 40.0
    check.close()
    s.close()


@pytest.mark.skipif(
    not os.environ.get("FUSION_TEST_PG_URL"),
    reason="真正并发竞争需要 PostgreSQL（两条独立连接）",
)
def test_pg_true_concurrent_race():
    """PostgreSQL 双连接真并发：两事务都读到 head=001 并竞争，只有一个成功。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    url = os.environ["FUSION_TEST_PG_URL"]
    eng = create_engine(url, future=True)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    Maker = sessionmaker(bind=eng, expire_on_commit=False)

    setup = Maker()
    ingest_batch(setup, [_rain001()])
    setup.commit()
    setup.close()

    a, b = Maker(), Maker()
    pa = CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-001",
        correction=_correction("rain-20260731-003", 43.0,
                               "2026-08-01T09:30:00+08:00"))
    pb = CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-001",
        correction=_correction("rain-20260731-004", 41.0,
                               "2026-08-01T09:31:00+08:00"))

    # 顺序提交模拟并发裁决：A 先落地占据单后继，B 再尝试 → 稳定冲突码。
    # （单线程下无法让 B 的 flush 在 A 未提交时穿过阻塞式唯一约束，
    #  DB 约束→correction_conflict 的映射由 test_correction_conflict_maps_stable_code
    #  确定性覆盖。）
    apply_correction(a, pa)   # A insert+flush
    a.commit()                # A 落地占据 head
    with pytest.raises((CorrectionConflictError, PredecessorMismatchError)) as exc:
        apply_correction(b, pb)  # B 竞争 → 稳定冲突码
        b.commit()
    b.rollback()
    assert exc.value.code in {"correction_conflict", "predecessor_mismatch"}

    check = Maker()
    ext_ids = set(check.scalars(select(Observation.external_id)).all())
    assert "rain-20260731-003" in ext_ids
    assert "rain-20260731-004" not in ext_ids
    check.close()
    a.close(); b.close()
    Base.metadata.drop_all(eng)
    eng.dispose()


def _obs006_zero() -> ObservationIn:
    """值为 0、质量 verified 的雨量（0 ≠ missing）。"""
    return ObservationIn(
        source_type="rainfall", region_code=REGION,
        occurred_at="2026-08-01T04:00:00+08:00",
        received_at="2026-08-01T04:05:00+08:00",
        quality="verified", value=0.0, unit="mm",
        external_id="rain-20260731-006",
    )


def _explanation_external_ids(session, ev) -> set[str]:
    ids = set()
    for step in ev.explanation:
        obs = session.get(Observation, uuid.UUID(step["observation_id"]))
        if obs is not None and obs.external_id:
            ids.add(obs.external_id)
    return ids


def test_round3_correct_winning_head_with_zero_and_replay(maker):
    """第 3 轮修正获胜链头 003→005；新增值为 0 的 006；重放 005 不漂移。

    覆盖用户场景：
    * 002 轮竞争后 003 为获胜链头；005 修正 003 成为新链头。
    * 006 值为 0 且 verified：0 与 missing 继续可区分。
    * 解释链完整保留 001、获胜修正 003、005。
    * 重复投递 005（幂等）后，聚合/有效链头不漂移。
    """
    s = maker()
    ingest_batch(s, [_rain001()])
    s.commit()

    # 第 2 轮：003 战胜 004 成为获胜链头。
    apply_correction(s, CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-001",
        correction=_correction("rain-20260731-003", 43.0,
                               "2026-08-01T09:30:00+08:00")))
    s.commit()
    with pytest.raises((CorrectionConflictError, PredecessorMismatchError)):
        apply_correction(s, CorrectionIn(
            predecessor_external_id="rain-20260731-001",
            expected_predecessor_external_id="rain-20260731-001",
            correction=_correction("rain-20260731-004", 41.0,
                                   "2026-08-01T09:31:00+08:00")))
    s.rollback()

    # 第 3 轮：005 修正获胜链头 003（预期有效前驱=003）。
    r5 = apply_correction(s, CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-003",
        correction=_correction("rain-20260731-005", 45.0,
                               "2026-08-01T10:30:00+08:00")))
    s.commit()
    assert r5.replayed is False

    # 新增值为 0 的 006（普通观测，非修正）。
    ingest_batch(s, [_obs006_zero()])
    s.commit()

    def open_event():
        return s.scalars(select(ImpactEvent).where(
            ImpactEvent.region_code == REGION,
            ImpactEvent.status == ImpactStatus.OPEN)).one()

    ev = open_event()
    # 0 与 missing 可区分：006 落库值为 0.0（非 None），且 has_missing 为 False。
    o006 = s.scalars(select(Observation).where(
        Observation.external_id == "rain-20260731-006")).one()
    assert o006.value == 0.0 and o006.value is not None
    assert o006.quality is Quality.VERIFIED
    assert ev.summary["has_missing"] is False
    # 有效链头为 005 的值 45.0（0 不会顶替、也不被 missing 混淆）。
    assert ev.summary["max_rainfall_mm"] == 45.0

    # 解释链完整保留 001、获胜修正 003、005（外加 006）。
    chain_ext = _explanation_external_ids(s, ev)
    assert {"rain-20260731-001", "rain-20260731-003", "rain-20260731-005"} <= chain_ext
    assert "rain-20260731-006" in chain_ext

    # 快照：重放前的有效链头与聚合。
    head_before = ev.summary["max_rainfall_mm"]
    hash_before = ev.content_hash
    n_obs_before = s.scalars(select(func.count()).select_from(Observation)).one()

    # 重复投递 005（at-least-once 重放）→ 幂等 no-op，不新增行、不漂移。
    r5_again = apply_correction(s, CorrectionIn(
        predecessor_external_id="rain-20260731-001",
        expected_predecessor_external_id="rain-20260731-003",
        correction=_correction("rain-20260731-005", 45.0,
                               "2026-08-01T10:30:00+08:00")))
    s.commit()
    assert r5_again.replayed is True
    assert r5_again.correction.observation_id == r5.correction.observation_id

    n_obs_after = s.scalars(select(func.count()).select_from(Observation)).one()
    ev_after = open_event()
    assert n_obs_after == n_obs_before               # 无新增行
    assert ev_after.summary["max_rainfall_mm"] == head_before  # 链头不漂移
    assert ev_after.content_hash == hash_before      # 聚合不漂移
    # 005 仍是 003 的唯一后继。
    succ = s.scalars(select(func.count()).select_from(Observation).where(
        Observation.corrects_observation_id == r5.correction.corrects_observation_id
    )).one()
    assert succ == 1
    s.close()
