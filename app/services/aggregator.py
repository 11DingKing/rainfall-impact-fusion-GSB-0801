from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.enums import Quality, SourceType
from app.models.observation import EventObservation, ImpactEvent, Observation
from app.services.quality import active_record_key


@dataclass(frozen=True, slots=True)
class Evidence:
    """Lightweight record used by the pure aggregation functions."""

    id: int
    observation_id: str
    source_type: SourceType
    region_code: str
    occurred_at: datetime
    received_at: datetime
    quality: Quality
    value: float | None
    unit: str
    corrected_pk: int | None
    original_payload: dict


def _sort_key(rec: Evidence) -> tuple:
    return (rec.occurred_at, rec.received_at, rec.observation_id)


def _explanation_key(rec: Evidence) -> tuple:
    return (-rec.quality.rank, rec.occurred_at, rec.received_at, rec.observation_id)


def build_correction_chains(records: Sequence[Evidence]) -> dict[int, list[Evidence]]:
    """Group records by their root original (following ``corrected_pk``)."""
    by_id: dict[int, Evidence] = {r.id: r for r in records}
    root_cache: dict[int, int] = {}

    def root_of(pk: int) -> int:
        if pk in root_cache:
            return root_cache[pk]
        path: list[int] = []
        current = pk
        while True:
            rec = by_id.get(current)
            if rec is None or rec.corrected_pk is None:
                break
            path.append(current)
            current = rec.corrected_pk
        for p in path:
            root_cache[p] = current
        root_cache[current] = current
        return current

    groups: dict[int, list[Evidence]] = {}
    for rec in records:
        root = root_of(rec.id)
        groups.setdefault(root, []).append(rec)
    return groups


def select_active(chain: Sequence[Evidence]) -> Evidence:
    """Pick the authoritative record of a correction chain.

    Priority: highest quality rank, then latest ``received_at``, then the
    lexicographically smallest ``observation_id``.  A lower-quality correction
    can therefore never downgrade a higher-quality original.
    """
    return max(
        chain,
        key=lambda r: active_record_key(r.quality.rank, r.received_at, r.observation_id),
    )


def cluster_active(active: Sequence[Evidence], gap_seconds: float) -> list[list[Evidence]]:
    """Gap-based clustering.

    Records are sorted by ``(occurred_at, received_at, observation_id)`` and a
    new cluster starts whenever the gap to the previous record exceeds
    ``gap_seconds``.  There is no day truncation, so clusters cross a UTC
    midnight naturally.
    """
    if not active:
        return []
    ordered = sorted(active, key=_sort_key)
    clusters: list[list[Evidence]] = [[ordered[0]]]
    for rec in ordered[1:]:
        last = clusters[-1][-1]
        if (rec.occurred_at - last.occurred_at).total_seconds() <= gap_seconds:
            clusters[-1].append(rec)
        else:
            clusters.append([rec])
    return clusters


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _summarize(active: Sequence[Evidence]) -> dict:
    rainfall = [
        r.value
        for r in active
        if r.source_type is SourceType.RAINFALL and r.value is not None
    ]
    rainfall_all = [r for r in active if r.source_type is SourceType.RAINFALL]
    water = [r for r in active if r.source_type is SourceType.WATER_LEVEL]
    water_vals = [r.value for r in water if r.value is not None]
    reports = [r for r in active if r.source_type is SourceType.FIELD_REPORT]
    hazards = [r for r in active if r.source_type is SourceType.HAZARD_POINT]

    latest_water = None
    if water:
        latest_water_rec = max(water, key=_sort_key)
        latest_water = latest_water_rec.value

    best = max((r.quality for r in active), key=lambda q: q.rank, default=Quality.MISSING)

    return {
        "rainfall_total_mm": round(sum(rainfall), 4) if rainfall else None,
        "rainfall_max_mm": max(rainfall) if rainfall else None,
        "rainfall_count": len(rainfall_all),
        "water_level_max_m": max(water_vals) if water_vals else None,
        "water_level_latest_m": latest_water,
        "water_level_count": len(water),
        "field_report_count": len(reports),
        "field_report_types": sorted({r.original_payload.get("report_type", "") for r in reports}),
        "hazard_point_count": len(hazards),
        "hazard_point_types": sorted({r.original_payload.get("hazard_type", "") for r in hazards}),
        "best_quality": best.value,
    }


def _event_key(region_code: str, started_at: datetime) -> str:
    hour = started_at.astimezone(UTC).strftime("%Y-%m-%dT%H")
    return f"{region_code}:{hour}"


