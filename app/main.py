"""FastAPI 应用入口与路由。

提供：四类证据接入、修正提交（并发安全）、影响事件详情、
影响事件与观测的 keyset 游标检索。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from .database import get_session
from .enums import ImpactStatus, SourceType
from .errors import DomainError
from .models import ImpactEvent, ImpactEvidence, Observation
from .normalization import NormalizationError
from .pagination import decode_cursor, encode_cursor
from .schemas import (
    BatchIngestIn,
    CorrectionIn,
    EvidenceOut,
    ImpactEventOut,
    ObservationOut,
)
from .service import apply_correction, ingest_batch
from .timeutil import NaiveDatetimeError, parse_rfc3339, to_rfc3339

app = FastAPI(
    title="防汛多源证据融合服务",
    version="0.2.0",
    description=(
        "把雨量站、河道水位、现场快报、隐患点四类证据统一校验、标准化，"
        "并确定性地聚合为影响事件。时间统一 RFC3339/UTC，缺测与 0 严格区分。"
        "修正带并发安全（预期有效前驱），列表用绑定筛选条件的 keyset 游标分页。"
    ),
)


@app.exception_handler(DomainError)
async def _domain_error_handler(_req: Request, exc: DomainError) -> JSONResponse:
    """把领域异常映射为稳定的 {code, detail} 响应。"""
    return JSONResponse(
        status_code=exc.http_status,
        content={"code": exc.code, "detail": exc.message},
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


@app.post("/corrections", status_code=201, tags=["ingest"])
def submit_correction(
    body: CorrectionIn,
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    """提交一条修正，携带「预期有效前驱」做乐观并发。

    竞争修正只有一个成为有效链头，另一个返回稳定的 ``correction_conflict``；
    原记录不被覆盖。领域错误由 ``_domain_error_handler`` 统一转为 {code, detail}。
    """
    try:
        result = apply_correction(session, body)
        session.commit()
    except DomainError:
        session.rollback()
        raise
    except (NormalizationError, NaiveDatetimeError, ValueError) as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise
    return {
        "correction": _obs_out(result.correction),
        "affected_event_keys": sorted(result.affected_keys),
        "replayed": result.replayed,
    }


def _paginate(rows: list, page_size: int, key_fn, filters: dict) -> dict[str, Any]:
    """通用：对已按排序键升序取出的 rows（多取 1 条探测下一页）封装游标响应。"""
    has_more = len(rows) > page_size
    page = rows[:page_size]
    next_cursor = (
        encode_cursor(filters, key_fn(page[-1])) if has_more and page else None
    )
    return {"items": page, "next_cursor": next_cursor, "page_size": page_size}


@app.get("/observations", tags=["search"])
def search_observations(
    session: Annotated[Session, Depends(get_session)],
    region_code: str | None = None,
    source_type: SourceType | None = None,
    cursor: str | None = None,
    page_size: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """检索观测（keyset 游标分页）。

    排序键 ``(received_at, occurred_at, observation_id)`` 均为不可变值，
    翻页途中插入迟到记录也不会导致已翻过项移动，故无重复/漏项。
    """
    filters = {"region_code": region_code, "source_type":
               source_type.value if source_type else None}
    stmt = select(Observation)
    if region_code:
        stmt = stmt.where(Observation.region_code == region_code)
    if source_type:
        stmt = stmt.where(Observation.source_type == source_type)

    if cursor:
        r_txt, o_txt, id_txt = decode_cursor(cursor, filters)
        r_dt, o_dt = parse_rfc3339(r_txt), parse_rfc3339(o_txt)
        c_id = uuid.UUID(id_txt)
        stmt = stmt.where(
            or_(
                Observation.received_at > r_dt,
                and_(Observation.received_at == r_dt,
                     Observation.occurred_at > o_dt),
                and_(Observation.received_at == r_dt,
                     Observation.occurred_at == o_dt,
                     Observation.observation_id > c_id),
            )
        )

    stmt = stmt.order_by(
        Observation.received_at,
        Observation.occurred_at,
        Observation.observation_id,
    ).limit(page_size + 1)
    rows = session.scalars(stmt).all()

    def key_fn(o: Observation) -> list[str]:
        return [to_rfc3339(o.received_at), to_rfc3339(o.occurred_at),
                str(o.observation_id)]

    result = _paginate(list(rows), page_size, key_fn, filters)
    result["items"] = [_obs_out(o) for o in result["items"]]
    return result


@app.get("/impact-events", tags=["search"])
def search_impact_events(
    session: Annotated[Session, Depends(get_session)],
    region_code: str | None = None,
    status: ImpactStatus | None = Query(default=ImpactStatus.OPEN),
    cursor: str | None = None,
    page_size: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """检索影响事件（keyset 游标分页，按 ``event_key`` 边界翻页）。

    页单元是稳定身份键 ``event_key``（``page_size`` 计的是 key 数），页边界恰好落在
    key 边界上，且同一 key 的所有版本一次性返回。``event_key`` 不可变，重算只改变某
    key 的版本/内容而非其排序位置，因此翻页途中插入迟到记录并触发重算，
    既不会重复也不会漏项。
    """
    filters = {"region_code": region_code,
               "status": status.value if status else None}

    def _base():
        s = select(ImpactEvent)
        if region_code:
            s = s.where(ImpactEvent.region_code == region_code)
        if status is not None:
            s = s.where(ImpactEvent.status == status)
        return s

    # 1) 先取「下一批 key」：distinct event_key，严格大于游标，多取 1 个探测下一页。
    key_stmt = _base().with_only_columns(ImpactEvent.event_key).distinct()
    if cursor:
        (last_key,) = decode_cursor(cursor, filters)
        key_stmt = key_stmt.where(ImpactEvent.event_key > last_key)
    key_stmt = key_stmt.order_by(ImpactEvent.event_key).limit(page_size + 1)
    keys = list(session.scalars(key_stmt).all())

    has_more = len(keys) > page_size
    page_keys = keys[:page_size]
    next_cursor = (
        encode_cursor(filters, [page_keys[-1]]) if has_more and page_keys else None
    )

    # 2) 取这些 key 的全部匹配行（open 时每 key 一行；status=None 时多版本）。
    items: list[dict[str, Any]] = []
    if page_keys:
        row_stmt = (
            _base()
            .where(ImpactEvent.event_key.in_(page_keys))
            .order_by(ImpactEvent.event_key, ImpactEvent.version)
        )
        items = [_event_out(session, ev) for ev in session.scalars(row_stmt).all()]

    return {"items": items, "next_cursor": next_cursor,
            "page_size": page_size, "key_count": len(page_keys)}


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
