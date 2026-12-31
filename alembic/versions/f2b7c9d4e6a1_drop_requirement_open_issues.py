"""未決事項テーブルを廃止する（未決事項統合の段階3、OI-003）。

過去の記録（承認・変更履歴・レビューコメント・関連付け・通知）は旧IDのまま残す。
旧IDから移行先Q&Aを引けるよう、元のコードと要件定義書IDをQ&Aへ写してから廃止する。

前提：全ての未決事項（削除済み・ごみ箱の要件定義書のものを含む）がQ&Aへ移行済み。
1件でも移行先がなければ何も変えずに止まる。先に段階2のスクリプトで
``--include-deleted`` を付けて移す（v1.1の ``scripts/migrate_open_issues_to_qa.py``）。

downgradeはテーブルの構造だけを戻す。廃止した行は戻らない。Q&Aに残した旧ID・元の
コード・元の要件定義書は消さないため、再びupgradeすると過去の記録の表示も戻る。
"""

import sqlalchemy as sa

from alembic import op
from app.models.comments import db_comment

revision = "f2b7c9d4e6a1"
down_revision = "d4e8f1a2b3c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    unmapped = bind.scalar(
        sa.text(
            "SELECT count(*) FROM requirement_open_issues o WHERE NOT EXISTS ("
            "SELECT 1 FROM qa_items q WHERE q.legacy_open_issue_id = o.id)"
        )
    )
    if unmapped:
        raise RuntimeError(
            f"Q&Aへ移行していない未決事項が{unmapped}件あります。"
            "v1.1の scripts/migrate_open_issues_to_qa.py migrate --include-deleted "
            "--execute で移してから実行してください"
        )

    columns = {column["name"] for column in sa.inspect(bind).get_columns("qa_items")}
    # downgrade後の再実行では列が残っている。
    if "legacy_open_issue_code" not in columns:
        _add_legacy_columns()
    op.execute(
        "UPDATE qa_items q SET legacy_open_issue_code = o.issue_code, "
        "legacy_document_id = o.document_id "
        "FROM requirement_open_issues o WHERE q.legacy_open_issue_id = o.id"
    )
    foreign_keys = {
        key["name"] for key in sa.inspect(bind).get_foreign_keys("qa_items")
    }
    if "fk_qa_items_legacy_open_issue_id" in foreign_keys:
        op.drop_constraint(
            "fk_qa_items_legacy_open_issue_id", "qa_items", type_="foreignkey"
        )
    op.alter_column(
        "qa_items",
        "legacy_open_issue_id",
        existing_type=sa.Integer(),
        comment=db_comment(
            "移行元の未決事項ID",
            "廃止した未決事項の旧ID。承認・履歴・コメント・関連・通知の旧IDから引く",
        ),
    )
    op.drop_table("requirement_open_issues")


def _add_legacy_columns() -> None:
    op.add_column(
        "qa_items",
        sa.Column(
            "legacy_open_issue_code",
            sa.String(length=100),
            nullable=True,
            comment=db_comment("移行元の未決事項コード", "廃止した未決事項のISSUE-n"),
        ),
    )
    op.add_column(
        "qa_items",
        sa.Column(
            "legacy_document_id",
            sa.Integer(),
            sa.ForeignKey(
                "requirement_documents.id",
                name="fk_qa_items_legacy_document_id",
            ),
            nullable=True,
            comment=db_comment(
                "移行元の要件定義書ID", "廃止した未決事項が属していた要件定義書"
            ),
        ),
    )


def downgrade() -> None:
    op.create_table(
        "requirement_open_issues",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("related_requirement_id", sa.Integer(), nullable=True),
        sa.Column("issue_code", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("impact_scope", sa.Text(), nullable=True),
        sa.Column("assignee_id", sa.Integer(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column(
            "blocks_approval", sa.Boolean(), server_default=sa.true(), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["assignee_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["document_id"], ["requirement_documents.id"]),
        sa.ForeignKeyConstraint(["related_requirement_id"], ["requirements.id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "document_id",
            "issue_code",
            name="uq_requirement_open_issues_document_issue_code",
        ),
    )
    op.create_index(
        op.f("ix_requirement_open_issues_document_id"),
        "requirement_open_issues",
        ["document_id"],
    )
    op.create_index(
        op.f("ix_requirement_open_issues_id"), "requirement_open_issues", ["id"]
    )
    # 行は戻らないため、旧IDの外部キーは張り直さない。旧ID・元のコード・元の
    # 要件定義書はQ&Aに残し、再びupgradeしたときに過去の記録を引けるようにする。
    # 新しく作る未決事項が、Q&Aに残した旧IDと同じIDにならないようにする。
    op.execute(
        "SELECT setval(pg_get_serial_sequence('requirement_open_issues', 'id'), "
        "max(legacy_open_issue_id)) FROM qa_items "
        "HAVING max(legacy_open_issue_id) IS NOT NULL"
    )
