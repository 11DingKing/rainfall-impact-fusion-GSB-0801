from __future__ import annotations

from fastapi import FastAPI

from .routers import events, observations

app = FastAPI(
    title="防汛证据融合服务",
    version="1.0.0",
    description=(
        "雨量站 / 河道水位 / 现场快报 / 隐患点 四类证据的接入、校验、标准化与影响事件聚合。"
        "时间统一 UTC（RFC 3339 带时区输入），降雨量 mm、水位 m，缺测 null 与数值 0 严格区分。"
    ),
)
app.include_router(observations.router, prefix="/api/v1/observations", tags=["observations"])
app.include_router(events.router, prefix="/api/v1/impact-events", tags=["impact-events"])


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
