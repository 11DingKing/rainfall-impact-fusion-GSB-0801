from fastapi import APIRouter

from app.api.v1 import batches, events, observations

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(observations.router)
api_router.include_router(events.router)
api_router.include_router(batches.router)
