"""确定性影响事件聚合引擎。

核心不变量（对应属性测试要求）：

1. **重放顺序无关**：影响事件是「有效证据集合」的纯函数。每次触发都对受影响
   的 ``event_key`` 全量重算并重写其全部版本行，因此不论证据以何种顺序、是否
   重复、是否跨 UTC 日界、是否发生时间相同接收时间不同到达，最终库态一致。
2. **质量优先级一致**：``best_quality`` 由固定优先级表推导。
3. **版本可复现**：版本轴 = 证据集合中「不同 received_at」的时间轮次，升序排列；
   第 i 版的有效证据 = received_at ≤ 第 i 个轮次的记录（并应用修正）。最新版为
   OPEN，历史版为 SUPERSEDED，全部由数据推导，不依赖物理到达顺序。
4. **修正不覆盖**：修正是独立观测行（append-only）；被修正的原始行保留，在解释链
   中以 superseded 角色出现，数值以修正为准。
5. **解释链一致**：按 (received_at, occurred_at, observation_id) 规范排序生成。
6. **批次原子**：调用方在单一事务内 ingest + 重算 + 提交；异常回滚，不留半套结果。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .enums import (
    ImpactCategory,
    ImpactStatus,
    Quality,
    SourceType,
    Unit,
    quality_rank,
)
from .models import ImpactEvent, ImpactEvidence, Observation
from .timeutil import to_rfc3339

# 单个来源默认贡献的影响类别。
_SOURCE_CATEGORY: dict[SourceType, ImpactCategory] = {
    SourceType.RAINFALL: ImpactCategory.FLOODING,
    SourceType.WATER_LEVEL: ImpactCategory.RIVER_RISING,
    SourceType.FIELD_REPORT: ImpactCategory.FLOODING,
    SourceType.HAZARD_POINT: ImpactCategory.GEOHAZARD,
}

# 类别平票时的确定性优先序（越靠前越优先）。
_CATEGORY_TIE_BREAK: list[ImpactCategory] = [
    ImpactCategory.RIVER_RISING,
    ImpactCategory.FLOODING,
    ImpactCategory.GEOHAZARD,
    ImpactCategory.GENERAL,
]


def event_key_for(region_code: str, occurred_at: datetime) -> str:
    """稳定身份键：地区 + occurred_at 的 UTC 日界桶。

    使用 UTC 日期分桶，跨时区/跨本地日界的同一 UTC 日证据聚到同一事件。
    """
    utc_day = occurred_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
    return f"{region_code}:{utc_day}"


def _category_for(obs: Observation) -> ImpactCategory:
    """单条观测的类别，允许 field_report 用 attributes.category 覆盖。"""
    if obs.source_type is SourceType.FIELD_REPORT:
        raw = (obs.attributes or {}).get("category")
        if raw:
            try:
                return ImpactCategory(raw)
            except ValueError:
                return ImpactCategory.FLOODING
    return _SOURCE_CATEGORY[obs.source_type]


def _sort_key(obs: Observation) -> tuple[str, str, str]:
    """规范排序键：received_at → occurred_at → dedup_key。

    使用 ``dedup_key``（内容确定性指纹）而非随机 ``observation_id``，
    保证同一逻辑证据集合在不同数据库/不同插入顺序下排序一致。
    """
    return (
        to_rfc3339(obs.received_at),
        to_rfc3339(obs.occurred_at),
        obs.dedup_key,
    )


def _apply_corrections(
    observations: Sequence[Observation],
) -> tuple[list[Observation], set]:
    """返回 (有效观测, 被修正而作废的 observation_id 集合)。

    被其它记录 corrects_observation_id 指向的原始记录视为已被修正；原始行保留，
    仅在有效值计算中让位给修正记录。
    """
    superseded_ids = {
        o.corrects_observation_id
        for o in observations
        if o.corrects_observation_id is not None
    }
    effective = [o for o in observations if o.observation_id not in superseded_ids]
    return effective, superseded_ids


def _pick_category(effective: Sequence[Observation]) -> ImpactCategory:
    counts: dict[ImpactCategory, int] = {}
    for o in effective:
        cat = _category_for(o)
        counts[cat] = counts.get(cat, 0) + 1
    if not counts:
        return ImpactCategory.GENERAL
    best = max(counts.values())
    tied = [c for c, n in counts.items() if n == best]
    for cat in _CATEGORY_TIE_BREAK:
        if cat in tied:
            return cat
    return tied[0]


def _best_quality(effective: Sequence[Observation]) -> Quality:
    return min((o.quality for o in effective), key=quality_rank, default=Quality.MISSING)


def _numeric_max(effective: Sequence[Observation], source: SourceType) -> float | None:
    """某来源的最大有效数值；全缺测则返回 None（绝不用 0 顶替）。"""
    vals = [
        o.value
        for o in effective
        if o.source_type is source and o.value is not None
    ]
    return max(vals) if vals else None


def _build_summary(effective: Sequence[Observation]) -> dict:
    source_types = sorted({o.source_type.value for o in effective})
    return {
        "effective_count": len(effective),
        "best_quality": _best_quality(effective).value,
        "has_missing": any(o.quality is Quality.MISSING for o in effective),
        "source_types": source_types,
        # 缺测与 0 严格区分：全缺测时为 null。
        "max_rainfall_mm": _numeric_max(effective, SourceType.RAINFALL),
        "max_water_level_m": _numeric_max(effective, SourceType.WATER_LEVEL),
    }


def _build_explanation(
    ordered: Sequence[Observation], superseded_ids: set
) -> list[dict]:
    steps: list[dict] = []
    for i, o in enumerate(ordered, start=1):
        corrected = o.observation_id in superseded_ids
        if corrected:
            kind = "superseded"
            detail = "原始记录已被修正，保留供追溯，不参与当前有效值"
        elif o.corrects_observation_id is not None:
            kind = "correction"
            detail = f"修正记录，取代 {o.corrects_observation_id}"
        elif o.quality is Quality.MISSING:
            kind = "missing"
            detail = "缺测证据（value=null），不提供数值但记录其存在"
        else:
            kind = "observation"
            unit = "" if o.unit is Unit.NONE else o.unit.value
            detail = f"{o.source_type.value} 读数 {o.value}{unit}（{o.quality.value}）"
        steps.append(
            {
                "step": i,
                "kind": kind,
                "source_type": o.source_type.value,
                "observation_id": str(o.observation_id),
                # 稳定引用：跨数据库/跨重放一致（observation_id 为随机代理键）。
                "evidence_ref": o.dedup_key,
                "occurred_at": to_rfc3339(o.occurred_at),
                "received_at": to_rfc3339(o.received_at),
                "quality": o.quality.value,
                "detail": detail,
            }
        )
    return steps


def _content_hash(
    event_key: str,
    version: int,
    category: ImpactCategory,
    window: tuple[str, str],
    summary: dict,
    ordered: Sequence[Observation],
) -> str:
    payload = {
        "event_key": event_key,
        "version": version,
        "category": category.value,
        "window": window,
        "summary": summary,
        "evidence": [o.dedup_key for o in ordered],
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _distinct_received_rounds(observations: Sequence[Observation]) -> list[str]:
    """证据集合中不同 received_at 的升序时间轮次（RFC3339 文本）。"""
    return sorted({to_rfc3339(o.received_at) for o in observations})


def _recompute_event_key(session: Session, event_key: str) -> None:
    """对单个 event_key 全量重写其影响事件版本行。"""
    region_code = event_key.rsplit(":", 1)[0]

    # 先删除该 key 下现有事件（级联删除 evidence），保证纯函数式重写。
    existing = session.scalars(
        select(ImpactEvent).where(ImpactEvent.event_key == event_key)
    ).all()
    for ev in existing:
        session.delete(ev)
    session.flush()

    # 收集该 key 全部观测（跨 UTC 日已由 event_key 归并）。
    all_obs = session.scalars(
        select(Observation).where(Observation.region_code == region_code)
    ).all()
    group = [o for o in all_obs if event_key_for(o.region_code, o.occurred_at) == event_key]
    if not group:
        return

    rounds = _distinct_received_rounds(group)
    total = len(rounds)

    for idx, round_ts in enumerate(rounds, start=1):
        # 第 idx 版的可见证据 = received_at ≤ 当前轮次。
        visible = [o for o in group if to_rfc3339(o.received_at) <= round_ts]
        ordered = sorted(visible, key=_sort_key)
        effective, superseded_ids = _apply_corrections(ordered)

        category = _pick_category(effective)
        window_start = min(o.occurred_at for o in ordered)
        window_end = max(o.occurred_at for o in ordered)
        window = (to_rfc3339(window_start), to_rfc3339(window_end))
        summary = _build_summary(effective)
        explanation = _build_explanation(ordered, superseded_ids)
        chash = _content_hash(event_key, idx, category, window, summary, ordered)
        status = ImpactStatus.OPEN if idx == total else ImpactStatus.SUPERSEDED

        event = ImpactEvent(
            event_key=event_key,
            version=idx,
            status=status,
            category=category,
            region_code=region_code,
            window_start=window_start,
            window_end=window_end,
            summary=summary,
            explanation=explanation,
            content_hash=chash,
        )
        session.add(event)
        session.flush()

        for o in ordered:
            if o.observation_id in superseded_ids:
                role = "superseded"
            elif o.corrects_observation_id is not None:
                role = "correction"
            elif o.quality is Quality.MISSING:
                role = "missing"
            else:
                role = "primary"
            session.add(
                ImpactEvidence(
                    impact_event_id=event.id,
                    observation_id=o.observation_id,
                    role=role,
                    sort_key="|".join(_sort_key(o)),
                    note="",
                )
            )
    session.flush()


def recompute_affected(session: Session, observations: Iterable[Observation]) -> set[str]:
    """对给定观测涉及的所有 event_key 触发确定性重算。返回受影响 key 集合。"""
    keys = {event_key_for(o.region_code, o.occurred_at) for o in observations}
    for key in sorted(keys):
        _recompute_event_key(session, key)
    return keys
