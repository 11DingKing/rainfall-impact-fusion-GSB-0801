from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models.enums import BatchStatus
from app.models.observation import ImpactEvent, IngestionBatch, Observation
from app.schemas.observation import IngestRequest, IngestResult
from app.services.aggregator import rebuild_events
from app.services.corrections import assert_expected_predecessor, lock_correction_chain
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.standardizer import StandardizedRecord, standardize


def _is_exact_duplicate(
    existing: Observation, std: StandardizedRecord, corrected_pk: int | None
) -> bool:
    return (
        existing.source_type == std.source_type
        and existing.region_code == std.region_code
        and existing.occurred_at == std.occurred_at
        and existing.received_at == std.received_at
        and existing.quality == std.quality
        and existing.unit == std.unit
        and existing.value == std.value
        and dict(existing.original_payload or {}) == std.original_payload
        and existing.corrected_id == corrected_pk
    )


def _resolve_corrected_pk(session: Session, corrects_observation_id: str) -> int:
    """Look up the target row's primary key for a correction (no row lock)."""
    target = session.scalars(
        select(Observation.id).where(
            Observation.observation_id == corrects_observation_id
        )
    ).first()
    if target is None:
        raise NotFoundError(
            f"corrects_observation_id '{corrects_observation_id}' does not exist"
        )
    return target


def ingest_batch(
    session: Session, request: IngestRequest, settings: Settings
) -> IngestResult:
    """Ingest a batch atomically.

    All records are validated and standardized first.  The database write,
    correction resolution and re-aggregation happen in a single transaction;
    any failure rolls everything back so no half aggregation survives.
    """
    standardized: list[StandardizedRecord] = [standardize(item) for item in request.items]

    batch_id = request.batch_id or uuid.uuid4().hex
    if session.get(IngestionBatch, batch_id) is not None:
        raise ConflictError(f"batch_id '{batch_id}' already exists")

    duplicates = 0
    corrected = 0
    accepted_records: list[tuple[StandardizedRecord, int | None]] = []
    affected_regions: set[str] = set()

    try:
        batch = IngestionBatch(
            batch_id=batch_id,
            status=BatchStatus.PENDING,
            received_count=len(standardized),
        )
        session.add(batch)
        session.flush()

        for std in standardized:
            if (
                std.corrects_observation_id is not None
                and std.corrects_observation_id == std.observation_id
            ):
                raise ValidationError("A correction must use a new observation_id")

            existing = session.scalars(
                select(Observation).where(
                    Observation.observation_id == std.observation_id
                )
            ).first()

            corrected_pk: int | None = None
            if std.corrects_observation_id is not None:
                corrected_pk = _resolve_corrected_pk(
                    session, std.corrects_observation_id
                )

            # Duplicate detection runs BEFORE the chain lock so re-delivering an
            # already-committed correction is idempotent even if the chain head
            # has advanced past the client's expected predecessor.
            if existing is not None:
                if _is_exact_duplicate(existing, std, corrected_pk):
                    duplicates += 1
                    continue
                raise ConflictError(
                    f"observation_id '{std.observation_id}' already exists with different data; "
                    "submit a correction with a new observation_id instead of overwriting"
                )

            if std.corrects_observation_id is not None:
                _, active, _ = lock_correction_chain(
                    session, std.corrects_observation_id
                )
                assert_expected_predecessor(
                    active, std.expected_active_observation_id
                )

            obs = Observation(
                observation_id=std.observation_id,
                source_type=std.source_type,
                region_code=std.region_code,
                occurred_at=std.occurred_at,
                received_at=std.received_at,
                quality=std.quality,
                value=std.value,
                unit=std.unit,
                original_payload=std.original_payload,
                corrected_id=corrected_pk,
                batch_id=batch_id,
            )
            session.add(obs)
            session.flush()
            accepted_records.append((std, corrected_pk))
            if corrected_pk is not None:
                corrected += 1
            affected_regions.add(std.region_code)

        if accepted_records and settings.auto_aggregate:
            rebuild_events(session, settings.event_gap_minutes)

        batch.accepted_count = len(accepted_records)
        batch.status = BatchStatus.COMMITTED
        batch.completed_at = datetime.now(UTC)
        session.flush()

        event_keys: list[str] = []
        if affected_regions:
            event_keys = list(
                session.scalars(
                    select(ImpactEvent.event_key)
                    .where(ImpactEvent.region_code.in_(sorted(affected_regions)))
                    .order_by(ImpactEvent.event_key)
                ).all()
            )

        session.commit()
    except Exception:
        session.rollback()
        raise

    return IngestResult(
        batch_id=batch_id,
        accepted=len(accepted_records),
        duplicates=duplicates,
        corrected=corrected,
        event_keys=event_keys,
    )
