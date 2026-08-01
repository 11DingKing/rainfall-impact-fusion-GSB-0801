from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_session
from ..models import ImpactEvent
from ..schemas import ImpactEventDetail, ImpactEventOut
from ..services import observation_to_out

router = APIRouter()


def _event_out(event: ImpactEvent) -> ImpactEventOut:
    return ImpactEventOut(
        event_id=event.event_id,
        region_code=event.region_code,
        window_start=event.window_start,
        window_end=event.window_end,
        version=event.version,
        member_count=event.member_count,
        peak_rainfall_mm=event.peak_rainfall_mm,
        max_water_level_m=event.max_water_level_m,
        best_quality=event.best_quality,
        updated_at=event.updated_at,
        explanation=event.explanation,
        members=sorted(m.observation_id for m in event.members),
    )


@router.get("", response_model=list[ImpactEventOut], summary="检索影响事件")
def list_events(
    session: Session = Depends(get_session),
    region_code: str | None = None,
    active_from: AwareDatetime | None = None,
    active_to: AwareDatetime | None = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    stmt = select(ImpactEvent).order_by(ImpactEvent.window_start, ImpactEvent.event_id)
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
    if active_from:
        stmt = stmt.where(ImpactEvent.window_end >= active_from)
    if active_to:
        stmt = stmt.where(ImpactEvent.window_start <= active_to)
    events = session.scalars(stmt.limit(limit).offset(offset)).all()
    return [_event_out(e) for e in events]


@router.get("/{event_id}", response_model=ImpactEventDetail, summary="影响事件详情（含解释链）")
def get_event(event_id: str, session: Session = Depends(get_session)):
    event = session.get(ImpactEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail=f"影响事件不存在：{event_id}")
    members = sorted(event.members, key=lambda m: (m.occurred_at, m.observation_id))
    return ImpactEventDetail(
        **_event_out(event).model_dump(),
        member_observations=[observation_to_out(session, m) for m in members],
    )
