"""initial schema: observations / impact_events / event_members

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-01
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

JSON_TYPE = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.create_table(
        "observations",
        sa.Column("observation_id", sa.String(64), primary_key=True),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("region_code", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("declared_quality", sa.String(16), nullable=False),
        sa.Column("quality", sa.String(16), nullable=False),
        sa.Column("quality_notes", JSON_TYPE, nullable=False),
        sa.Column("value", sa.Numeric(14, 3), nullable=True),
        sa.Column("unit", sa.String(16), nullable=False),
        sa.Column("raw_value", sa.Numeric(14, 3), nullable=True),
        sa.Column("raw_unit", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column(
            "corrects",
            sa.String(64),
            sa.ForeignKey("observations.observation_id"),
            nullable=True,
        ),
        sa.Column("payload", JSON_TYPE, nullable=False),
        sa.Column("batch_id", sa.String(64), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_observations_source_type", "observations", ["source_type"])
    op.create_index("ix_observations_region_code", "observations", ["region_code"])
    op.create_index("ix_observations_occurred_at", "observations", ["occurred_at"])
    op.create_index("ix_observations_quality", "observations", ["quality"])
    op.create_index(
        "ix_obs_region_occurred", "observations", ["region_code", "occurred_at"]
    )

    op.create_table(
        "impact_events",
        sa.Column("event_id", sa.String(32), primary_key=True),
        sa.Column("region_code", sa.String(32), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("member_count", sa.Integer(), nullable=False),
        sa.Column("peak_rainfall_mm", sa.Numeric(14, 3), nullable=True),
        sa.Column("max_water_level_m", sa.Numeric(14, 3), nullable=True),
        sa.Column("best_quality", sa.String(16), nullable=False),
        sa.Column("explanation", JSON_TYPE, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_impact_events_region_code", "impact_events", ["region_code"])
    op.create_index(
        "ix_events_region_window", "impact_events", ["region_code", "window_start"]
    )

    op.create_table(
        "event_members",
        sa.Column(
            "event_id",
            sa.String(32),
            sa.ForeignKey("impact_events.event_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "observation_id",
            sa.String(64),
            sa.ForeignKey("observations.observation_id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )


def downgrade() -> None:
    op.drop_table("event_members")
    op.drop_table("impact_events")
    op.drop_table("observations")
