"""add correction chain head pointer

Revision ID: 0002_chain_head
Revises: 0001_initial
Create Date: 2026-08-03 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_chain_head"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("observations") as batch_op:
        batch_op.add_column(
            sa.Column(
                "succeeded_by_observation_id",
                sa.String(length=128),
                nullable=True,
            )
        )
        batch_op.create_index(
            "ix_observations_succeeded_by_observation_id",
            ["succeeded_by_observation_id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("observations") as batch_op:
        batch_op.drop_index("ix_observations_succeeded_by_observation_id")
        batch_op.drop_column("succeeded_by_observation_id")
