from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.observation import ImpactEvent, Observation
from app.schemas.observation import ObservationOut


def serialize_observation(session: Session, obs: Observation) -> ObservationOut:
    corrects_id: str | None = None
    if obs.corrected_id is not None:
        original = session.get(Observation, obs.corrected_id)
        if original is not None:
            corrects_id = original.observation_id
    return ObservationOut(
        observation_id=obs.observation_id,
        source_type=obs.source_type,
        region_code=obs.region_code,
        occurred_at=obs.occurred_at,
        received_at=obs.received_at,
        quality=obs.quality,
        value=obs.value,
        unit=obs.unit,
        original_payload=obs.original_payload,
        corrects_observation_id=corrects_id,
        batch_id=obs.batch_id,
        created_at=obs.created_at,
    )


def serialize_event(event: ImpactEvent) -> dict:
    return {
        "event_key": event.event_key,
        "region_code": event.region_code,
        "started_at": event.started_at,
        "ended_at": event.ended_at,
        "version": event.version,
        "version_hash": event.version_hash,
        "status": event.status,
        "summary": event.summary,
        "explanation": event.explanation,
        "created_at": event.created_at,
        "updated_at": event.updated_at,
    }
