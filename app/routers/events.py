from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from ..cursor import CursorError, decode_cursor, encode_cursor
from ..db import get_session
from ..models import ImpactEvent
from ..schemas import (
    ImpactEventDetail,
    ImpactEventOut,
    ImpactEventPage,
    iso_z,
)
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


def _filters(
    region_code: str | None,
    active_from: datetime | None,
    active_to: datetime | None,
) -> dict:
    filters: dict = {}
    if region_code:
        filters["region_code"] = region_code
    if active_from:
        filters["active_from"] = iso_z(active_from)
    if active_to:
        filters["active_to"] = iso_z(active_to)
    return filters


@router.get("", response_model=ImpactEventPage, summary="检索影响事件（keyset cursor 分页）")
def list_events(
    session: Session = Depends(get_session),
    region_code: str | None = None,
    active_from: AwareDatetime | None = None,
    active_to: AwareDatetime | None = None,
    limit: int = Query(100, ge=1, le=1000),
    cursor: str | None = None,
):
    filters = _filters(region_code, active_from, active_to)
    # 排序键 (window_start, window_end, event_id)：聚合重算后同一事件向前延伸
    # （window_end 变大）仍排在旧 cursor 之后，会被再次送达而不重复、不遗漏
    stmt = select(ImpactEvent).order_by(
        ImpactEvent.window_start, ImpactEvent.window_end, ImpactEvent.event_id
    )
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
    if active_from:
        stmt = stmt.where(ImpactEvent.window_end >= active_from)
    if active_to:
        stmt = stmt.where(ImpactEvent.window_start <= active_to)
    if cursor is not None:
        try:
            key_start, key_end, key_id = decode_cursor(
                "impact-events", filters, cursor, key_len=3
            )
        except CursorError as exc:
            raise HTTPException(
                status_code=400, detail={"code": exc.code, "message": str(exc)}
            ) from exc
        stmt = stmt.where(
            tuple_(ImpactEvent.window_start, ImpactEvent.window_end, ImpactEvent.event_id)
            > (
                datetime.fromisoformat(key_start),
                datetime.fromisoformat(key_end),
                key_id,
            )
        )
    rows = list(session.scalars(stmt.limit(limit + 1)).all())
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        last = items[-1]
        next_cursor = encode_cursor(
            "impact-events",
            filters,
            [iso_z(last.window_start), iso_z(last.window_end), last.event_id],
        )
    return ImpactEventPage(items=[_event_out(e) for e in items], next_cursor=next_cursor)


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
