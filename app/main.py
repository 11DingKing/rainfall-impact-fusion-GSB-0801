from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.v1 import api_router
from app.services.errors import ConflictError, FusionError, NotFoundError, ValidationError


def _error_body(exc: FusionError) -> dict:
    body = {"detail": exc.message, "code": exc.code}
    if exc.extra:
        body.update(exc.extra)
    return body


def create_app() -> FastAPI:
    app = FastAPI(
        title="Rainfall Impact Fusion Service",
        version="0.2.0",
        description=(
            "Evidence fusion for flood-control duty: ingests rainfall stations, "
            "river water levels, on-site field reports and hazard points, "
            "standardizes units/timezones, resolves quality and corrections, and "
            "aggregates evidence into deterministic impact events."
        ),
    )

    @app.exception_handler(NotFoundError)
    async def _not_found(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content=_error_body(exc))

    @app.exception_handler(ConflictError)
    async def _conflict(_: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content=_error_body(exc))

    @app.exception_handler(ValidationError)
    async def _validation(_: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content=_error_body(exc))

    @app.exception_handler(FusionError)
    async def _fusion_error(_: Request, exc: FusionError) -> JSONResponse:
        return JSONResponse(status_code=400, content=_error_body(exc))

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(api_router)
    return app


app = create_app()
