from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base
from app.db.types import UTCDateTime
from app.models.enums import BatchStatus, Quality, SourceType


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Observation(Base):
    """Canonical, append-only evidence record.

    Once inserted a row is never mutated.  A correction is inserted as a *new*
    row whose ``corrected_id`` points at the original; the original remains
    queryable so the explanation chain is always complete.
    """

    __tablename__ = "observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    observation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    source_type: Mapped[SourceType] = mapped_column(
        SAEnum(SourceType, native_enum=False, length=32), nullable=False
    )
    region_code: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    quality: Mapped[Quality] = mapped_column(
        SAEnum(Quality, native_enum=False, length=16), nullable=False
    )
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str] = mapped_column(String(16), nullable=False)
    original_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    corrected_id: Mapped[int | None] = mapped_column(
        ForeignKey("observations.id", ondelete="RESTRICT"), nullable=True
    )
    batch_id: Mapped[str] = mapped_column(
        ForeignKey("ingestion_batches.batch_id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_utcnow
    )

    corrections: Mapped[list[Observation]] = relationship(
        "Observation",
        backref="corrected",
        remote_side=[id],
        foreign_keys=[corrected_id],
    )

    __table_args__ = (
        Index("ix_observations_region_occurred", "region_code", "occurred_at"),
        Index("ix_observations_source", "source_type"),
        Index("ix_observations_corrected", "corrected_id"),
    )


class IngestionBatch(Base):
    __tablename__ = "ingestion_batches"

    batch_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[BatchStatus] = mapped_column(
        SAEnum(BatchStatus, native_enum=False, length=16), nullable=False
    )
    received_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ImpactEvent(Base):
    __tablename__ = "impact_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_key: Mapped[str] = mapped_column(String(96), unique=True, nullable=False)
    region_code: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    # Content-addressed version: identical event state -> identical version,
    # regardless of the order observations were replayed. BigInteger because the
    # value is derived from 8 hex digits (up to 2^32-1).
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version_hash: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    summary: Mapped[dict] = mapped_column(JSON, nullable=False)
    explanation: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow
    )

    members: Mapped[list[EventObservation]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_impact_events_region_started", "region_code", "started_at"),
    )


class EventObservation(Base):
    __tablename__ = "event_observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("impact_events.id", ondelete="CASCADE"), nullable=False
    )
    observation_pk: Mapped[int] = mapped_column(
        ForeignKey("observations.id", ondelete="RESTRICT"), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="primary")
    quality_rank: Mapped[int] = mapped_column(Integer, nullable=False)

    event: Mapped[ImpactEvent] = relationship(back_populates="members")

    __table_args__ = (
        UniqueConstraint("event_id", "observation_pk", name="uq_event_observation"),
    )
