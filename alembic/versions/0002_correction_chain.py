"""correction chain precondition: correction_status / conflict_code / 部分唯一索引

Revision ID: 0002_correction_chain
Revises: 0001_initial
Create Date: 2026-08-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_correction_chain"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "observations",
        sa.Column(
            "correction_status",
            sa.String(16),
            server_default="none",
            nullable=False,
        ),
    )
    op.add_column(
        "observations",
        sa.Column("conflict_code", sa.String(48), nullable=True),
    )
    # 同一前驱最多一条被接受的修正：并发下两个竞争修正只有一个能成为有效链头
    op.create_index(
        "uq_observations_accepted_corrects",
        "observations",
        ["corrects"],
        unique=True,
        sqlite_where=sa.text("correction_status = 'accepted'"),
        postgresql_where=sa.text("correction_status = 'accepted'"),
    )


def downgrade() -> None:
    op.drop_index("uq_observations_accepted_corrects", table_name="observations")
    op.drop_column("observations", "conflict_code")
    op.drop_column("observations", "correction_status")
