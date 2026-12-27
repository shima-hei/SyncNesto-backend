"""設計の承認依頼に、対象ごとの承認結果と代理承認の理由を保存する。"""

import sqlalchemy as sa

from alembic import op
from app.models.comments import db_comment

revision = "a9c4e2d7b518"
down_revision = "d4e8f1a2b3c5"
branch_labels = None
depends_on = None

TABLE = "design_review_request_targets"


def upgrade() -> None:
    """既存の依頼は未記録のまま保持する。"""
    op.add_column(
        TABLE,
        sa.Column(
            "approved_by",
            sa.Integer(),
            sa.ForeignKey("users.id", name="fk_design_review_target_approved_by"),
            comment=db_comment("承認操作者ID", "設計画面から承認したユーザー"),
        ),
    )
    op.add_column(
        TABLE,
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            comment=db_comment("承認日時", "設計画面から承認した日時"),
        ),
    )
    op.add_column(
        TABLE,
        sa.Column(
            "approved_version",
            sa.Integer(),
            comment=db_comment("承認版", "設計画面からの承認で作られた設計の版"),
        ),
    )
    op.add_column(
        TABLE,
        sa.Column(
            "proxy_reason",
            sa.Text(),
            comment=db_comment(
                "代理承認の理由", "依頼先以外が承認を記録した場合だけ持つ"
            ),
        ),
    )
    op.create_check_constraint(
        "ck_design_review_target_approval",
        TABLE,
        "num_nonnulls(approved_by, approved_at, approved_version) IN (0, 3) "
        "AND (proxy_reason IS NULL OR approved_at IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_design_review_target_approval", TABLE, type_="check")
    for column in ("proxy_reason", "approved_version", "approved_at", "approved_by"):
        op.drop_column(TABLE, column)
