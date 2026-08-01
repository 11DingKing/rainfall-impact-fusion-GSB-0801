"""接入服务层：校验 → 标准化 → 幂等落库 → 确定性重算，整批原子提交。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .engine import recompute_affected
from .errors import (
    CorrectionConflictError,
    PredecessorMismatchError,
    PredecessorNotFoundError,
)
from .models import Observation
from .normalization import Normalized, normalize
from .schemas import CorrectionIn, ObservationIn


class IngestResult:
    def __init__(
        self,
        inserted: list[Observation],
        deduplicated: list[Observation],
        affected_keys: set[str],
    ) -> None:
        self.inserted = inserted
        self.deduplicated = deduplicated
        self.affected_keys = affected_keys


def _get_by_dedup(session: Session, dedup_key: str) -> Observation | None:
    return session.scalars(
        select(Observation).where(Observation.dedup_key == dedup_key)
    ).first()


def ingest_batch(session: Session, payloads: Sequence[ObservationIn]) -> IngestResult:
    """整批接入。

    * 幂等：dedup_key 命中则跳过插入（重复重放不产生新行）。
    * 原子：全部在同一事务内 flush + 重算；任一异常由调用方回滚，
      绝不残留半套聚合结果。
    """
    inserted: list[Observation] = []
    deduplicated: list[Observation] = []
    touched: list[Observation] = []

    # 批内去重：同一批出现完全相同记录时也只处理一次。
    seen_in_batch: dict[str, Observation] = {}

    for payload in payloads:
        norm: Normalized = normalize(payload)

        existing = _get_by_dedup(session, norm.dedup_key)
        if existing is not None:
            deduplicated.append(existing)
            touched.append(existing)
            continue
        if norm.dedup_key in seen_in_batch:
            deduplicated.append(seen_in_batch[norm.dedup_key])
            continue

        obs = Observation(
            source_type=norm.source_type,
            region_code=norm.region_code,
            occurred_at=norm.occurred_at,
            received_at=norm.received_at,
            quality=norm.quality,
            value=norm.value,
            unit=norm.unit,
            raw_value=norm.raw_value,
            raw_unit=norm.raw_unit,
            attributes=norm.attributes,
            dedup_key=norm.dedup_key,
            external_id=payload.external_id,
            corrects_observation_id=norm.corrects_observation_id,
        )
        session.add(obs)
        session.flush()  # 触发唯一约束/CHECK；失败即整批回滚。
        inserted.append(obs)
        touched.append(obs)
        seen_in_batch[norm.dedup_key] = obs

    affected = recompute_affected(session, touched) if touched else set()
    return IngestResult(inserted, deduplicated, affected)


class CorrectionResult:
    def __init__(
        self,
        correction: Observation,
        affected_keys: set[str],
        *,
        replayed: bool = False,
    ) -> None:
        self.correction = correction
        self.affected_keys = affected_keys
        # replayed=True 表示这是对既有修正的重复投递（幂等 no-op），未新增行。
        self.replayed = replayed


def _find_by_external(session: Session, external_id: str) -> Observation | None:
    return session.scalars(
        select(Observation).where(Observation.external_id == external_id)
    ).first()


def _successor_of(session: Session, node: Observation) -> Observation | None:
    """返回直接修正 ``node`` 的记录（若有）。单后继约束保证至多一条。"""
    return session.scalars(
        select(Observation).where(
            Observation.corrects_observation_id == node.observation_id
        )
    ).first()


def _effective_head(session: Session, node: Observation) -> Observation:
    """沿修正链向后走到当前有效链头（无后继的末端节点）。"""
    cur = node
    while True:
        succ = _successor_of(session, cur)
        if succ is None:
            return cur
        cur = succ


def apply_correction(session: Session, payload: CorrectionIn) -> CorrectionResult:
    """提交一条修正，带乐观并发的「预期有效前驱」校验。

    规则：
    * 前驱不存在 → ``predecessor_not_found``。
    * 期望的有效前驱与当前链头不一致（链已被他人推进）→ ``predecessor_mismatch``。
    * 数据库单后继唯一约束裁决并发竞争：只有一个修正能挂到链头，
      另一个 flush 时触发唯一冲突 → 稳定的 ``correction_conflict``。
    * 原始/既有记录一律不被覆盖（append-only）。
    """
    predecessor = _find_by_external(session, payload.predecessor_external_id)
    if predecessor is None:
        raise PredecessorNotFoundError(
            f"被修正前驱不存在: {payload.predecessor_external_id!r}"
        )

    expected = (
        payload.expected_predecessor_external_id or payload.predecessor_external_id
    )

    # 幂等重放：若该修正的 external_id 已存在，视为重复投递（at-least-once），
    # 直接返回既有记录、不新增行、不重算，从而聚合/链头/页序都不漂移。
    corr_external = payload.correction.external_id
    if corr_external is not None:
        existing = _find_by_external(session, corr_external)
        if existing is not None:
            expected_obs = _find_by_external(session, expected)
            same_target = (
                expected_obs is not None
                and existing.corrects_observation_id == expected_obs.observation_id
            )
            if not same_target:
                # 同一 external_id 却指向不同前驱（或非修正记录）→ 稳定冲突。
                raise CorrectionConflictError(
                    f"external_id {corr_external!r} 已存在且前驱不一致，原记录未被覆盖"
                )
            return CorrectionResult(existing, set(), replayed=True)

    head = _effective_head(session, predecessor)
    if head.external_id != expected:
        raise PredecessorMismatchError(
            f"预期有效前驱 {expected!r} 与当前有效链头 {head.external_id!r} 不一致"
        )

    # 修正挂到当前有效链头；同一链头至多允许一条后继（DB 约束裁决竞争）。
    corr_payload = payload.correction.model_copy(
        update={"corrects_observation_id": head.observation_id}
    )
    norm = normalize(corr_payload)

    obs = Observation(
        source_type=norm.source_type,
        region_code=norm.region_code,
        occurred_at=norm.occurred_at,
        received_at=norm.received_at,
        quality=norm.quality,
        value=norm.value,
        unit=norm.unit,
        raw_value=norm.raw_value,
        raw_unit=norm.raw_unit,
        attributes=norm.attributes,
        dedup_key=norm.dedup_key,
        external_id=corr_payload.external_id,
        corrects_observation_id=head.observation_id,
    )
    session.add(obs)
    try:
        session.flush()
    except IntegrityError as exc:
        # 竞争修正落败：链头已被另一条修正占据（或 external_id/dedup 冲突）。
        session.rollback()
        raise CorrectionConflictError(
            "修正竞争失败：该前驱已被另一条修正占据，原记录未被覆盖"
        ) from exc

    affected = recompute_affected(session, [obs])
    return CorrectionResult(obs, affected)
