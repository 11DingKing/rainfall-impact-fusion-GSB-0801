from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.models.enums import BatchStatus
from app.schemas.common import RFC3339DateTime


class BatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    batch_id: str
    status: BatchStatus
    received_count: int
    accepted_count: int
    error: str | None
    created_at: RFC3339DateTime
    completed_at: RFC3339DateTime | None