def build_event(
    region_code: str,
    members: Sequence[Evidence],
    active_ids: set[int],
) -> dict:
    """Build a deterministic event dict for a cluster's member records."""
    ordered_members = sorted(members, key=_explanation_key)
    started_at = min(r.occurred_at for r in members)
    ended_at = max(r.occurred_at for r in members)

    explanation = [
        {
            "observation_id": r.observation_id,
            "source_type": r.source_type.value,
            "region_code": r.region_code,
            "occurred_at": _iso(r.occurred_at),
            "received_at": _iso(r.received_at),
            "quality": r.quality.value,
            "quality_rank": r.quality.rank,
            "value": r.value,
            "unit": r.unit,
            "is_active": r.id in active_ids,
            "role": "original" if r.corrected_pk is None else "correction",
            "corrects_observation_id": _corrected_obs_id(r, members),
        }
        for r in ordered_members
    ]

    active_records = [r for r in members if r.id in active_ids]
    summary = _summarize(active_records)
    event_key = _event_key(region_code, started_at)

    canonical = json.dumps(
        {
            "event_key": event_key,
            "region_code": region_code,
            "started_at": _iso(started_at),
            "ended_at": _iso(ended_at),
            "summary": summary,
            "members": explanation,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    version_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    version = int(version_hash[:8], 16)

    return {
        "event_key": event_key,
        "region_code": region_code,
        "started_at": started_at,
        "ended_at": ended_at,
        "version": version,
        "version_hash": version_hash,
        "status": "active",
        "summary": summary,
        "explanation": explanation,
        "members": [
            {
                "observation_pk": r.id,
                "is_active": r.id in active_ids,
                "role": "original" if r.corrected_pk is None else "correction",
                "quality_rank": r.quality.rank,
            }
            for r in ordered_members
        ],
    }


def _corrected_obs_id(rec: Evidence, members: Sequence[Evidence]) -> str | None:
    if rec.corrected_pk is None:
        return None
    for m in members:
        if m.id == rec.corrected_pk:
            return m.observation_id
    return None


def aggregate(records: Sequence[Evidence], gap_minutes: int) -> list[dict]:
    """Pure aggregation: evidence in -> deterministic event dicts out."""
    gap_seconds = gap_minutes * 60
    chains = build_correction_chains(records)

    active_by_chain: dict[int, Evidence] = {
        root: select_active(chain) for root, chain in chains.items()
    }
    active_ids = {r.id for r in active_by_chain.values()}

    by_region: dict[str, list[Evidence]] = {}
    for rec in active_by_chain.values():
        by_region.setdefault(rec.region_code, []).append(rec)

    events: list[dict] = []
    for region_code in sorted(by_region):
        for cluster in cluster_active(by_region[region_code], gap_seconds):
            active_cluster_ids = {r.id for r in cluster}
            chain_roots = {
                root for root, rec in active_by_chain.items() if rec.id in active_cluster_ids
            }
            members: list[Evidence] = []
            for root in chain_roots:
                members.extend(chains[root])
            events.append(build_event(region_code, members, active_ids))

    events.sort(key=lambda e: (e["region_code"], e["started_at"]))
    return events


def rebuild_events(session: Session, gap_minutes: int) -> list[str]:
    """Replace all impact events atomically using the current observations.

    Must be called inside an open transaction.  Old events are deleted and new
    ones inserted in the same transaction, so a failure leaves no partial
    aggregation behind.
    """
    rows = session.scalars(select(Observation).order_by(Observation.id)).all()
    evidence = [
        Evidence(
            id=r.id,
            observation_id=r.observation_id,
            source_type=r.source_type,
            region_code=r.region_code,
            occurred_at=r.occurred_at,
            received_at=r.received_at,
            quality=r.quality,
            value=r.value,
            unit=r.unit,
            corrected_pk=r.corrected_id,
            original_payload=r.original_payload,
        )
        for r in rows
    ]

    events = aggregate(evidence, gap_minutes)

    session.execute(delete(EventObservation))
    session.execute(delete(ImpactEvent))

    event_keys: list[str] = []
    for data in events:
        event = ImpactEvent(
            event_key=data["event_key"],
            region_code=data["region_code"],
            started_at=data["started_at"],
            ended_at=data["ended_at"],
            version=data["version"],
            version_hash=data["version_hash"],
            status=data["status"],
            summary=data["summary"],
            explanation=data["explanation"],
        )
        session.add(event)
        session.flush()
        for m in data["members"]:
            session.add(
                EventObservation(
                    event_id=event.id,
                    observation_pk=m["observation_pk"],
                    is_active=m["is_active"],
                    role=m["role"],
                    quality_rank=m["quality_rank"],
                )
            )
        event_keys.append(event.event_key)

    session.flush()
    return event_keys
