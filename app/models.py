"""标准证据模型与影响事件模型。

设计约束：
- 所有时间在库内统一为 UTC、带时区（UTCDateTime 禁止写入无时区 datetime）。
- 数值用 Numeric(14,3)（十进制），SQLite 与 PostgreSQL 行为一致。
- 缺测值 = NULL，与数值 0 严格区分，互不替代。
- 观测记录只增不改（append-only）：修正记录是新行，绝不覆盖原记录。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SOURCE_TYPES = ("rainfall", "water_level", "field_report", "hazard_point")
QUALITY_LEVELS = ("verified", "provisional", "suspect", "missing")
# 质量优先级：verified > provisional > suspect > missing
QUALITY_RANK = {"missing": 0, "suspect": 1, "provisional": 2, "verified": 3}

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


class Base(DeclarativeBase):
    pass


class UTCDateTime(sa.TypeDecorator):
    """强制带时区、统一换算为 UTC 存储的时间类型（SQLite/PostgreSQL 一致）。"""

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValueError("禁止使用无时区 datetime")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            # SQLite 不保存时区，读出时统一附加 UTC
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Observation(Base):
    """标准化后的证据观测记录（只增不改）。"""

    __tablename__ = "observations"

    observation_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    source_type: Mapped[str] = mapped_column(sa.String(32), index=True)
    region_code: Mapped[str] = mapped_column(sa.String(32), index=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime)
    declared_quality: Mapped[str] = mapped_column(sa.String(16))
    quality: Mapped[str] = mapped_column(sa.String(16), index=True)
    quality_notes: Mapped[list] = mapped_column(JSON_TYPE)
    value: Mapped[Decimal | None] = mapped_column(sa.Numeric(14, 3), nullable=True)
    unit: Mapped[str] = mapped_column(sa.String(16))
    raw_value: Mapped[Decimal | None] = mapped_column(sa.Numeric(14, 3), nullable=True)
    raw_unit: Mapped[str] = mapped_column(sa.String(16))
    detail: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    corrects: Mapped[str | None] = mapped_column(
        sa.String(64), sa.ForeignKey("observations.observation_id"), nullable=True
    )
    # 修正链状态：none=非修正记录；accepted=被接受的有效修正；rejected=前驱条件不满足、
    # 仅作证据保留的修正（不覆盖原记录、不参与峰值，解释链标记 rejected_correction）
    correction_status: Mapped[str] = mapped_column(
        sa.String(16), default="none", server_default="none"
    )
    conflict_code: Mapped[str | None] = mapped_column(sa.String(48), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    batch_id: Mapped[str] = mapped_column(sa.String(64))
    ingested_at: Mapped[datetime] = mapped_column(UTCDateTime)

    __table_args__ = (
        sa.Index("ix_obs_region_occurred", "region_code", "occurred_at"),
        # 并发兜底：同一前驱最多只有一条被接受的修正（部分唯一索引，SQLite/PG 均支持）
        sa.Index(
            "uq_observations_accepted_corrects",
            "corrects",
            unique=True,
            sqlite_where=sa.text("correction_status = 'accepted'"),
            postgresql_where=sa.text("correction_status = 'accepted'"),
        ),
    )


class ImpactEvent(Base):
    """影响事件：同一 region 内时间相邻的证据聚合结果。

    - event_id 由 (region_code, 排序后的成员 observation_id 集合) 哈希派生，与重放顺序无关。
    - version 恒等于成员数，只取决于最终内容，与证据到达顺序无关。
    - updated_at 取成员最大 received_at（确定性，不取墙钟时间）。
    """

    __tablename__ = "impact_events"

    event_id: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    region_code: Mapped[str] = mapped_column(sa.String(32), index=True)
    window_start: Mapped[datetime] = mapped_column(UTCDateTime)
    window_end: Mapped[datetime] = mapped_column(UTCDateTime)
    version: Mapped[int] = mapped_column(sa.Integer)
    member_count: Mapped[int] = mapped_column(sa.Integer)
    peak_rainfall_mm: Mapped[Decimal | None] = mapped_column(sa.Numeric(14, 3), nullable=True)
    max_water_level_m: Mapped[Decimal | None] = mapped_column(sa.Numeric(14, 3), nullable=True)
    best_quality: Mapped[str] = mapped_column(sa.String(16))
    explanation: Mapped[dict] = mapped_column(JSON_TYPE)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)

    members: Mapped[list[Observation]] = relationship(secondary="event_members")

    __table_args__ = (sa.Index("ix_events_region_window", "region_code", "window_start"),)


class EventMember(Base):
    __tablename__ = "event_members"

    event_id: Mapped[str] = mapped_column(
        sa.String(32),
        sa.ForeignKey("impact_events.event_id", ondelete="CASCADE"),
        primary_key=True,
    )
    observation_id: Mapped[str] = mapped_column(
        sa.String(64),
        sa.ForeignKey("observations.observation_id", ondelete="CASCADE"),
        primary_key=True,
    )
