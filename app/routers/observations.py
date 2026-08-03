from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from ..cursor import CursorError, decode_cursor, encode_cursor
from ..db import get_session
from ..models import Observation
from ..normalize import ValidationError
from ..schemas import BatchIn, BatchOut, ObservationOut, ObservationPage, iso_z
from ..services import (
    CORRECTION_PRECONDITION_FAILED,
    ConflictError,
    ingest_batch,
    observation_to_out,
)

router = APIRouter()

CONCURRENT_MODIFICATION = "CONCURRENT_MODIFICATION"
VALIDATION_FAILED = "VALIDATION_FAILED"


@router.post("/batch", response_model=BatchOut, summary="批量接入证据（事务性、幂等）")
def ingest(payload: BatchIn, session: Session = Depends(get_session)):
    try:
        result = None
        for _ in range(3):
            try:
                result = ingest_batch(session, payload)
                break
            except (IntegrityError, OperationalError):
                # 并发竞争：部分唯一索引兜底，回滚后重跑，
                # 前驱校验会看到胜出的修正，败者稳定落入 rejected 路径
                session.rollback()
    except ConflictError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": str(exc)}
        ) from exc
    except ValidationError as exc:
        session.rollback()
        raise HTTPException(
            status_code=422, detail={"code": VALIDATION_FAILED, "message": str(exc)}
        ) from exc

    if result is None:
        raise HTTPException(
            status_code=409,
            detail={"code": CONCURRENT_MODIFICATION, "message": "并发写入冲突，请重试"},
        )

    session.commit()
    if result["rejected"]:
        # 败者的修正请求已作为 rejected 记录保留（不静默覆盖），
        # 返回稳定冲突码告知调用方它未成为有效链头
        raise HTTPException(
            status_code=409,
            detail={
                "code": CORRECTION_PRECONDITION_FAILED,
                "message": "部分修正未通过有效前驱校验，已作为 rejected 记录保留",
                "batch": result,
            },
        )
    return result


def _filters(
    region_code: str | None,
    source_type: str | None,
    quality: str | None,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
) -> dict:
    filters: dict = {}
    if region_code:
        filters["region_code"] = region_code
    if source_type:
        filters["source_type"] = source_type
    if quality:
        filters["quality"] = quality
    if occurred_from:
        filters["occurred_from"] = iso_z(occurred_from)
    if occurred_to:
        filters["occurred_to"] = iso_z(occurred_to)
    return filters


@router.get("", response_model=ObservationPage, summary="检索观测记录（keyset cursor 分页）")
def list_observations(
    session: Session = Depends(get_session),
    region_code: str | None = None,
    source_type: str | None = None,
    quality: str | None = None,
    occurred_from: AwareDatetime | None = None,
    occurred_to: AwareDatetime | None = None,
    limit: int = Query(100, ge=1, le=1000),
    cursor: str | None = None,
):
    filters = _filters(region_code, source_type, quality, occurred_from, occurred_to)
    stmt = select(Observation).order_by(
        Observation.occurred_at, Observation.observation_id
    )
    if region_code:
        stmt = stmt.where(Observation.region_code == region_code)
    if source_type:
        stmt = stmt.where(Observation.source_type == source_type)
    if quality:
        stmt = stmt.where(Observation.quality == quality)
    if occurred_from:
        stmt = stmt.where(Observation.occurred_at >= occurred_from)
    if occurred_to:
        stmt = stmt.where(Observation.occurred_at <= occurred_to)
    if cursor is not None:
        try:
            key_time, key_id = decode_cursor("observations", filters, cursor, key_len=2)
        except CursorError as exc:
            raise HTTPException(
                status_code=400, detail={"code": exc.code, "message": str(exc)}
            ) from exc
        stmt = stmt.where(
            tuple_(Observation.occurred_at, Observation.observation_id)
            > (datetime.fromisoformat(key_time), key_id)
        )
    rows = list(session.scalars(stmt.limit(limit + 1)).all())
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        next_cursor = encode_cursor(
            "observations",
            filters,
            [iso_z(items[-1].occurred_at), items[-1].observation_id],
        )
    return ObservationPage(
        items=[observation_to_out(session, o) for o in items],
        next_cursor=next_cursor,
    )


@router.get("/{observation_id}", response_model=ObservationOut, summary="观测记录详情")
def get_observation(observation_id: str, session: Session = Depends(get_session)):
    obs = session.get(Observation, observation_id)
    if obs is None:
        raise HTTPException(status_code=404, detail=f"观测记录不存在：{observation_id}")
    return observation_to_out(session, obs)
