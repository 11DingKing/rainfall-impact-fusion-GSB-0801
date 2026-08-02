from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.api import router as api_router
from app.database import get_engine
from app.models import Base


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="Flood Control Evidence Fusion Service",
    description=(
        "Ingests rainfall, water level, field reports and hazard point evidence, "
        "standardizes units/timezones, preserves missing vs zero, and aggregates "
        "deterministic impact events with versioned explanation chains."
    ),
    version="1.0.0",
    lifespan=lifespan,
)
app.include_router(api_router)


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok"}
