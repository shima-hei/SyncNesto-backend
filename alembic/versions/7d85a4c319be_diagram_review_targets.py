"""画面遷移図に独立した指摘対象と返信を追加する。"""

import sqlalchemy as sa

from alembic import op

revision = "7d85a4c319be"
down_revision = "a51de37f80c2"
branch_labels = None
depends_on = None

TABLE = "specification_comments"
TARGET = "ck_specification_comments_target"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("diagram_project_id", sa.Integer(), nullable=True))
    op.add_column(TABLE, sa.Column("diagram_revision", sa.String(64), nullable=True))
    op.add_column(TABLE, sa.Column("parent_id", sa.Integer(), nullable=True))
    op.alter_column(
        TABLE, "specification_id", existing_type=sa.Integer(), nullable=True
    )
    op.alter_column(
        TABLE, "specification_version", existing_type=sa.Integer(), nullable=True
    )
    op.create_foreign_key(
        "fk_specification_comments_diagram_project",
        TABLE,
        "projects",
        ["diagram_project_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_specification_comments_parent",
        TABLE,
        TABLE,
        ["parent_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_specification_comments_diagram_project_id", TABLE, ["diagram_project_id"]
    )
    op.create_index("ix_specification_comments_parent_id", TABLE, ["parent_id"])
    op.create_check_constraint(
        TARGET,
        TABLE,
        "(specification_id IS NOT NULL AND specification_version IS NOT NULL "
        "AND diagram_project_id IS NULL AND diagram_revision IS NULL) OR "
        "(specification_id IS NULL AND specification_version IS NULL "
        "AND diagram_project_id IS NOT NULL AND diagram_revision IS NOT NULL)",
    )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS(SELECT 1 FROM specification_comments "
                "WHERE diagram_project_id IS NOT NULL OR parent_id IS NOT NULL)"
            )
        )
        .scalar()
    ):
        raise RuntimeError("図への指摘または返信が存在するため旧スキーマへ戻せません")
    op.drop_constraint(TARGET, TABLE, type_="check")
    op.drop_index("ix_specification_comments_parent_id", table_name=TABLE)
    op.drop_index("ix_specification_comments_diagram_project_id", table_name=TABLE)
    op.drop_constraint("fk_specification_comments_parent", TABLE, type_="foreignkey")
    op.drop_constraint(
        "fk_specification_comments_diagram_project", TABLE, type_="foreignkey"
    )
    op.alter_column(
        TABLE, "specification_version", existing_type=sa.Integer(), nullable=False
    )
    op.alter_column(
        TABLE, "specification_id", existing_type=sa.Integer(), nullable=False
    )
    for column in ("parent_id", "diagram_revision", "diagram_project_id"):
        op.drop_column(TABLE, column)
