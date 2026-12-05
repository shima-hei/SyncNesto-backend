"""画面遷移の手動経路を図ごとに保持する。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "b5a297def431"
down_revision = "7e3a920bc5f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "screen_edge_placements",
        sa.Column("project_id", sa.Integer(), primary_key=True),
        sa.Column("view_key", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.Integer(), primary_key=True),
        sa.Column("transition_id", sa.Uuid(), primary_key=True),
        sa.Column("route", JSONB()),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "source_id"],
            ["specifications.project_id", "specifications.id"],
            name="fk_screen_edge_placements_source",
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("screen_edge_placements")
