from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.pagination import decode_cursor, encode_cursor
from app.api.serializers import serialize_event
from app.models.observation import ImpactEvent
from app.schemas.common import RFC3339DateTime
from app.schemas.event import EventOut, EventPage
from app.services.errors import NotFoundError

router = APIRouter(prefix="/events", tags=["events"])


@router.get("", response_model=EventPage)
def list_events(
    db: Session = Depends(get_db),
    region_code: str | None = None,
    started_after: RFC3339DateTime | None = None,
    started_before: RFC3339DateTime | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = Query(
        default=None, description="Opaque keyset cursor from a previous page."
    ),
) -> EventPage:
    filters = {
        "region_code": region_code,
        "started_after": started_after.isoformat() if started_after else None,
        "started_before": started_before.isoformat() if started_before else None,
        "status": status,
    }
    state = decode_cursor(cursor, filters) if cursor else None

    stmt = select(ImpactEvent)
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
    if started_after:
        stmt = stmt.where(ImpactEvent.started_at >= started_after)
    if started_before:
        stmt = stmt.where(ImpactEvent.started_at <= started_before)
    if status:
        stmt = stmt.where(ImpactEvent.status == status)

    if state is not None:
        last_started = datetime.fromisoformat(state[0])
        last_key = state[1]
        stmt = stmt.where(
            or_(
                ImpactEvent.started_at > last_started,
                and_(
                    ImpactEvent.started_at == last_started,
                    ImpactEvent.event_key > last_key,
                ),
            )
        )

    stmt = stmt.order_by(ImpactEvent.started_at, ImpactEvent.event_key).limit(limit + 1)
    rows = db.scalars(stmt).all()

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_cursor(
            [last.started_at.isoformat(), last.event_key],
            filters,
        )

    return EventPage(
        items=[EventOut(**serialize_event(e)) for e in page],
        next_cursor=next_cursor,
    )


@router.get("/{event_key}", response_model=EventOut)
def get_event(event_key: str, db: Session = Depends(get_db)) -> EventOut:
    row = db.scalars(
        select(ImpactEvent).where(ImpactEvent.event_key == event_key)
    ).first()
    if row is None:
        raise NotFoundError(f"event '{event_key}' not found")
    return EventOut(**serialize_event(row))
