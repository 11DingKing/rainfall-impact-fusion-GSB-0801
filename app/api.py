from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload

from app.corrections import (
    CORRECTION_CONFLICT_CODE,
    CORRECTION_DUPLICATE_CODE,
    CORRECTION_TARGET_NOT_FOUND_CODE,
    CorrectionConflict,
    CorrectionDuplicate,
    CorrectionTargetNotFound,
    submit_correction,
)
from app.database import get_db
from app.enums import QualityGrade, SourceType
from app.ingestion import IngestionService
from app.models import ImpactEvent, Observation
from app.pagination import InvalidCursor, decode_cursor, encode_cursor, filter_fingerprint
from app.schemas import (
    CorrectionRequest,
    CorrectionResult,
    ConflictError,
    FieldReportIngest,
    HazardPointIngest,
    ImpactEventOut,
    ImpactEventPage,
    IngestResponse,
    ObservationOut,
    ObservationPage,
    RainfallIngest,
    WaterLevelIngest,
)

router = APIRouter(prefix="/api/v1", tags=["fusion"])


def _payload(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _utc_iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(datetime.now().astimezone().tzinfo).isoformat()
    return str(value)


@router.post("/ingest/rainfall", response_model=IngestResponse)
def ingest_rainfall(items: list[RainfallIngest], db: Session = Depends(get_db)) -> IngestResponse:
    service = IngestionService(db)
    result = service.ingest(SourceType.RAINFALL, [_payload(i) for i in items])
    return IngestResponse(**result)


@router.post("/ingest/water-level", response_model=IngestResponse)
def ingest_water_level(items: list[WaterLevelIngest], db: Session = Depends(get_db)) -> IngestResponse:
    service = IngestionService(db)
    result = service.ingest(SourceType.WATER_LEVEL, [_payload(i) for i in items])
    return IngestResponse(**result)


@router.post("/ingest/field-report", response_model=IngestResponse)
def ingest_field_report(items: list[FieldReportIngest], db: Session = Depends(get_db)) -> IngestResponse:
    service = IngestionService(db)
    result = service.ingest(SourceType.FIELD_REPORT, [_payload(i) for i in items])
    return IngestResponse(**result)


@router.post("/ingest/hazard-point", response_model=IngestResponse)
def ingest_hazard_point(items: list[HazardPointIngest], db: Session = Depends(get_db)) -> IngestResponse:
    service = IngestionService(db)
    result = service.ingest(SourceType.HAZARD_POINT, [_payload(i) for i in items])
    return IngestResponse(**result)


@router.post(
    "/corrections",
    response_model=CorrectionResult,
    responses={
        409: {"model": ConflictError, "description": "Correction chain conflict"},
        404: {"description": "Correction target not found"},
    },
)
def create_correction(
    payload: CorrectionRequest, db: Session = Depends(get_db)
) -> CorrectionResult:
    try:
        source = (
            payload.source_type
            if isinstance(payload.source_type, SourceType)
            else SourceType(payload.source_type)
        )
        result = submit_correction(db, source, _payload(payload))
        return CorrectionResult(**result)
    except CorrectionConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error_code": CORRECTION_CONFLICT_CODE,
                "message": str(exc),
                "current_head_observation_id": exc.current_head,
                "attempted_predecessor_id": exc.attempted_predecessor,
            },
        ) from exc
    except CorrectionDuplicate as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error_code": CORRECTION_DUPLICATE_CODE,
                "message": str(exc),
                "current_head_observation_id": exc.observation_id,
                "attempted_predecessor_id": "",
            },
        ) from exc
    except CorrectionTargetNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error_code": CORRECTION_TARGET_NOT_FOUND_CODE,
                "message": str(exc),
            },
        ) from exc


