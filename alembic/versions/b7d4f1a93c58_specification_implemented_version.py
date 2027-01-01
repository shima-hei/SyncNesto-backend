"""設計に、実装済みの版と改修予定の変更点数を追加する。"""

import sqlalchemy as sa

from alembic import op

revision = "b7d4f1a93c58"
down_revision = "f3b8d2c61a47"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """既存の実装済みの設計は、保存済みの最新版を今の実装として記録する。"""
    op.add_column("specifications", sa.Column("implemented_version", sa.Integer()))
    op.add_column(
        "specifications", sa.Column("implemented_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "specifications",
        sa.Column("change_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("specification_revisions", sa.Column("change_kind", sa.String(20)))
    op.create_check_constraint(
        "ck_specification_revisions_change_kind",
        "specification_revisions",
        "change_kind IN ('revision', 'wording', 'withdrawn')",
    )
    # 記録した日時は分からないため、推測せず空のまま残す。
    op.execute(
        "UPDATE specifications SET implemented_version = ("
        "SELECT max(number) FROM specification_revisions "
        "WHERE specification_id = specifications.id) "
        "WHERE implementation_status IN ('implemented', 'deprecated')"
    )


def downgrade() -> None:
    """実装済みの版と版の種類は失われる。本文・版・実装状態は変わらない。"""
    op.drop_constraint(
        "ck_specification_revisions_change_kind",
        "specification_revisions",
        type_="check",
    )
    op.drop_column("specification_revisions", "change_kind")
    op.drop_column("specifications", "change_count")
    op.drop_column("specifications", "implemented_at")
    op.drop_column("specifications", "implemented_version")
