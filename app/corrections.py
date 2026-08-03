from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.aggregator import recompute_events
from app.enums import SourceType
from app.models import IngestionBatch, Observation
from app.standardizer import ValidationError, standardize


CORRECTION_CONFLICT_CODE = "CORRECTION_CHAIN_CONFLICT"
CORRECTION_DUPLICATE_CODE = "CORRECTION_ALREADY_EXISTS"
CORRECTION_TARGET_NOT_FOUND_CODE = "CORRECTION_TARGET_NOT_FOUND"


class CorrectionConflict(Exception):
    def __init__(self, current_head: str, attempted_predecessor: str):
        self.current_head = current_head
        self.attempted_predecessor = attempted_predecessor
        super().__init__(
            f"expected predecessor {attempted_predecessor} is no longer the active head; "
            f"current head is {current_head}"
        )


class CorrectionDuplicate(Exception):
    def __init__(self, observation_id: str):
        self.observation_id = observation_id
        super().__init__(f"correction observation {observation_id} already exists")


class CorrectionTargetNotFound(Exception):
    def __init__(self, observation_id: str):
        self.observation_id = observation_id
        super().__init__(f"correction target {observation_id} not found")


def _resolve_chain_head(db: Session, original_id: str) -> Observation | None:
    current = db.execute(
        select(Observation).where(Observation.observation_id == original_id)
    ).scalars().first()
    if current is None:
        return None
    seen = {current.observation_id}
    while current.succeeded_by_observation_id:
        nxt_id = current.succeeded_by_observation_id
        if nxt_id in seen:
            raise RuntimeError(f"cyclic correction chain detected at {nxt_id}")
        seen.add(nxt_id)
        nxt = db.execute(
            select(Observation).where(Observation.observation_id == nxt_id)
        ).scalars().first()
        if nxt is None:
            break
        current = nxt
    return current


def submit_correction(db: Session, source: SourceType, payload: dict[str, Any]) -> dict[str, Any]:
    required_fields = ["observation_id", "corrects_observation_id", "expected_predecessor_id"]
    for field in required_fields:
        if not payload.get(field):
            raise ValidationError(f"{field} is required")

    candidate_id = str(payload["observation_id"]).strip()
    corrects_id = str(payload["corrects_observation_id"]).strip()
    expected_head_id = str(payload["expected_predecessor_id"]).strip()

    existing_candidate = db.execute(
        select(Observation).where(Observation.observation_id == candidate_id)
    ).scalars().first()
    if existing_candidate is not None:
        if (
            existing_candidate.is_correction
            and existing_candidate.corrects_observation_id == expected_head_id
        ):
            return {
                "observation_id": existing_candidate.observation_id,
                "corrects_observation_id": existing_candidate.corrects_observation_id,
                "previous_head_observation_id": existing_candidate.corrects_observation_id,
                "quality": existing_candidate.quality,
                "value": existing_candidate.value,
                "unit": existing_candidate.unit,
                "explanation": [
                    f"correction {candidate_id} already present; re-delivery is idempotent",
                    "chain head unchanged",
                ],
            }
        raise CorrectionDuplicate(candidate_id)

    original = db.execute(
        select(Observation).where(Observation.observation_id == corrects_id)
    ).scalars().first()
    if original is None:
        raise CorrectionTargetNotFound(corrects_id)

    current_head = _resolve_chain_head(db, corrects_id)
    if current_head is None:
        raise CorrectionTargetNotFound(corrects_id)

    if current_head.observation_id != expected_head_id:
        raise CorrectionConflict(
            current_head=current_head.observation_id,
            attempted_predecessor=expected_head_id,
        )

    normalized = standardize(source, payload)

    batch_id = f"corr-{uuid.uuid4().hex}"
    batch = IngestionBatch(
        batch_id=batch_id,
        total=1,
        succeeded=0,
        failed=0,
        status="running",
    )
    db.add(batch)
    db.flush()

    new_obs = Observation(
        observation_id=normalized["observation_id"],
        source_type=normalized["source_type"].value,
        region_code=normalized["region_code"],
        station_id=normalized["station_id"],
        occurred_at=normalized["occurred_at"],
        received_at=normalized["received_at"],
        quality=normalized["quality"].value,
        value=normalized["value"],
        unit=normalized["unit"],
        raw_payload=normalized["raw_payload"],
        is_duplicate=False,
        is_correction=True,
        corrects_observation_id=current_head.observation_id,
        succeeded_by_observation_id=None,
    )
    db.add(new_obs)
    db.flush()

    current_head.succeeded_by_observation_id = new_obs.observation_id

    recompute_events(db, batch_id=batch_id)

    batch.status = "committed"
    batch.succeeded = 1
    batch.committed_at = datetime.now(timezone.utc)
    db.commit()

    return {
        "observation_id": new_obs.observation_id,
        "corrects_observation_id": current_head.observation_id,
        "previous_head_observation_id": current_head.observation_id,
        "quality": new_obs.quality,
        "value": new_obs.value,
        "unit": new_obs.unit,
        "explanation": [
            f"appended correction {new_obs.observation_id} to chain rooted at {corrects_id}",
            f"previous active head {current_head.observation_id} is now superseded",
            "original observation is preserved and never overwritten",
        ],
    }