@router.get("/observations", response_model=ObservationPage)
def list_observations(
    source_type: SourceType | None = None,
    region_code: str | None = None,
    quality: QualityGrade | None = None,
    include_duplicates: bool = Query(default=False),
    include_superseded: bool = Query(default=False),
    page_size: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> ObservationPage:
    filters = {
        "source_type": source_type.value if source_type else None,
        "region_code": region_code,
        "quality": quality.value if quality else None,
        "include_duplicates": include_duplicates,
        "include_superseded": include_superseded,
    }
    fingerprint = filter_fingerprint(filters)

    stmt = select(Observation)
    if source_type:
        stmt = stmt.where(Observation.source_type == source_type.value)
    if region_code:
        stmt = stmt.where(Observation.region_code == region_code)
    if quality:
        stmt = stmt.where(Observation.quality == quality.value)
    if not include_duplicates:
        stmt = stmt.where(Observation.is_duplicate.is_(False))
    if not include_superseded:
        stmt = stmt.where(Observation.succeeded_by_observation_id.is_(None))

    snapshot_max_id: int | None = None
    last_occurred_at: datetime | None = None
    last_id: int | None = None
    seen_ids: list[int] = []

    if cursor:
        try:
            token = decode_cursor(cursor)
        except InvalidCursor as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if token.get("f") != fingerprint:
            raise HTTPException(
                status_code=400,
                detail="cursor does not match current filter; please restart pagination",
            )
        snapshot_max_id = token.get("wm")
        last_occurred_at = datetime.fromisoformat(token["o"]) if token.get("o") else None
        last_id = token.get("i")
        seen_ids = list(token.get("seen", []))

        conditions = []
        if last_occurred_at is not None and last_id is not None:
            forward = or_(
                Observation.occurred_at > last_occurred_at,
                and_(
                    Observation.occurred_at == last_occurred_at,
                    Observation.id > last_id,
                ),
            )
            conditions.append(forward)

        late_arrivals = and_(
            Observation.id > (snapshot_max_id or 0),
        )
        if conditions:
            stmt = stmt.where(or_(conditions[0], late_arrivals))
        else:
            stmt = stmt.where(late_arrivals)

        if seen_ids:
            stmt = stmt.where(Observation.id.notin_(seen_ids))
    else:
        max_row = db.execute(select(Observation.id)).all()
        snapshot_max_id = max((row[0] for row in max_row), default=0)

    stmt = stmt.order_by(Observation.occurred_at.asc(), Observation.id.asc())
    rows = list(db.execute(stmt.limit(page_size + 1)).scalars().all())
    has_more = len(rows) > page_size
    page = rows[:page_size]

    next_cursor: str | None = None
    if has_more and page:
        last = max(page, key=lambda r: (r.occurred_at, r.id))
        new_max = max([snapshot_max_id or 0] + [r.id for r in page])
        new_seen = sorted(set((seen_ids or []) + [r.id for r in page]))
        next_cursor = encode_cursor(
            {
                "f": fingerprint,
                "o": last.occurred_at.isoformat(),
                "i": last.id,
                "wm": new_max,
                "seen": new_seen,
            }
        )

    return ObservationPage(
        items=[ObservationOut.model_validate(r) for r in page],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
    )


@router.get("/observations/{observation_id}", response_model=ObservationOut)
def get_observation(observation_id: str, db: Session = Depends(get_db)) -> ObservationOut:
    row = db.execute(
        select(Observation).where(Observation.observation_id == observation_id)
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="observation not found")
    return ObservationOut.model_validate(row)


@router.get("/events", response_model=ImpactEventPage)
def list_events(
    region_code: str | None = None,
    active_only: bool = Query(default=True),
    page_size: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> ImpactEventPage:
    filters = {
        "region_code": region_code,
        "active_only": active_only,
    }
    fingerprint = filter_fingerprint(filters)

    stmt = select(ImpactEvent).options(selectinload(ImpactEvent.evidences))
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
    if active_only:
        stmt = stmt.where(ImpactEvent.is_active.is_(True))

    snapshot_max_id: int | None = None
    last_started_at: datetime | None = None
    last_id: int | None = None
    seen_ids: list[int] = []

    if cursor:
        try:
            token = decode_cursor(cursor)
        except InvalidCursor as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if token.get("f") != fingerprint:
            raise HTTPException(
                status_code=400,
                detail="cursor does not match current filter; please restart pagination",
            )
        snapshot_max_id = token.get("wm")
        last_started_at = datetime.fromisoformat(token["s"]) if token.get("s") else None
        last_id = token.get("i")
        seen_ids = list(token.get("seen", []))

        conditions = []
        if last_started_at is not None and last_id is not None:
            forward = or_(
                ImpactEvent.started_at > last_started_at,
                and_(
                    ImpactEvent.started_at == last_started_at,
                    ImpactEvent.id > last_id,
                ),
            )
            conditions.append(forward)

        late_arrivals = and_(ImpactEvent.id > (snapshot_max_id or 0))
        if conditions:
            stmt = stmt.where(or_(conditions[0], late_arrivals))
        else:
            stmt = stmt.where(late_arrivals)

        if seen_ids:
            stmt = stmt.where(ImpactEvent.id.notin_(seen_ids))
    else:
        max_row = db.execute(select(ImpactEvent.id)).all()
        snapshot_max_id = max((row[0] for row in max_row), default=0)

    stmt = stmt.order_by(ImpactEvent.started_at.asc(), ImpactEvent.id.asc())
    rows = list(db.execute(stmt.limit(page_size + 1)).scalars().all())
    has_more = len(rows) > page_size
    page = rows[:page_size]

    next_cursor: str | None = None
    if has_more and page:
        last = max(page, key=lambda r: (r.started_at, r.id))
        new_max = max([snapshot_max_id or 0] + [r.id for r in page])
        new_seen = sorted(set((seen_ids or []) + [r.id for r in page]))
        next_cursor = encode_cursor(
            {
                "f": fingerprint,
                "s": last.started_at.isoformat(),
                "i": last.id,
                "wm": new_max,
                "seen": new_seen,
            }
        )

    return ImpactEventPage(
        items=[ImpactEventOut.model_validate(r) for r in page],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
    )


@router.get("/events/{event_key}", response_model=ImpactEventOut)
def get_event(
    event_key: str,
    version: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
) -> ImpactEventOut:
    stmt = (
        select(ImpactEvent)
        .options(selectinload(ImpactEvent.evidences))
        .where(ImpactEvent.event_key == event_key)
        .order_by(ImpactEvent.version.desc())
    )
    if version is not None:
        stmt = stmt.where(ImpactEvent.version == version)
    row = db.execute(stmt).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    return ImpactEventOut.model_validate(row)
