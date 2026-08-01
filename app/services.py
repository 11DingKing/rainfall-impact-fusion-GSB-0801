"""接入服务：校验 -> 标准化 -> 幂等写入 -> 同事务内聚合。

原子性：整个批次（含影响事件重算）在同一个数据库事务内完成；
任何一条失败都会整体回滚，不会留下半套聚合结果。

幂等与修正：
- observation_id 是记录的身份标识，内容不可变。
- 同 id 同内容重复投递 -> duplicate（幂等跳过）。
- 同 id 不同内容 -> 409 冲突，绝不覆盖原记录。
- 修正 = 新的 observation_id + corrects 指向原记录；原记录保留并在解释链中标记 superseded。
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


class ConflictError(ValueError):
    """同 id 不同内容（路由层映射为 HTTP 409）。"""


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


def ingest_batch(session: Session, payload: BatchIn) -> dict:
    batch_id = payload.batch_id or uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    created = duplicates = 0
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
                duplicates += 1
                results.append(
                    {
                        "observation_id": item.observation_id,
                        "status": "duplicate",
                        "quality": existing.quality,
                        "quality_notes": list(existing.quality_notes),
                    }
                )
                continue
            raise ConflictError(
                f"observation_id {item.observation_id!r} 已存在且内容不同；"
                "观测记录不可覆盖，请使用新的 observation_id 并用 corrects 指向原记录"
            )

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
            payload=item.model_dump(mode="json"),
            batch_id=batch_id,
            ingested_at=now,
        )
        session.add(obs)
        session.flush()  # 让同批次后续记录的幂等/修正校验立即可见
        created += 1
        results.append(
            {
                "observation_id": item.observation_id,
                "status": "created",
                "quality": quality,
                "quality_notes": notes,
            }
        )

    event_ids: list[str] = []
    for region in sorted({i.region_code for i in payload.observations}):
        event_ids.extend(recompute_region(session, region))

    return {
        "batch_id": batch_id,
        "created": created,
        "duplicates": duplicates,
        "event_ids": sorted(event_ids),
        "results": results,
    }


def observation_to_out(session: Session, obs: Observation) -> ObservationOut:
    corrected_by = session.scalars(
        select(Observation.observation_id)
        .where(Observation.corrects == obs.observation_id)
        .order_by(Observation.received_at.desc(), Observation.observation_id.desc())
    ).first()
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
        batch_id=obs.batch_id,
        ingested_at=obs.ingested_at,
    )
