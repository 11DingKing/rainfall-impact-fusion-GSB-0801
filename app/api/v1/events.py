from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.serializers import serialize_event
from app.models.observation import ImpactEvent
from app.schemas.common import RFC3339DateTime
from app.schemas.event import EventListOut, EventOut

router = APIRouter(prefix="/events", tags=["events"])


@router.get("", response_model=EventListOut)
def list_events(
    db: Session = Depends(get_db),
    region_code: str | None = None,
    started_after: RFC3339DateTime | None = None,
    started_before: RFC3339DateTime | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> EventListOut:
    stmt = select(ImpactEvent).order_by(ImpactEvent.started_at, ImpactEvent.event_key)
    count_stmt = select(ImpactEvent)
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
        count_stmt = count_stmt.where(ImpactEvent.region_code == region_code)
    if started_after:
        stmt = stmt.where(ImpactEvent.started_at >= started_after)
        count_stmt = count_stmt.where(ImpactEvent.started_at >= started_after)
    if started_before:
        stmt = stmt.where(ImpactEvent.started_at <= started_before)
        count_stmt = count_stmt.where(ImpactEvent.started_at <= started_before)
    if status:
        stmt = stmt.where(ImpactEvent.status == status)
        count_stmt = count_stmt.where(ImpactEvent.status == status)

    total = len(db.scalars(count_stmt).all())
    rows = db.scalars(stmt.limit(limit).offset(offset)).all()
    return EventListOut(total=total, items=[EventOut(**serialize_event(e)) for e in rows])


@router.get("/{event_key}", response_model=EventOut)
def get_event(event_key: str, db: Session = Depends(get_db)) -> EventOut:
    row = db.scalars(
        select(ImpactEvent).where(ImpactEvent.event_key == event_key)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    return EventOut(**serialize_event(row))
