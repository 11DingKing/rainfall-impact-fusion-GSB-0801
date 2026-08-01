"""接入服务层：校验 → 标准化 → 幂等落库 → 确定性重算，整批原子提交。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from .engine import recompute_affected
from .models import Observation
from .normalization import Normalized, normalize
from .schemas import ObservationIn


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
            corrects_observation_id=norm.corrects_observation_id,
        )
        session.add(obs)
        session.flush()  # 触发唯一约束/CHECK；失败即整批回滚。
        inserted.append(obs)
        touched.append(obs)
        seen_in_batch[norm.dedup_key] = obs

    affected = recompute_affected(session, touched) if touched else set()
    return IngestResult(inserted, deduplicated, affected)
