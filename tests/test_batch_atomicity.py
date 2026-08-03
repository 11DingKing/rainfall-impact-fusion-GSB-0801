from __future__ import annotations

from sqlalchemy import func, select

from app.models.observation import ImpactEvent, Observation
from app.schemas.observation import IngestRequest, RainfallInput


def _rainfall(obs_id: str, value, quality: str = "verified", occurred="2026-07-15T08:00:00+08:00"):
    return RainfallInput(
        observation_id=obs_id,
        region_code="330106",
        occurred_at=occurred,
        received_at="2026-07-15T08:05:00+08:00",
        station_id="S1",
        rainfall=value,
        unit="mm",
        quality=quality,
    )


def test_batch_failure_leaves_no_partial_observations_or_events(client, db_session):
    good = _rainfall("r1", 10.0)
    bad = _rainfall("r2", 20.0)
    bad.corrects_observation_id = "ghost"

    before_obs = db_session.scalar(select(func.count()).select_from(Observation))
    before_events = db_session.scalar(select(func.count()).select_from(ImpactEvent))

    resp = client.post(
        "/api/v1/observations/ingest",
        json=IngestRequest(items=[good, bad]).model_dump(mode="json"),
    )
    assert resp.status_code == 404

    db_session.expire_all()
    after_obs = db_session.scalar(select(func.count()).select_from(Observation))
    after_events = db_session.scalar(select(func.count()).select_from(ImpactEvent))
    assert after_obs == before_obs
    assert after_events == before_events


def test_conflict_in_middle_rolls_back_entire_batch(client, db_session):
    client.post(
        "/api/v1/observations/ingest",
        json=IngestRequest(items=[_rainfall("r-existing", 5.0)]).model_dump(mode="json"),
    )
    db_session.expire_all()
    count_after_first = db_session.scalar(select(func.count()).select_from(Observation))

    resp = client.post(
        "/api/v1/observations/ingest",
        json=IngestRequest(
            items=[_rainfall("r-new", 1.0), _rainfall("r-existing", 999.0)]
        ).model_dump(mode="json"),
    )
    assert resp.status_code == 409

    db_session.expire_all()
    count_after_failed = db_session.scalar(select(func.count()).select_from(Observation))
    assert count_after_failed == count_after_first


def test_failed_batch_does_not_persist_batch_row(client, db_session):
    from app.models.observation import IngestionBatch

    bad = _rainfall("r2", 20.0)
    bad.corrects_observation_id = "ghost"
    resp = client.post(
        "/api/v1/observations/ingest",
        json=IngestRequest(items=[bad]).model_dump(mode="json"),
    )
    assert resp.status_code == 404
    # The batch row is rolled back together with observations.
    assert db_session.scalar(select(func.count()).select_from(IngestionBatch)) == 0


def test_successful_batch_persists_committed_record(client, db_session):
    from app.models.enums import BatchStatus
    from app.models.observation import IngestionBatch

    client.post(
        "/api/v1/observations/ingest",
        json=IngestRequest(batch_id="b-ok", items=[_rainfall("r1", 1.0)]).model_dump(mode="json"),
    )
    batch = db_session.get(IngestionBatch, "b-ok")
    assert batch is not None
    assert batch.status == BatchStatus.COMMITTED
    assert batch.accepted_count == 1
    assert batch.completed_at is not None
