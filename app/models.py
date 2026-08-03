from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime is forbidden; all times must carry timezone")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    pass


class Observation(Base):
    __tablename__ = "observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    observation_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    region_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    station_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)

    quality: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    value: Mapped[object] = mapped_column(JSON, nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)

    raw_payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_correction: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    corrects_observation_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    succeeded_by_observation_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    __table_args__ = (
        Index("ix_observations_region_occurred", "region_code", "occurred_at"),
        Index("ix_observations_source_occurred", "source_type", "occurred_at"),
    )


class IngestionBatch(Base):
    __tablename__ = "ingestion_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    committed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    succeeded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ImpactEvent(Base):
    __tablename__ = "impact_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    region_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    superseded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("impact_events.id", ondelete="SET NULL"), nullable=True
    )

    evidence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dominant_quality: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    explanation_chain: Mapped[list] = mapped_column(JSON, nullable=False, default=list)

    batch_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)

    evidences: Mapped[list[EventEvidence]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="EventEvidence.occurred_at",
    )

    __table_args__ = (
        UniqueConstraint("event_key", "version", name="uq_event_key_version"),
        Index("ix_impact_events_region_active", "region_code", "is_active"),
    )


class EventEvidence(Base):
    __tablename__ = "event_evidences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("impact_events.id", ondelete="CASCADE"), nullable=False, index=True
    )
    observation_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    quality: Mapped[str] = mapped_column(String(32), nullable=False)
    role: Mapped[str] = mapped_column(String(64), nullable=False, default="supporting")

    event: Mapped[ImpactEvent] = relationship(back_populates="evidences")

    __table_args__ = (
        UniqueConstraint("event_id", "observation_id", name="uq_event_observation"),
    )
