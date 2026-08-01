"""影响事件聚合（确定性、与证据到达顺序无关）。

算法：
1. 取同一 region_code 的全部观测，按 (occurred_at, observation_id) 升序排序；
2. 相邻 occurred_at 间隔 <= GAP 的归为同一影响事件（固定间隔聚类，天然支持跨 UTC 日界）；
3. event_id = 哈希(region_code + 排序后的成员 id 集合)，version = 成员数；
4. 峰值统计只使用“有效”成员（被修正覆盖的原记录保留在解释链中，标记 superseded，
   不参与峰值/最优质量计算）；
5. 全程在接入事务内完成：批次中途失败，聚合结果随事务一起回滚。
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import QUALITY_RANK, ImpactEvent, Observation

GAP_HOURS = float(os.environ.get("FUSION_GAP_HOURS", "3"))
GAP = timedelta(hours=GAP_HOURS)
RANK_TO_QUALITY = {rank: level for level, rank in QUALITY_RANK.items()}


def iso_z(dt: datetime) -> str:
    """UTC RFC 3339 输出（Z 后缀）。"""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def compute_event_id(region_code: str, observation_ids: list[str]) -> str:
    digest = hashlib.sha256(
        "|".join([region_code, *observation_ids]).encode("utf-8")
    ).hexdigest()
    return f"IE-{digest[:16]}"


def recompute_region(session: Session, region_code: str) -> list[str]:
    """重算某 region 的全部影响事件（幂等、确定性）。返回事件 id 列表（排序）。"""
    observations = list(
        session.scalars(
            select(Observation)
            .where(Observation.region_code == region_code)
            .order_by(Observation.occurred_at, Observation.observation_id)
        )
    )
    if not observations:
        return []

    # 修正链：被修正 -> 被接受的修正者。rejected 修正不产生 superseded 效果。
    # 部分唯一索引保证同一前驱至多一条 accepted，min 只是保险。
    superseded_by: dict[str, str] = {}
    for o in observations:
        if o.corrects and o.correction_status == "accepted":
            prev = superseded_by.get(o.corrects)
            superseded_by[o.corrects] = (
                min(prev, o.observation_id) if prev else o.observation_id
            )

    # 固定间隔聚类（输入已按 occurred_at 排序，结果与到达顺序无关）
    clusters: list[list[Observation]] = [[observations[0]]]
    for o in observations[1:]:
        if o.occurred_at - clusters[-1][-1].occurred_at <= GAP:
            clusters[-1].append(o)
        else:
            clusters.append([o])

    existing = {
        e.event_id: e
        for e in session.scalars(
            select(ImpactEvent).where(ImpactEvent.region_code == region_code)
        )
    }

    event_ids: list[str] = []
    for members in clusters:
        ids = sorted(m.observation_id for m in members)
        event_id = compute_event_id(region_code, ids)

        def _role(m: Observation) -> str:
            if m.correction_status == "rejected":
                return "rejected_correction"
            if m.observation_id in superseded_by:
                return "superseded"
            return "effective"

        # 峰值/最优质量只统计 effective 成员；superseded 与 rejected 仅保留在解释链
        effective = [m for m in members if _role(m) == "effective"]
        if not effective:  # 修正者的 occurred_at 变化导致整簇均为非有效记录
            effective = list(members)
        rain = [
            m.value for m in effective if m.source_type == "rainfall" and m.value is not None
        ]
        levels = [
            m.value
            for m in effective
            if m.source_type == "water_level" and m.value is not None
        ]
        best_rank = max(QUALITY_RANK[m.quality] for m in effective)
        explanation = {
            "rule": "同 region_code 内按 occurred_at(UTC) 升序聚类，相邻间隔 <= gap_hours 归为同一影响事件；"
                    "event_id 与 version 仅由成员集合决定，与重放顺序无关",
            "gap_hours": GAP_HOURS,
            "quality_priority": ["verified", "provisional", "suspect", "missing"],
            "members": [
                {
                    "observation_id": m.observation_id,
                    "source_type": m.source_type,
                    "occurred_at": iso_z(m.occurred_at),
                    "received_at": iso_z(m.received_at),
                    "declared_quality": m.declared_quality,
                    "quality": m.quality,
                    "quality_notes": list(m.quality_notes),
                    "value": str(m.value) if m.value is not None else None,
                    "unit": m.unit,
                    "role": _role(m),
                    "correction_status": m.correction_status,
                    "conflict_code": m.conflict_code,
                    "superseded_by": superseded_by.get(m.observation_id),
                }
                for m in members  # members 已按 (occurred_at, observation_id) 排序
            ],
        }
        event = existing.get(event_id)
        if event is None:
            event = ImpactEvent(event_id=event_id, region_code=region_code)
            session.add(event)
        event.window_start = members[0].occurred_at
        event.window_end = members[-1].occurred_at
        event.version = len(members)
        event.member_count = len(members)
        event.peak_rainfall_mm = max(rain) if rain else None
        event.max_water_level_m = max(levels) if levels else None
        event.best_quality = RANK_TO_QUALITY[best_rank]
        event.explanation = explanation
        event.updated_at = max(m.received_at for m in members)
        event.members = list(members)
        event_ids.append(event_id)

    for old_id, old_event in existing.items():
        if old_id not in event_ids:
            session.delete(old_event)

    session.flush()
    return sorted(event_ids)
