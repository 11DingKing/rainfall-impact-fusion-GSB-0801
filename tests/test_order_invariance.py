from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db.session import Base
from app.models.observation import ImpactEvent
from app.schemas.observation import (
    FieldReportInput,
    HazardPointInput,
    IngestRequest,
    RainfallInput,
    WaterLevelInput,
)
from app.services.ingestion import ingest_batch

BASE_TIME = datetime(2026, 7, 14, 23, 0, tzinfo=UTC)
REGIONS = ["330106", "330100"]
QUALITIES = ["verified", "provisional", "estimated", "missing"]


@dataclass(frozen=True)
class Spec:
    obs_id: str
    source: str
    region: str
    offset_minutes: int
    received_delta: int
    quality: str | None
    value: float | None
    corrects: str | None


@st.composite
def specs_strategy(draw):
    n = draw(st.integers(min_value=1, max_value=14))
    specs: list[Spec] = []
    for i in range(n):
        source = draw(st.sampled_from(["rainfall", "water_level", "field_report", "hazard_point"]))
        region = draw(st.sampled_from(REGIONS))
        offset = draw(st.integers(min_value=-30, max_value=540))
        received_delta = draw(st.integers(min_value=1, max_value=180))
        quality = draw(st.sampled_from(QUALITIES + [None]))
        if source in ("rainfall", "water_level"):
            value = draw(
                st.one_of(
                    st.none(),
                    st.floats(
                        min_value=0.0,
                        max_value=200.0,
                        allow_nan=False,
                        allow_infinity=False,
                    ),
                    st.just(0.0),
                )
            )
        else:
            value = 1.0
        corrects = None
        if i > 0 and draw(st.booleans()):
            same_source = [s for s in specs if s.source == source]
            if same_source:
                corrects = draw(st.sampled_from(same_source)).obs_id
        specs.append(
            Spec(
                obs_id=f"o{i}",
                source=source,
                region=region,
                offset_minutes=offset,
                received_delta=received_delta,
                quality=quality,
                value=value,
                corrects=corrects,
            )
        )

    # Sprinkle exact duplicates to exercise idempotency.
    duplicates = draw(st.lists(st.sampled_from(specs), max_size=4))
    return specs + duplicates


def _to_input(spec: Spec):
    occurred = BASE_TIME + timedelta(minutes=spec.offset_minutes)
    received = occurred + timedelta(minutes=spec.received_delta)
    common = dict(
        observation_id=spec.obs_id,
        region_code=spec.region,
        occurred_at=occurred.isoformat(),
        received_at=received.isoformat(),
        quality=spec.quality,
        corrects_observation_id=spec.corrects,
    )
    if spec.source == "rainfall":
        return RainfallInput(
            station_id="STA", rainfall=spec.value, unit="mm", **common
        )
    if spec.source == "water_level":
        return WaterLevelInput(
            station_id="RIV", level=spec.value, unit="m", **common
        )
    if spec.source == "field_report":
        return FieldReportInput(
            report_type="road_flooding", severity="warning", **common
        )
    return HazardPointInput(point_id="HZP", hazard_type="slope", status="concern", **common)


def _respect_dependencies(ordering: list[int], specs: list[Spec]) -> list[int]:
    """Return a valid ingestion order where every correction follows its target.

    The shuffled order is preserved as much as possible; a correction is only
    deferred until after its target, which still exercises a wide variety of
    valid interleavings.
    """
    by_id = {s.obs_id: i for i, s in enumerate(specs)}
    placed: set[int] = set()
    result: list[int] = []
    for idx in ordering:
        dep = specs[idx].corrects
        if dep is not None and by_id[dep] not in placed:
            continue
        if idx not in placed:
            result.append(idx)
            placed.add(idx)
    while len(result) < len(ordering):
        progressed = False
        for idx in ordering:
            if idx in placed:
                continue
            dep = specs[idx].corrects
            if dep is None or by_id[dep] in placed:
                result.append(idx)
                placed.add(idx)
                progressed = True
        if not progressed:
            remaining = [i for i in ordering if i not in placed]
            result.extend(remaining)
            break
    return result


