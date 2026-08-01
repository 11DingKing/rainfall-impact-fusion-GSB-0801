"""接入服务：校验 -> 标准化 -> 幂等写入 -> 同事务内聚合。

原子性：整个批次（含影响事件重算）在同一个数据库事务内完成；
校验类失败（422）与同 id 不同内容（409）都会整体回滚，不会留下半套聚合结果。

幂等与修正链：
- observation_id 是记录的身份标识，内容不可变。
- 同 id 同内容重复投递 -> duplicate（幂等跳过）。
- 同 id 不同内容 -> 409 ID_CONFLICT，绝不覆盖原记录。
- 修正 = 新 observation_id + corrects 指向“当前有效链头”（有效前驱条件）。
  * corrects 目标必须存在、同 region/source、且没有被其他已接受修正取代、本身不是
    rejected 记录；
  * 满足 -> accepted，成为新链头，原记录转 superseded；
  * 不满足 -> 记录仍以 rejected 保留（不静默丢弃），返回稳定冲突码
    CORRECTION_PRECONDITION_FAILED；rejected 不参与峰值/最优质量计算；
  * 并发竞争由部分唯一索引 uq_observations_accepted_corrects 兜底，保证同一前驱
    只有一条修正能被接受；路由层捕获后回滚重跑，败者走 rejected 路径。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .aggregate import recompute_region
from .models import Observation
from .normalize import ValidationError, degrade_quality, require_aware, standardize_value
from .schemas import BatchIn, ObservationOut

ID_CONFLICT = "ID_CONFLICT"
CORRECTION_PRECONDITION_FAILED = "CORRECTION_PRECONDITION_FAILED"


class ConflictError(ValueError):
    """同 id 不同内容（路由层映射为 HTTP 409）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _is_identical(
    existing: Observation,
    *,
    source_type: str,
    region_code: str,
    occurred_at: datetime,
    received_at: datetime,
    declared_quality: str,
    raw_value: Decimal | None,
    raw_unit: str,
    value: Decimal | None,
    unit: str,
    corrects: str | None,
    detail: str | None,
) -> bool:
    """只比较由请求载荷决定的字段；correction_status 是派生状态，不参与比较。"""
    return (
        existing.source_type == source_type
        and existing.region_code == region_code
        and existing.occurred_at == occurred_at
        and existing.received_at == received_at
        and existing.declared_quality == declared_quality
        and existing.raw_value == raw_value
        and existing.raw_unit == raw_unit
        and existing.value == value
        and existing.unit == unit
        and existing.corrects == corrects
        and (existing.detail or None) == (detail or None)
    )


def _accepted_successor(session: Session, observation_id: str) -> str | None:
    return session.scalars(
        select(Observation.observation_id).where(
            Observation.corrects == observation_id,
            Observation.correction_status == "accepted",
        )
    ).first()


