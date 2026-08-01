from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_session
from ..models import Observation
from ..normalize import ValidationError
from ..schemas import BatchIn, BatchOut, ObservationOut
from ..services import ConflictError, ingest_batch, observation_to_out

router = APIRouter()


@router.post("/batch", response_model=BatchOut, summary="批量接入证据（事务性、幂等）")
def ingest(payload: BatchIn, session: Session = Depends(get_session)):
    try:
        result = ingest_batch(session, payload)
    except ConflictError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise
    session.commit()
    return result


@router.get("", response_model=list[ObservationOut], summary="检索观测记录")
def list_observations(
    session: Session = Depends(get_session),
    region_code: str | None = None,
    source_type: str | None = None,
    quality: str | None = None,
    occurred_from: AwareDatetime | None = None,
    occurred_to: AwareDatetime | None = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    stmt = select(Observation).order_by(Observation.occurred_at, Observation.observation_id)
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
    rows = session.scalars(stmt.limit(limit).offset(offset)).all()
    return [observation_to_out(session, o) for o in rows]


@router.get("/{observation_id}", response_model=ObservationOut, summary="观测记录详情")
def get_observation(observation_id: str, session: Session = Depends(get_session)):
    obs = session.get(Observation, observation_id)
    if obs is None:
        raise HTTPException(status_code=404, detail=f"观测记录不存在：{observation_id}")
    return observation_to_out(session, obs)
