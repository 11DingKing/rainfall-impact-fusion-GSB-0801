from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.enums import QualityGrade, SourceType
from app.ingestion import IngestionService
from app.models import ImpactEvent, Observation
from app.schemas import (
    FieldReportIngest,
    HazardPointIngest,
    ImpactEventOut,
    IngestResponse,
    ObservationOut,
    RainfallIngest,
    WaterLevelIngest,
)

router = APIRouter(prefix="/api/v1", tags=["fusion"])


def _payload(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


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


@router.get("/observations", response_model=list[ObservationOut])
def list_observations(
    source_type: SourceType | None = None,
    region_code: str | None = None,
    quality: QualityGrade | None = None,
    include_duplicates: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[ObservationOut]:
    stmt = select(Observation).order_by(Observation.occurred_at, Observation.observation_id)
    if source_type:
        stmt = stmt.where(Observation.source_type == source_type.value)
    if region_code:
        stmt = stmt.where(Observation.region_code == region_code)
    if quality:
        stmt = stmt.where(Observation.quality == quality.value)
    if not include_duplicates:
        stmt = stmt.where(Observation.is_duplicate.is_(False))
    stmt = stmt.limit(limit)
    rows = list(db.execute(stmt).scalars().all())
    return [ObservationOut.model_validate(r) for r in rows]


@router.get("/observations/{observation_id}", response_model=ObservationOut)
def get_observation(observation_id: str, db: Session = Depends(get_db)) -> ObservationOut:
    row = db.execute(
        select(Observation).where(Observation.observation_id == observation_id)
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="observation not found")
    return ObservationOut.model_validate(row)


@router.get("/events", response_model=list[ImpactEventOut])
def list_events(
    region_code: str | None = None,
    active_only: bool = Query(default=True),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[ImpactEventOut]:
    stmt = (
        select(ImpactEvent)
        .options(selectinload(ImpactEvent.evidences))
        .order_by(ImpactEvent.started_at.desc(), ImpactEvent.version.desc())
    )
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
    if active_only:
        stmt = stmt.where(ImpactEvent.is_active.is_(True))
    stmt = stmt.limit(limit)
    rows = list(db.execute(stmt).scalars().all())
    return [ImpactEventOut.model_validate(r) for r in rows]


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
