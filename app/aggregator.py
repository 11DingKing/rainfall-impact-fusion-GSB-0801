from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.enums import QUALITY_PRIORITY, QualityGrade, SourceType
from app.models import EventEvidence, ImpactEvent, Observation

def _event_key(region_code: str, started_at: datetime) -> str:
    seed = f"{region_code}|{started_at.astimezone(timezone.utc).isoformat()}"
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]
    return f"evt-{region_code}-{digest}"


def _sort_observations(observations: Iterable[Observation]) -> list[Observation]:
    eligible = [
        o for o in observations
        if not o.is_duplicate and QualityGrade(o.quality) is not QualityGrade.REJECTED
    ]
    superseded_ids = {
        o.corrects_observation_id
        for o in eligible
        if o.is_correction and o.corrects_observation_id
    }
    chain_predecessors = {
        o.observation_id
        for o in eligible
        if o.succeeded_by_observation_id
    }
    excluded_ids = superseded_ids | chain_predecessors
    eligible = [o for o in eligible if o.observation_id not in excluded_ids]

    def sort_key(o: Observation):
        quality_rank = -QUALITY_PRIORITY[QualityGrade(o.quality)]
        return (
            o.occurred_at.astimezone(timezone.utc),
            o.received_at.astimezone(timezone.utc),
            quality_rank,
            o.observation_id,
        )

    eligible.sort(key=sort_key)
    return eligible


def _cluster_by_region(
    observations: list[Observation], window: timedelta
) -> dict[tuple[str, datetime], list[Observation]]:
    by_region: dict[str, list[Observation]] = defaultdict(list)
    for o in observations:
        by_region[o.region_code].append(o)

    clusters: dict[tuple[str, datetime], list[Observation]] = {}
    for region, items in by_region.items():
        items.sort(key=lambda o: (o.occurred_at, o.observation_id))
        current: list[Observation] = []
        current_start: datetime | None = None
        last_time: datetime | None = None
        for o in items:
            if not current:
                current = [o]
                current_start = o.occurred_at
                last_time = o.occurred_at
                continue
            assert last_time is not None and current_start is not None
            gap = o.occurred_at - last_time
            if gap <= window:
                current.append(o)
                last_time = o.occurred_at
            else:
                clusters[(region, current_start)] = current
                current = [o]
                current_start = o.occurred_at
                last_time = o.occurred_at
        if current and current_start is not None:
            clusters[(region, current_start)] = current
    return clusters


def _summarize(cluster: list[Observation]) -> tuple[str, dict[str, Any]]:
    qualities = [QualityGrade(o.quality) for o in cluster]
    dominant = max(qualities, key=lambda q: QUALITY_PRIORITY[q])

    summary: dict[str, Any] = {
        "sources": sorted({o.source_type for o in cluster}),
        "rainfall_mm": None,
        "water_level_m": None,
        "highest_severity": None,
        "hazard_statuses": [],
        "report_texts": [],
    }

    rainfall_values: list[float] = []
    water_values: list[float] = []
    severities: list[str] = []
    hazard_statuses: list[str] = []
    reports: list[str] = []

    severity_rank = {"info": 0, "minor": 1, "moderate": 2, "major": 3, "critical": 4}

    for o in cluster:
        src = SourceType(o.source_type)
        if src is SourceType.RAINFALL and isinstance(o.value, (int, float)):
            rainfall_values.append(float(o.value))
        elif src is SourceType.WATER_LEVEL and isinstance(o.value, (int, float)):
            water_values.append(float(o.value))
        elif src is SourceType.FIELD_REPORT:
            if isinstance(o.value, str):
                reports.append(o.value)
            sev = o.raw_payload.get("severity") if isinstance(o.raw_payload, dict) else None
            if isinstance(sev, str) and sev.lower() in severity_rank:
                severities.append(sev.lower())
        elif src is SourceType.HAZARD_POINT and isinstance(o.value, str):
            hazard_statuses.append(o.value)

    if rainfall_values:
        summary["rainfall_mm"] = round(sum(rainfall_values), 6)
    if water_values:
        summary["water_level_m"] = round(max(water_values), 6)
    if severities:
        summary["highest_severity"] = max(severities, key=lambda s: severity_rank[s])
    if hazard_statuses:
        summary["hazard_statuses"] = sorted(set(hazard_statuses))
    if reports:
        summary["report_texts"] = reports

    return dominant.value, summary


