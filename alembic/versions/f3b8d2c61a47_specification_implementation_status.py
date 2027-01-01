"""設計に、レビュー状態とは別の実装状態を追加する。"""

import sqlalchemy as sa

from alembic import op

revision = "f3b8d2c61a47"
down_revision = "e1a7c3d95b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """既存の設計は実装の有無を推測せず、未設定（NULL）のまま残す。"""
    op.add_column("specifications", sa.Column("implementation_status", sa.String(20)))
    op.create_check_constraint(
        "ck_specifications_implementation_status",
        "specifications",
        "implementation_status IN ('not_implemented', 'implemented', 'deprecated')",
    )


def downgrade() -> None:
    """設定済みの実装状態は失われる。本文・版・レビュー状態は変わらない。"""
    op.drop_constraint(
        "ck_specifications_implementation_status", "specifications", type_="check"
    )
    op.drop_column("specifications", "implementation_status")
