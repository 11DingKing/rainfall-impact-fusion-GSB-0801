"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-02

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.db.types import UTCDateTime
from app.models.enums import BatchStatus, Quality, SourceType

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ingestion_batches",
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum(BatchStatus, native_enum=False, length=16),
            nullable=False,
        ),
        sa.Column("received_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("accepted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("completed_at", UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("batch_id"),
    )

    op.create_table(
        "observations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("observation_id", sa.String(length=64), nullable=False),
        sa.Column(
            "source_type",
            sa.Enum(SourceType, native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("region_code", sa.String(length=16), nullable=False),
        sa.Column("occurred_at", UTCDateTime(), nullable=False),
        sa.Column("received_at", UTCDateTime(), nullable=False),
        sa.Column(
            "quality",
            sa.Enum(Quality, native_enum=False, length=16),
            nullable=False,
        ),
        sa.Column("value", sa.Float(), nullable=True),
        sa.Column("unit", sa.String(length=16), nullable=False),
        sa.Column("original_payload", sa.JSON(), nullable=False),
        sa.Column("corrected_id", sa.Integer(), nullable=True),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["corrected_id"], ["observations.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["ingestion_batches.batch_id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("observation_id"),
    )
    op.create_index(
        "ix_observations_region_occurred", "observations", ["region_code", "occurred_at"]
    )
    op.create_index("ix_observations_source", "observations", ["source_type"])
    op.create_index("ix_observations_corrected", "observations", ["corrected_id"])

    op.create_table(
        "impact_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_key", sa.String(length=96), nullable=False),
        sa.Column("region_code", sa.String(length=16), nullable=False),
        sa.Column("started_at", UTCDateTime(), nullable=False),
        sa.Column("ended_at", UTCDateTime(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("version_hash", sa.String(length=32), nullable=False),
        sa.Column(
            "status", sa.String(length=24), nullable=False, server_default="active"
        ),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("explanation", sa.JSON(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_key"),
    )
    op.create_index(
        "ix_impact_events_region_started", "impact_events", ["region_code", "started_at"]
    )

    op.create_table(
        "event_observations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("observation_pk", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("quality_rank", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["impact_events.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["observation_pk"], ["observations.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("event_id", "observation_pk", name="uq_event_observation"),
    )


def downgrade() -> None:
    op.drop_table("event_observations")
    op.drop_index("ix_impact_events_region_started", table_name="impact_events")
    op.drop_table("impact_events")
    op.drop_index("ix_observations_corrected", table_name="observations")
    op.drop_index("ix_observations_source", table_name="observations")
    op.drop_index("ix_observations_region_occurred", table_name="observations")
    op.drop_table("observations")
    op.drop_table("ingestion_batches")
