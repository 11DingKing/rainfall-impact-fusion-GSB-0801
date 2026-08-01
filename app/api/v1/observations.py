from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.api.serializers import serialize_observation
from app.config import Settings
from app.models.enums import Quality, SourceType
from app.models.observation import Observation
from app.schemas.common import RFC3339DateTime
from app.schemas.observation import (
    CorrectionRequest,
    IngestRequest,
    IngestResult,
    ObservationOut,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.ingestion import ingest_batch

router = APIRouter(prefix="/observations", tags=["observations"])


@router.post("/ingest", response_model=IngestResult, status_code=status.HTTP_201_CREATED)
def ingest(
    payload: IngestRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> IngestResult:
    try:
        return ingest_batch(db, payload, settings)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/correct", response_model=IngestResult, status_code=status.HTTP_201_CREATED)
def correct(
    payload: CorrectionRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> IngestResult:
    item = payload.item.model_copy()
    item.corrects_observation_id = payload.corrects_observation_id
    batch = IngestRequest(items=[item])
    try:
        return ingest_batch(db, batch, settings)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("", response_model=list[ObservationOut])
def list_observations(
    db: Session = Depends(get_db),
    region_code: str | None = None,
    source_type: SourceType | None = None,
    quality: Quality | None = None,
    occurred_after: RFC3339DateTime | None = None,
    occurred_before: RFC3339DateTime | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[ObservationOut]:
    stmt = select(Observation).order_by(
        Observation.occurred_at, Observation.received_at, Observation.observation_id
    )
    if region_code:
        stmt = stmt.where(Observation.region_code == region_code)
    if source_type:
        stmt = stmt.where(Observation.source_type == source_type)
    if quality:
        stmt = stmt.where(Observation.quality == quality)
    if occurred_after:
        stmt = stmt.where(Observation.occurred_at >= occurred_after)
    if occurred_before:
        stmt = stmt.where(Observation.occurred_at <= occurred_before)
    stmt = stmt.limit(limit).offset(offset)
    rows = db.scalars(stmt).all()
    return [serialize_observation(db, r) for r in rows]


@router.get("/{observation_id}", response_model=ObservationOut)
def get_observation(observation_id: str, db: Session = Depends(get_db)) -> ObservationOut:
    row = db.scalars(
        select(Observation).where(Observation.observation_id == observation_id)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="observation not found")
    return serialize_observation(db, row)
