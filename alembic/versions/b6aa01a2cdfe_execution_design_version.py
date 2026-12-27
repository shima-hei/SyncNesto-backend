"""実行結果の保存時にロックした設計書の版を保持する。"""

import sqlalchemy as sa

from alembic import op
from app.models.comments import db_comment

revision = "b6aa01a2cdfe"
down_revision = "2f4d9c5a136b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 過去の版はケースの内容や現在の設計書から特定できない。
    op.add_column(
        "test_executions",
        sa.Column(
            "design_version_at_execution",
            sa.Integer(),
            nullable=True,
            comment=db_comment(
                "保存時の設計書版", "実行結果の保存時に取得した版。未記録はNULL"
            ),
        ),
    )


def downgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE test_executions IN ACCESS EXCLUSIVE MODE"))
    # 一部の行だけを見て削除可能と判定しない。全行を参照できなければ失敗させる。
    previous = db.scalar(sa.text("SHOW row_security"))
    db.execute(sa.text("SET LOCAL row_security = off"))
    if db.scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM test_executions "
            "WHERE design_version_at_execution IS NOT NULL)"
        )
    ):
        raise RuntimeError(
            "記録済みの設計書版があるため列を削除できません。列を残してアプリを切り戻してください。"
        )
    if previous == "on":
        db.execute(sa.text("SET LOCAL row_security = on"))
    op.drop_column("test_executions", "design_version_at_execution")
