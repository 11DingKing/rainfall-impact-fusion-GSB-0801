"""ORM 模型。

设计要点（对应确定性/幂等/不可覆盖等硬性要求）：

* ``Observation`` 追加写、不可变。修正是**新行**，通过 ``corrects_observation_id``
  指向被修正的原始记录；原始行永远保留，绝不被覆盖。
* ``dedup_key`` 唯一约束保证重复重放幂等：完全相同的记录只落一行；
  “发生时间相同、接收时间不同”的记录 dedup_key 不同，会各自保留。
* ``value`` 可空：``quality == MISSING`` 时必须为 NULL；有值时即为真实数值
  （可以是 0）。数据库层用 CHECK 约束强制“缺测与 0 严格区分”。
* ``ImpactEvent`` 是「有效证据集合」的纯函数，聚合引擎每次全量重算，
  因此与重放顺序无关。``content_hash`` 是确定性锚点，``version`` 由证据集合
  推导（见聚合引擎），不依赖到达顺序或批次划分。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db_base import Base
from .dbtypes import GUID, JSONType, UTCDateTime
from .enums import (
    ImpactCategory,
    ImpactStatus,
    Quality,
    SourceType,
    Unit,
)
from .timeutil import utc_now


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _enum(enum_cls, name):
    """统一：数据库存枚举的 value（小写），与 CHECK 约束/跨方言行为对齐。"""
    return SAEnum(
        enum_cls,
        name=name,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


class Observation(Base):
    """标准化后的观测记录（四类证据统一模型，追加写、不可变）。"""

    __tablename__ = "observation"

    # 标准模型必须保留的字段（observation_id / occurred_at / received_at /
    # quality / value / unit）。
    observation_id: Mapped[uuid.UUID] = mapped_column(
        "observation_id", GUID(), primary_key=True, default=_uuid
    )
    source_type: Mapped[SourceType] = mapped_column(
        _enum(SourceType, "source_type"), nullable=False
    )
    region_code: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    quality: Mapped[Quality] = mapped_column(
        _enum(Quality, "quality"), nullable=False
    )
    # 缺测(value=NULL) 与 数值 0 严格区分；不得互相替代。
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[Unit] = mapped_column(_enum(Unit, "unit"), nullable=False)

    # 溯源信息：原始上报的数值与单位（标准化前）。
    raw_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attributes: Mapped[dict] = mapped_column(JSONType(), nullable=False, default=dict)

    # 幂等键：完全相同的记录只落一行。
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False)

    # 业务外部编号（如 rain-20260731-001）。用于修正接口按编号指定前驱。
    external_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # 修正血缘：指向被修正的原始观测；原始记录保留不动。
    corrects_observation_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("observation.observation_id"), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )

    __table_args__ = (
        UniqueConstraint("dedup_key", name="observations_dedup_key"),
        # 外部编号唯一（NULL 允许多条，SQLite/PG 行为一致）。
        UniqueConstraint("external_id", name="observations_external_id"),
        # 单后继约束：每个前驱至多被修正一次 → 修正链只能有一个有效链头。
        # 并发竞争修正靠这条约束在数据库层裁决，另一方拿到稳定冲突码。
        # NULL 允许多条（大量非修正记录），SQLite/PG 行为一致。
        UniqueConstraint(
            "corrects_observation_id", name="observations_single_successor"
        ),
        # 缺测 <=> 无数值；有质量的数值不得为空。硬约束保证 missing != 0。
        CheckConstraint(
            "(quality = 'missing' AND value IS NULL) "
            "OR (quality <> 'missing' AND value IS NOT NULL)",
            name="missing_xor_value",
        ),
        Index("ix_observation_region_occurred", "region_code", "occurred_at"),
    )


class ImpactEvent(Base):
    """影响事件：有效证据集合的确定性聚合结果。"""

    __tablename__ = "impact_event"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=_uuid)
    # 稳定身份键：region_code + category + occurred_at 的 UTC 日界桶。
    event_key: Mapped[str] = mapped_column(String(96), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ImpactStatus] = mapped_column(
        _enum(ImpactStatus, "impact_status"), nullable=False
    )
    category: Mapped[ImpactCategory] = mapped_column(
        _enum(ImpactCategory, "impact_category"), nullable=False
    )
    region_code: Mapped[str] = mapped_column(String(32), nullable=False)
    window_start: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    window_end: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    # 聚合摘要（最大雨量、最高水位、最优质量、计数等）。
    summary: Mapped[dict] = mapped_column(JSONType(), nullable=False, default=dict)
    # 解释链：有序步骤，说明证据如何被拼接为该事件。
    explanation: Mapped[list] = mapped_column(JSONType(), nullable=False, default=list)
    # 确定性锚点：证据集合 + 聚合结果的内容散列。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )

    evidence: Mapped[list["ImpactEvidence"]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="ImpactEvidence.sort_key",
    )

    __table_args__ = (
        # 每个身份键至多一个 OPEN 版本；历史版本置为 superseded 保留。
        Index(
            "uq_impact_event_open_key",
            "event_key",
            unique=True,
            sqlite_where=(status == ImpactStatus.OPEN),
            postgresql_where=(status == ImpactStatus.OPEN),
        ),
        Index("ix_impact_event_region", "region_code"),
    )


class ImpactEvidence(Base):
    """影响事件与参与观测之间的关联（解释链的可追溯明细）。"""

    __tablename__ = "impact_evidence"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=_uuid)
    impact_event_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("impact_event.id", ondelete="CASCADE"), nullable=False
    )
    observation_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("observation.observation_id"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    # 确定性排序键：occurred_at|received_at|observation_id 拼接。
    sort_key: Mapped[str] = mapped_column(String(128), nullable=False)
    note: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    event: Mapped[ImpactEvent] = relationship(back_populates="evidence")

    __table_args__ = (
        UniqueConstraint(
            "impact_event_id", "observation_id", name="event_observation"
        ),
    )
