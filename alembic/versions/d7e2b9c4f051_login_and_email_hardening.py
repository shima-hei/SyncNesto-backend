"""ログインのロックを接続元ごとに数え、メールの大文字・小文字を区別しない。"""

import sqlalchemy as sa

from alembic import op

revision = "d7e2b9c4f051"
down_revision = "c4d8f1a6e932"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """既存の失敗回数はメール全体の合計として引き継ぐ。"""
    duplicates = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM (SELECT lower(email) FROM users "
                "GROUP BY lower(email) HAVING count(*) > 1) AS duplicated"
            )
        )
        .scalar_one()
    )
    if duplicates:
        # 利用者を自動でまとめると履歴や権限を取り違えるため、人の判断に任せる。
        raise RuntimeError(
            f"大文字と小文字だけが違うメールアドレスが{duplicates}組あります。"
            "先に扱いを決めてください。"
        )
    op.execute("UPDATE users SET email = lower(email) WHERE email <> lower(email)")
    op.create_index(
        "uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True
    )
    op.add_column(
        "users",
        sa.Column(
            "email_changed_by_operator_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="運営者によるメール変更日時: 変更の直後に、同じ運営者がMFA復旧まで進めるのを防ぐ",
        ),
    )
    op.add_column(
        "login_attempts",
        sa.Column(
            "client_key",
            sa.String(64),
            nullable=False,
            server_default="",
            comment="接続元の識別子: 接続元IPのHMAC。空文字はメール全体で数えた合計",
        ),
    )
    op.create_index(
        "uq_login_attempts_email_client",
        "login_attempts",
        ["email", "client_key"],
        unique=True,
    )
    op.drop_index("ix_login_attempts_email", table_name="login_attempts")
    op.drop_constraint("uq_login_attempts_email", "login_attempts", type_="unique")


def downgrade() -> None:
    """接続元ごとの回数だけを消す。小文字にそろえたメールは戻さない。"""
    op.execute("DELETE FROM login_attempts WHERE client_key <> ''")
    op.create_unique_constraint("uq_login_attempts_email", "login_attempts", ["email"])
    op.create_index("ix_login_attempts_email", "login_attempts", ["email"])
    op.drop_index("uq_login_attempts_email_client", table_name="login_attempts")
    op.drop_column("login_attempts", "client_key")
    op.drop_column("users", "email_changed_by_operator_at")
    op.drop_index("uq_users_email_lower", table_name="users")
