"""FastAPI 应用入口与路由。

提供：四类证据接入、影响事件详情、影响事件检索/列表、观测检索。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import get_session
from .enums import ImpactStatus, SourceType
from .models import ImpactEvent, ImpactEvidence, Observation
from .normalization import NormalizationError
from .schemas import (
    BatchIngestIn,
    EvidenceOut,
    ImpactEventOut,
    ObservationIn,
    ObservationOut,
)
from .service import ingest_batch
from .timeutil import NaiveDatetimeError

app = FastAPI(
    title="防汛多源证据融合服务",
    version="0.1.0",
    description=(
        "把雨量站、河道水位、现场快报、隐患点四类证据统一校验、标准化，"
        "并确定性地聚合为影响事件。时间统一 RFC3339/UTC，缺测与 0 严格区分。"
    ),
)


def _obs_out(o: Observation) -> dict[str, Any]:
    return ObservationOut.model_validate(o).model_dump_json_ready()


def _event_out(session: Session, ev: ImpactEvent) -> dict[str, Any]:
    ev_rows = session.scalars(
        select(ImpactEvidence)
        .where(ImpactEvidence.impact_event_id == ev.id)
        .order_by(ImpactEvidence.sort_key)
    ).all()
    evidence = [EvidenceOut.model_validate(r).model_dump() for r in ev_rows]
    return ImpactEventOut.model_validate(ev).to_json_ready(evidence)


@app.post("/observations", status_code=201, tags=["ingest"])
def ingest_observations(
    body: BatchIngestIn,
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    """批量接入四类证据（整批原子提交）。"""
    try:
        result = ingest_batch(session, body.observations)
        session.commit()
    except (NormalizationError, NaiveDatetimeError, ValueError) as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        session.rollback()  # 半途失败不留半套聚合结果
        raise
    return {
        "inserted": [_obs_out(o) for o in result.inserted],
        "deduplicated_count": len(result.deduplicated),
        "affected_event_keys": sorted(result.affected_keys),
    }


@app.get("/observations", tags=["search"])
def search_observations(
    session: Annotated[Session, Depends(get_session)],
    region_code: str | None = None,
    source_type: SourceType | None = None,
) -> dict[str, Any]:
    """检索标准化后的观测。"""
    stmt = select(Observation)
    if region_code:
        stmt = stmt.where(Observation.region_code == region_code)
    if source_type:
        stmt = stmt.where(Observation.source_type == source_type)
    stmt = stmt.order_by(Observation.received_at, Observation.occurred_at)
    rows = session.scalars(stmt).all()
    return {"items": [_obs_out(o) for o in rows], "count": len(rows)}


@app.get("/impact-events", tags=["search"])
def search_impact_events(
    session: Annotated[Session, Depends(get_session)],
    region_code: str | None = None,
    status: ImpactStatus | None = Query(default=ImpactStatus.OPEN),
) -> dict[str, Any]:
    """检索影响事件。默认只返回当前 OPEN 版本；status=None 时返回全部版本。"""
    stmt = select(ImpactEvent)
    if region_code:
        stmt = stmt.where(ImpactEvent.region_code == region_code)
    if status is not None:
        stmt = stmt.where(ImpactEvent.status == status)
    stmt = stmt.order_by(ImpactEvent.event_key, ImpactEvent.version)
    rows = session.scalars(stmt).all()
    return {"items": [_event_out(session, ev) for ev in rows], "count": len(rows)}


@app.get("/impact-events/{event_id}", tags=["detail"])
def get_impact_event(
    event_id: uuid.UUID,
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    """影响事件详情（含解释链与证据明细）。"""
    ev = session.get(ImpactEvent, event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="impact event not found")
    return _event_out(session, ev)


@app.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}
