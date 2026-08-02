from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.database import get_engine, get_session_factory
from app.enums import SourceType
from app.ingestion import IngestionService
from app.models import Base, Observation

CST = timezone(timedelta(hours=8))

SEED_ITEMS: list[tuple[SourceType, list[dict]]] = [
    (
        SourceType.RAINFALL,
        [
            {
                "observation_id": "rain-seed-001",
                "region_code": "350200",
                "station_id": "ST-RAIN-01",
                "occurred_at": datetime(2026, 8, 1, 9, 0, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 9, 5, tzinfo=CST),
                "quality": "verified",
                "value": 42.5,
                "unit": "mm",
            },
            {
                "observation_id": "rain-seed-002",
                "region_code": "350200",
                "station_id": "ST-RAIN-02",
                "occurred_at": datetime(2026, 8, 1, 10, 0, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 10, 7, tzinfo=CST),
                "quality": "missing",
                "value": None,
                "unit": "mm",
            },
        ],
    ),
    (
        SourceType.WATER_LEVEL,
        [
            {
                "observation_id": "water-seed-001",
                "region_code": "350200",
                "station_id": "ST-WATER-01",
                "occurred_at": datetime(2026, 8, 1, 9, 30, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 9, 36, tzinfo=CST),
                "quality": "provisional",
                "value": 5.86,
                "unit": "m",
            }
        ],
    ),
    (
        SourceType.FIELD_REPORT,
        [
            {
                "observation_id": "report-seed-001",
                "region_code": "350200",
                "reporter": "duty-officer-chen",
                "occurred_at": datetime(2026, 8, 1, 10, 15, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 10, 20, tzinfo=CST),
                "quality": "provisional",
                "value": "环岛干道 K12+300 道路积水约 30cm，车辆缓行",
                "severity": "moderate",
                "location": "环岛干道 K12+300",
            }
        ],
    ),
    (
        SourceType.HAZARD_POINT,
        [
            {
                "observation_id": "hazard-seed-001",
                "region_code": "350200",
                "point_id": "HP-SLOPE-07",
                "occurred_at": datetime(2026, 8, 1, 10, 45, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 10, 50, tzinfo=CST),
                "quality": "provisional",
                "value": "watch",
            }
        ],
    ),
    (
        SourceType.RAINFALL,
        [
            {
                "observation_id": "rain-20260731-001",
                "region_code": "330102",
                "station_id": "ST-330102-01",
                "occurred_at": datetime(2026, 8, 1, 3, 30, tzinfo=CST),
                "received_at": datetime(2026, 8, 1, 3, 35, tzinfo=CST),
                "quality": "provisional",
                "value": 40.0,
                "unit": "mm",
            }
        ],
    ),
]


def seed() -> None:
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        existing = db.execute(
            select(Observation).where(
                Observation.observation_id.in_([
                    "rain-seed-001",
                    "rain-seed-002",
                    "water-seed-001",
                    "report-seed-001",
                    "hazard-seed-001",
                    "rain-20260731-001",
                ])
            )
        ).scalars().all()
        if existing:
            print(f"seed skipped: {len(existing)} seed observations already present")
            return

        service = IngestionService(db)
        for source, items in SEED_ITEMS:
            result = service.ingest(source, items)
            print(f"seeded {source.value}: {result['succeeded']}/{result['total']}")


if __name__ == "__main__":
    seed()