def ingest_batch(session: Session, payload: BatchIn) -> dict:
    batch_id = payload.batch_id or uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    created = duplicates = rejected = 0
    results: list[dict] = []

    for item in payload.observations:
        occurred = require_aware(item.occurred_at, "occurred_at")
        received = require_aware(item.received_at, "received_at")
        value, unit = standardize_value(item.source_type, item.value, item.unit)
        quality, notes = degrade_quality(
            item.source_type, item.quality, value, occurred, received
        )

        existing = session.get(Observation, item.observation_id)
        if existing is not None:
            if _is_identical(
                existing,
                source_type=item.source_type,
                region_code=item.region_code,
                occurred_at=occurred,
                received_at=received,
                declared_quality=item.quality,
                raw_value=item.value,
                raw_unit=item.unit,
                value=value,
                unit=unit,
                corrects=item.corrects,
                detail=item.detail,
            ):
                # 幂等重放：rejected 记录的冲突码必须稳定复现
                if existing.correction_status == "rejected":
                    rejected += 1
                    results.append(
                        {
                            "observation_id": item.observation_id,
                            "status": "rejected",
                            "quality": existing.quality,
                            "quality_notes": list(existing.quality_notes),
                            "conflict_code": existing.conflict_code,
                        }
                    )
                else:
                    duplicates += 1
                    results.append(
                        {
                            "observation_id": item.observation_id,
                            "status": "duplicate",
                            "quality": existing.quality,
                            "quality_notes": list(existing.quality_notes),
                            "conflict_code": None,
                        }
                    )
                continue
            raise ConflictError(
                ID_CONFLICT,
                f"observation_id {item.observation_id!r} 已存在且内容不同；"
                "观测记录不可覆盖，请使用新的 observation_id 并用 corrects 指向有效链头",
            )

        correction_status = "none"
        conflict_code = None
        if item.corrects is not None:
            target = session.get(Observation, item.corrects)
            if target is None:
                raise ValidationError(f"corrects 指向不存在的记录：{item.corrects}")
            if (
                target.region_code != item.region_code
                or target.source_type != item.source_type
            ):
                raise ValidationError(
                    "修正记录必须与原记录保持相同的 region_code 与 source_type"
                )
            # 有效前驱条件：corrects 必须是当前修正链的链头
            successor = _accepted_successor(session, item.corrects)
            if target.correction_status == "rejected":
                correction_status = "rejected"
                conflict_code = CORRECTION_PRECONDITION_FAILED
                notes = notes + [
                    f"修正前驱条件不满足：{item.corrects} 是 rejected 记录，不能作为链头"
                ]
            elif successor is not None:
                correction_status = "rejected"
                conflict_code = CORRECTION_PRECONDITION_FAILED
                notes = notes + [
                    f"修正前驱条件不满足：{item.corrects} 已被 {successor} 取代，"
                    "请改用当前有效链头作为 corrects"
                ]
            else:
                correction_status = "accepted"

        obs = Observation(
            observation_id=item.observation_id,
            source_type=item.source_type,
            region_code=item.region_code,
            occurred_at=occurred,
            received_at=received,
            declared_quality=item.quality,
            quality=quality,
            quality_notes=notes,
            value=value,
            unit=unit,
            raw_value=item.value,
            raw_unit=item.unit,
            detail=item.detail,
            corrects=item.corrects,
            correction_status=correction_status,
            conflict_code=conflict_code,
            payload=item.model_dump(mode="json"),
            batch_id=batch_id,
            ingested_at=now,
        )
        session.add(obs)
        session.flush()  # 让同批次后续校验立即可见；并发冲突在此抛 IntegrityError
        if correction_status == "rejected":
            rejected += 1
            results.append(
                {
                    "observation_id": item.observation_id,
                    "status": "rejected",
                    "quality": quality,
                    "quality_notes": notes,
                    "conflict_code": conflict_code,
                }
            )
        else:
            created += 1
            results.append(
                {
                    "observation_id": item.observation_id,
                    "status": "created",
                    "quality": quality,
                    "quality_notes": notes,
                    "conflict_code": None,
                }
            )

    event_ids: list[str] = []
    for region in sorted({i.region_code for i in payload.observations}):
        event_ids.extend(recompute_region(session, region))

    return {
        "batch_id": batch_id,
        "created": created,
        "duplicates": duplicates,
        "rejected": rejected,
        "event_ids": sorted(event_ids),
        "results": results,
    }


def observation_to_out(session: Session, obs: Observation) -> ObservationOut:
    # corrected_by 只指向被接受的修正（唯一索引保证至多一条）
    corrected_by = _accepted_successor(session, obs.observation_id)
    return ObservationOut(
        observation_id=obs.observation_id,
        source_type=obs.source_type,
        region_code=obs.region_code,
        occurred_at=obs.occurred_at,
        received_at=obs.received_at,
        declared_quality=obs.declared_quality,
        quality=obs.quality,
        quality_notes=list(obs.quality_notes),
        value=obs.value,
        unit=obs.unit,
        raw_value=obs.raw_value,
        raw_unit=obs.raw_unit,
        detail=obs.detail,
        corrects=obs.corrects,
        corrected_by=corrected_by,
        correction_status=obs.correction_status,
        conflict_code=obs.conflict_code,
        batch_id=obs.batch_id,
        ingested_at=obs.ingested_at,
    )
