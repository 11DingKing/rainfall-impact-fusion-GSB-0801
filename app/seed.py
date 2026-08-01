from __future__ import annotations

from sqlalchemy import select

from app.config import get_settings
from app.db.session import Base, SessionLocal, engine
from app.models.observation import Observation
from app.schemas.observation import (
    FieldReportInput,
    HazardPointInput,
    IngestRequest,
    RainfallInput,
    WaterLevelInput,
)
from app.services.ingestion import ingest_batch

REGION_CODE = "330106"
SEED_BATCH_ID = "seed-0001"

SEED_ITEMS = [
    RainfallInput(
        observation_id="rain-001",
        region_code=REGION_CODE,
        occurred_at="2026-07-15T07:30:00+08:00",
        received_at="2026-07-15T07:35:00+08:00",
        station_id="STA-001",
        rainfall=42.5,
        unit="mm",
        quality="verified",
    ),
    RainfallInput(
        observation_id="rain-002",
        region_code=REGION_CODE,
        occurred_at="2026-07-15T08:30:00+08:00",
        received_at="2026-07-15T08:35:00+08:00",
        station_id="STA-001",
        rainfall=None,
        unit="mm",
        quality="missing",
    ),
    WaterLevelInput(
        observation_id="wl-001",
        region_code=REGION_CODE,
        occurred_at="2026-07-15T10:30:00+08:00",
        received_at="2026-07-15T10:32:00+08:00",
        station_id="RIV-001",
        level=5.86,
        unit="m",
        quality="provisional",
    ),
    FieldReportInput(
        observation_id="fr-001",
        region_code=REGION_CODE,
        occurred_at="2026-07-15T11:00:00+08:00",
        received_at="2026-07-15T11:10:00+08:00",
        report_type="road_flooding",
        location="Xihu Road near STA-001",
        description="Road flooding reported by duty patrol.",
        severity="warning",
    ),
    HazardPointInput(
        observation_id="hp-001",
        region_code=REGION_CODE,
        occurred_at="2026-07-15T11:30:00+08:00",
        received_at="2026-07-15T11:35:00+08:00",
        point_id="HZP-001",
        hazard_type="slope",
        status="concern",
        description="Slope under close watch following rainfall.",
    ),
]


def seed() -> None:
    Base.metadata.create_all(bind=engine)
    settings = get_settings()

    with SessionLocal() as session:
        existing_ids = set(
            session.scalars(
                select(Observation.observation_id).where(
                    Observation.observation_id.in_([i.observation_id for i in SEED_ITEMS])
                )
            ).all()
        )
        if existing_ids:
            print(f"Seed skipped: {len(existing_ids)} seed observations already exist.")
            return

        request = IngestRequest(batch_id=SEED_BATCH_ID, items=SEED_ITEMS)
        result = ingest_batch(session, request, settings)
        print(
            f"Seeded {result.accepted} observations "
            f"(duplicates={result.duplicates}, corrected={result.corrected}); "
            f"events={result.event_keys}"
        )


if __name__ == "__main__":
    seed()
