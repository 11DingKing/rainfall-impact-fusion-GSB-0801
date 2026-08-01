from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.models.observation import IngestionBatch
from app.schemas.batch import BatchOut

router = APIRouter(prefix="/batches", tags=["batches"])


@router.get("/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: str, db: Session = Depends(get_db)) -> BatchOut:
    row = db.get(IngestionBatch, batch_id)
    if row is None:
        raise HTTPException(status_code=404, detail="batch not found")
    return BatchOut.model_validate(row)