def _run(specs: list[Spec], ordering: list[int], seed: int) -> dict:
    rng = random.Random(seed)
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", auto_aggregate=True)

    valid_order = _respect_dependencies(ordering, specs)
    ordered = [specs[i] for i in valid_order]

    batch_count = rng.randint(1, min(4, len(ordered)))
    cuts = (
        sorted(rng.sample(range(1, len(ordered)), batch_count - 1))
        if batch_count > 1
        else []
    )
    raw_batches: list[list[Spec]] = []
    start = 0
    for cut in cuts:
        raw_batches.append(ordered[start:cut])
        start = cut
    raw_batches.append(ordered[start:])

    # Ensure no observation_id repeats within a single batch; push duplicates to
    # later batches where idempotent ingestion handles them.
    batches: list[list[Spec]] = []
    pending = list(raw_batches)
    while pending:
        current = pending.pop(0)
        carry: list[Spec] = []
        seen: set[str] = set()
        kept: list[Spec] = []
        for item in current:
            if item.obs_id in seen:
                carry.append(item)
            else:
                seen.add(item.obs_id)
                kept.append(item)
        if kept:
            batches.append(kept)
        if carry:
            pending.insert(0, carry)

    with Session() as session:
        for batch in batches:
            if not batch:
                continue
            ingest_batch(
                session,
                IngestRequest(items=[_to_input(s) for s in batch]),
                settings,
            )

        events = session.scalars(select(ImpactEvent).order_by(ImpactEvent.event_key)).all()
        snapshot = {
            e.event_key: {
                "version": e.version,
                "version_hash": e.version_hash,
                "started_at": e.started_at.isoformat(),
                "ended_at": e.ended_at.isoformat(),
                "summary": e.summary,
                "explanation": [
                    (
                        item["observation_id"],
                        item["source_type"],
                        item["quality"],
                        item["quality_rank"],
                        item["value"],
                        item["is_active"],
                        item["role"],
                        item["corrects_observation_id"],
                    )
                    for item in e.explanation
                ],
            }
            for e in events
        }
    engine.dispose()
    return snapshot


@settings(max_examples=60, deadline=None)
@given(specs=specs_strategy(), seed=st.integers(min_value=0, max_value=10_000))
def test_event_fusion_is_order_invariant(specs, seed):
    indices = list(range(len(specs)))
    ordering_a = indices[:]
    rng = random.Random(seed)
    rng.shuffle(ordering_a)
    ordering_b = indices[:]
    rng.shuffle(ordering_b)
    if ordering_a == ordering_b and len(ordering_b) > 1:
        ordering_b[0], ordering_b[1] = ordering_b[1], ordering_b[0]

    snapshot_a = _run(specs, ordering_a, seed)
    snapshot_b = _run(specs, ordering_b, seed + 1)

    assert snapshot_a == snapshot_b
    for event in snapshot_a.values():
        explanation = event["explanation"]
        ranks = [e[3] for e in explanation]
        assert ranks == sorted(ranks, reverse=True)
        obs_ids = [e[0] for e in explanation]
        assert len(obs_ids) == len(set(obs_ids))


def test_cross_utc_day_observations_cluster_together():
    specs = [
        Spec("a", "rainfall", "330106", 30, 5, "verified", 10.0, None),
        Spec("b", "rainfall", "330106", 90, 5, "provisional", 12.0, None),
    ]
    snapshot = _run(specs, [0, 1], seed=1)
    assert len(snapshot) == 1
    event = next(iter(snapshot.values()))
    assert event["started_at"].endswith("23:30:00+00:00")
    assert event["ended_at"].endswith("00:30:00+00:00")


def test_same_occurred_at_different_received_at_keeps_higher_quality_active():
    specs = [
        Spec("a", "rainfall", "330106", 0, 10, "verified", 5.0, None),
        Spec("b", "rainfall", "330106", 0, 60, "provisional", 9.0, "a"),
    ]
    snapshot = _run(specs, [1, 0], seed=7)
    event = next(iter(snapshot.values()))
    explanation = {e[0]: e for e in event["explanation"]}
    assert explanation["a"][5] is True
    assert explanation["b"][5] is False
    assert event["summary"]["rainfall_total_mm"] == 5.0
