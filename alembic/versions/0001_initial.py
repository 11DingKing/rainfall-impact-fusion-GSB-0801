"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-03 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ingestion_batches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.String(length=128), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("succeeded", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_ingestion_batches_batch_id", "ingestion_batches", ["batch_id"], unique=True)

    op.create_table(
        "observations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("observation_id", sa.String(length=128), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("region_code", sa.String(length=32), nullable=False),
        sa.Column("station_id", sa.String(length=128), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quality", sa.String(length=32), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_correction", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("corrects_observation_id", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_observations_observation_id", "observations", ["observation_id"])
    op.create_index("ix_observations_source_type", "observations", ["source_type"])
    op.create_index("ix_observations_region_code", "observations", ["region_code"])
    op.create_index("ix_observations_occurred_at", "observations", ["occurred_at"])
    op.create_index("ix_observations_received_at", "observations", ["received_at"])
    op.create_index("ix_observations_quality", "observations", ["quality"])
    op.create_index(
        "ix_observations_corrects_observation_id",
        "observations",
        ["corrects_observation_id"],
    )
    op.create_index(
        "ix_observations_region_occurred",
        "observations",
        ["region_code", "occurred_at"],
    )
    op.create_index(
        "ix_observations_source_occurred",
        "observations",
        ["source_type", "occurred_at"],
    )

    op.create_table(
        "impact_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_key", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("region_code", sa.String(length=32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("superseded_by_id", sa.Integer(), nullable=True),
        sa.Column("evidence_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dominant_quality", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("explanation_chain", sa.JSON(), nullable=False),
        sa.Column("batch_id", sa.String(length=128), nullable=True),
        sa.ForeignKeyConstraint(
            ["superseded_by_id"], ["impact_events.id"], ondelete="SET NULL"
        ),
        sa.UniqueConstraint("event_key", "version", name="uq_event_key_version"),
    )
    op.create_index("ix_impact_events_event_key", "impact_events", ["event_key"])
    op.create_index("ix_impact_events_region_code", "impact_events", ["region_code"])
    op.create_index("ix_impact_events_is_active", "impact_events", ["is_active"])
    op.create_index("ix_impact_events_batch_id", "impact_events", ["batch_id"])
    op.create_index(
        "ix_impact_events_region_active", "impact_events", ["region_code", "is_active"]
    )

    op.create_table(
        "event_evidences",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("observation_id", sa.String(length=128), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quality", sa.String(length=32), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False, server_default="supporting"),
        sa.ForeignKeyConstraint(["event_id"], ["impact_events.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("event_id", "observation_id", name="uq_event_observation"),
    )
    op.create_index("ix_event_evidences_event_id", "event_evidences", ["event_id"])
    op.create_index("ix_event_evidences_observation_id", "event_evidences", ["observation_id"])


def downgrade() -> None:
    op.drop_table("event_evidences")
    op.drop_table("impact_events")
    op.drop_table("observations")
    op.drop_table("ingestion_batches")
