from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.aggregator import recompute_events
from app.enums import QualityGrade, SourceType
from app.models import IngestionBatch, Observation
from app.standardizer import ValidationError, standardize


class IngestionService:
    def __init__(self, db: Session):
        self.db = db

    def _find_canonical(self, observation_id: str) -> Observation | None:
        return self.db.execute(
            select(Observation)
            .where(Observation.observation_id == observation_id)
            .where(Observation.is_duplicate.is_(False))
            .order_by(Observation.received_at.asc(), Observation.id.asc())
        ).scalars().first()

    def _target_exists(self, corrects_id: str | None) -> bool:
        if not corrects_id:
            return True
        return self.db.execute(
            select(Observation).where(Observation.observation_id == corrects_id)
        ).scalar_one_or_none() is not None

    def ingest(
        self,
        source: SourceType,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        batch_id = f"batch-{uuid.uuid4().hex}"
        batch = IngestionBatch(batch_id=batch_id, total=len(items), status="running")
        self.db.add(batch)
        self.db.flush()

        results: list[dict[str, Any]] = []
        accepted_records: list[Observation] = []

        try:
            for item in items:
                try:
                    normalized = standardize(source, item)
                    if not self._target_exists(normalized["corrects_observation_id"]):
                        raise ValidationError(
                            f"correction target {normalized['corrects_observation_id']} not found"
                        )

                    canonical = self._find_canonical(normalized["observation_id"])
                    if canonical is not None and not normalized["is_correction"]:
                        results.append(
                            {
                                "observation_id": normalized["observation_id"],
                                "accepted": True,
                                "duplicate": True,
                                "correction": False,
                                "quality": canonical.quality,
                                "value": canonical.value,
                                "unit": canonical.unit,
                                "error": None,
                            }
                        )
                        continue

                    obs = Observation(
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
                        is_correction=normalized["is_correction"],
                        corrects_observation_id=normalized["corrects_observation_id"],
                    )
                    self.db.add(obs)
                    self.db.flush()
                    accepted_records.append(obs)
                    results.append(
                        {
                            "observation_id": obs.observation_id,
                            "accepted": True,
                            "duplicate": False,
                            "correction": obs.is_correction,
                            "quality": obs.quality,
                            "value": obs.value,
                            "unit": obs.unit,
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "observation_id": str(item.get("observation_id", "<unknown>")),
                            "accepted": False,
                            "duplicate": False,
                            "correction": False,
                            "quality": str(item.get("quality", "")),
                            "value": item.get("value"),
                            "unit": item.get("unit"),
                            "error": str(exc),
                        }
                    )
                    raise

            recompute_events(self.db, batch_id=batch_id)

            succeeded = sum(1 for r in results if r["accepted"])
            failed = len(results) - succeeded
            batch.status = "committed" if failed == 0 else "partial"
            batch.succeeded = succeeded
            batch.failed = failed
            batch.committed_at = datetime.now(timezone.utc)
            self.db.commit()

            return {
                "batch_id": batch_id,
                "status": batch.status,
                "total": len(items),
                "succeeded": succeeded,
                "failed": failed,
                "results": results,
            }
        except Exception:
            self.db.rollback()
            raise
