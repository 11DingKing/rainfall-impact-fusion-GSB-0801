from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.api.pagination import decode_cursor, encode_cursor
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
    ObservationPage,
)
from app.services.errors import NotFoundError
from app.services.ingestion import ingest_batch

router = APIRouter(prefix="/observations", tags=["observations"])


@router.post("/ingest", response_model=IngestResult, status_code=status.HTTP_201_CREATED)
def ingest(
    payload: IngestRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> IngestResult:
    return ingest_batch(db, payload, settings)


@router.post("/correct", response_model=IngestResult, status_code=status.HTTP_201_CREATED)
def correct(
    payload: CorrectionRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> IngestResult:
    item = payload.item.model_copy()
    item.corrects_observation_id = payload.corrects_observation_id
    item.expected_active_observation_id = payload.expected_active_observation_id
    return ingest_batch(db, IngestRequest(items=[item]), settings)


@router.get("", response_model=ObservationPage)
def list_observations(
    db: Session = Depends(get_db),
    region_code: str | None = None,
    source_type: SourceType | None = None,
    quality: Quality | None = None,
    occurred_after: RFC3339DateTime | None = None,
    occurred_before: RFC3339DateTime | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: str | None = Query(
        default=None, description="Opaque keyset cursor from a previous page."
    ),
) -> ObservationPage:
    filters = {
        "region_code": region_code,
        "source_type": source_type.value if source_type else None,
        "quality": quality.value if quality else None,
    }
    state = decode_cursor(cursor, filters) if cursor else None

    stmt = select(Observation)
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

    if state is not None:
        last_occurred = datetime.fromisoformat(state[0])
        last_received = datetime.fromisoformat(state[1])
        last_id = int(state[2])
        stmt = stmt.where(
            and_(
                Observation.occurred_at >= last_occurred,
                or_(
                    Observation.occurred_at > last_occurred,
                    and_(
                        Observation.occurred_at == last_occurred,
                        Observation.received_at > last_received,
                    ),
                    and_(
                        Observation.occurred_at == last_occurred,
                        Observation.received_at == last_received,
                        Observation.id > last_id,
                    ),
                ),
            )
        )

    stmt = stmt.order_by(
        Observation.occurred_at,
        Observation.received_at,
        Observation.id,
    ).limit(limit + 1)

    rows = db.scalars(stmt).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_cursor(
            [last.occurred_at.isoformat(), last.received_at.isoformat(), last.id],
            filters,
        )

    return ObservationPage(
        items=[serialize_observation(db, r) for r in page],
        next_cursor=next_cursor,
    )


@router.get("/{observation_id}", response_model=ObservationOut)
def get_observation(observation_id: str, db: Session = Depends(get_db)) -> ObservationOut:
    row = db.scalars(
        select(Observation).where(Observation.observation_id == observation_id)
    ).first()
    if row is None:
        raise NotFoundError(f"observation '{observation_id}' not found")
    return serialize_observation(db, row)