def _explanation_chain(
    cluster: list[Observation],
    dominant: str,
    all_observations: list[Observation],
) -> list[dict[str, Any]]:
    by_id = {o.observation_id: o for o in all_observations if not o.is_duplicate}

    lineage_order: list[Observation] = []
    lineage_seen: set[str] = set()
    heads_in_cluster = {
        o.observation_id
        for o in cluster
        if o.is_correction or any(
            other.corrects_observation_id == o.observation_id for other in cluster
        )
    }
    for head_id in sorted(heads_in_cluster):
        chain: list[Observation] = []
        cur = by_id.get(head_id)
        guard = 0
        while cur is not None and guard < 256:
            if cur.observation_id in lineage_seen:
                break
            lineage_seen.add(cur.observation_id)
            chain.append(cur)
            parent_id = cur.corrects_observation_id if cur.is_correction else None
            cur = by_id.get(parent_id) if parent_id else None
            guard += 1
        chain.reverse()
        lineage_order.extend(chain)

    regular = [o for o in cluster if o.observation_id not in lineage_seen]
    regular.sort(
        key=lambda o: (
            -QUALITY_PRIORITY[QualityGrade(o.quality)],
            o.occurred_at,
            o.observation_id,
        )
    )

    chain: list[dict[str, Any]] = []
    cluster_ids = {c.observation_id for c in cluster}
    for o in lineage_order:
        in_cluster = o.observation_id in cluster_ids
        if in_cluster:
            role = "primary" if o.quality == dominant else "supporting"
        else:
            role = "lineage"
        entry = {
            "observation_id": o.observation_id,
            "source_type": o.source_type,
            "quality": o.quality,
            "occurred_at": o.occurred_at.astimezone(timezone.utc).isoformat(),
            "value": o.value,
            "unit": o.unit,
            "role": role,
        }
        if o.is_correction and o.corrects_observation_id:
            entry["corrects"] = o.corrects_observation_id
        chain.append(entry)

    for o in regular:
        entry = {
            "observation_id": o.observation_id,
            "source_type": o.source_type,
            "quality": o.quality,
            "occurred_at": o.occurred_at.astimezone(timezone.utc).isoformat(),
            "value": o.value,
            "unit": o.unit,
        }
        if o.is_correction and o.corrects_observation_id:
            entry["corrects"] = o.corrects_observation_id
        entry["role"] = "primary" if o.quality == dominant else "supporting"
        chain.append(entry)

    return chain


def recompute_events(db: Session, batch_id: str | None = None) -> list[ImpactEvent]:
    settings = get_settings()
    window = timedelta(minutes=settings.event_window_minutes)

    observations = list(db.execute(select(Observation)).scalars().all())
    eligible = _sort_observations(observations)
    clusters = _cluster_by_region(eligible, window)

    now = datetime.now(timezone.utc)
    existing_active = list(
        db.execute(select(ImpactEvent).where(ImpactEvent.is_active.is_(True))).scalars().all()
    )
    for evt in existing_active:
        evt.is_active = False
        db.execute(
            EventEvidence.__table__.delete().where(EventEvidence.event_id == evt.id)
        )

    new_events: list[ImpactEvent] = []
    for (region, started_at), cluster in clusters.items():
        old_version = db.execute(
            select(ImpactEvent)
            .where(ImpactEvent.event_key == _event_key(region, started_at))
            .order_by(ImpactEvent.version.desc())
        ).scalars().first()
        version = (old_version.version + 1) if old_version else 1
        event_key = _event_key(region, started_at)

        if old_version is not None:
            old_version.superseded_by_id = None

        dominant, summary = _summarize(cluster)
        ended_at = max(o.occurred_at for o in cluster)
        chain = _explanation_chain(cluster, dominant, observations)

        event = ImpactEvent(
            event_key=event_key,
            version=version,
            region_code=region,
            started_at=started_at,
            ended_at=ended_at,
            generated_at=now,
            is_active=True,
            evidence_count=len(cluster),
            dominant_quality=dominant,
            summary=summary,
            explanation_chain=chain,
            batch_id=batch_id,
        )
        db.add(event)
        db.flush()

        for o in cluster:
            role = "primary" if o.quality == dominant else "supporting"
            db.add(
                EventEvidence(
                    event_id=event.id,
                    observation_id=o.observation_id,
                    source_type=o.source_type,
                    occurred_at=o.occurred_at,
                    quality=o.quality,
                    role=role,
                )
            )
        if old_version is not None:
            old_version.superseded_by_id = event.id

        new_events.append(event)

    return new_events
