"""Q&A・ToDoのテーブル、メンション列、権限を追加する。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op
from app.models.comments import db_comment

revision = "c7d1e4a9b25f"
down_revision = "b6aa01a2cdfe"
branch_labels = None
depends_on = None

PERMISSIONS = (
    ("qa:read", "Q&Aを閲覧・出力する"),
    ("qa:create", "Q&Aを起票する"),
    ("qa:update", "自分が関わるQ&Aを回答・編集・確認する"),
    ("qa:comment", "Q&Aにコメントする"),
    ("qa:manage", "他人のQ&Aの編集・代理解決・公開範囲・分類・削除を管理する"),
    ("todo:read", "ToDoを閲覧する"),
    ("todo:create", "ToDoを追加する"),
    ("todo:update", "ToDoを編集・完了・削除・昇格する"),
)
# PERM-001。閲覧者は閲覧のみ、qa:manageは管理者とマネージャーだけに付与する。
GRANTS = {
    "project_admin": [code for code, _ in PERMISSIONS],
    "manager": [code for code, _ in PERMISSIONS],
    "member": [code for code, _ in PERMISSIONS if code != "qa:manage"],
    "viewer": ["qa:read", "todo:read"],
}
OLD_MENTION_CHECK = (
    "num_nonnulls(requirement_comment_id, requirement_target_comment_id, "
    "task_comment_id, test_design_comment_id) = 1"
)
NEW_MENTION_CHECK = (
    "num_nonnulls(requirement_comment_id, requirement_target_comment_id, "
    "task_comment_id, test_design_comment_id, qa_comment_id) = 1"
)


def _audit(logical: str, description: str) -> dict:
    return {"comment": db_comment(logical, description)}


def _timestamps(*, deleted: bool = True, updated: bool = True) -> list[sa.Column]:
    columns = [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            **_audit("作成日時", "行の作成時刻"),
        )
    ]
    if updated:
        columns.append(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
                **_audit("更新日時", "行の更新時刻"),
            )
        )
    if deleted:
        columns.append(
            sa.Column(
                "deleted_at",
                sa.DateTime(timezone=True),
                **_audit("削除日時", "ごみ箱へ移した時刻"),
            )
        )
    return columns


def _user(name: str, logical: str, description: str) -> sa.Column:
    return sa.Column(
        name, sa.Integer(), sa.ForeignKey("users.id"), **_audit(logical, description)
    )


def _version() -> sa.Column:
    return sa.Column(
        "version",
        sa.Integer(),
        server_default="1",
        nullable=False,
        **_audit("版", "楽観的排他"),
    )


def _link_columns(owner: str, owner_table: str) -> list[sa.Column]:
    return [
        sa.Column(
            "id", sa.Integer(), primary_key=True, **_audit("関連ID", "関連の識別子")
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id"),
            nullable=False,
            **_audit("Project ID", "逆引き用に保持する所有Project"),
        ),
        sa.Column(
            owner,
            sa.Integer(),
            sa.ForeignKey(f"{owner_table}.id"),
            nullable=False,
            index=True,
            **_audit("関連元ID", "関連元の行"),
        ),
        sa.Column(
            "target_kind",
            sa.String(32),
            nullable=False,
            **_audit("対象種別", "スマートリンクの種別"),
        ),
        sa.Column(
            "target_id",
            sa.String(36),
            nullable=False,
            **_audit("対象ID", "数値IDまたはUUID"),
        ),
        sa.Column(
            "container_id",
            sa.Integer(),
            **_audit("親成果物ID", "テスト項目などの所属"),
        ),
        sa.Column(
            "relation_type",
            sa.String(32),
            server_default="related",
            nullable=False,
            **_audit("関連種別", "関連・作成経緯"),
        ),
        _user("created_by", "作成者", "関連付けたユーザー"),
        *_timestamps(deleted=False, updated=False),
    ]


def upgrade() -> None:
    """新しいテーブル・列・権限を追加する。既存データは変更しない。"""
    op.create_table(
        "qa_categories",
        sa.Column(
            "id", sa.Integer(), primary_key=True, **_audit("分類ID", "分類の識別子")
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id"),
            nullable=False,
            index=True,
            **_audit("Project ID", "分類の所有Project"),
        ),
        sa.Column(
            "name",
            sa.String(100),
            nullable=False,
            **_audit("分類名", "削除済みを除き案件内で一意"),
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            **_audit("表示順", "一覧と選択肢の並び"),
        ),
        _version(),
        _user("created_by", "作成者", "作成ユーザー"),
        _user("updated_by", "更新者", "更新ユーザー"),
        *_timestamps(),
        comment=db_comment("Q&A分類", "案件ごとの分類と表示順"),
    )
    op.create_index(
        "uq_qa_categories_name",
        "qa_categories",
        ["project_id", sa.text("lower(btrim(name))")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "qa_items",
        sa.Column(
            "id", sa.Integer(), primary_key=True, **_audit("Q&A内部ID", "Q&Aの識別子")
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id"),
            nullable=False,
            index=True,
            **_audit("Project ID", "Q&Aの所有Project"),
        ),
        sa.Column(
            "qa_code",
            sa.String(32),
            nullable=False,
            **_audit("Q&A ID", "案件内で一意のQA-n。削除済みも番号を再利用しない"),
        ),
        sa.Column(
            "title", sa.String(255), nullable=False, **_audit("件名", "質問の件名")
        ),
        sa.Column(
            "question",
            sa.Text(),
            server_default="",
            nullable=False,
            **_audit("質問内容", "質問の本文"),
        ),
        sa.Column(
            "status",
            sa.String(32),
            server_default="awaiting_answer",
            nullable=False,
            **_audit("ステータス", "回答待ち・確認待ち・解決済み・取り下げ"),
        ),
        sa.Column(
            "visibility",
            sa.String(16),
            server_default="internal",
            nullable=False,
            **_audit("公開範囲", "社内限定または顧客公開"),
        ),
        _user("asker_id", "質問者", "起票したユーザー"),
        _user("answerer_id", "回答者", "未割当はNULL"),
        sa.Column(
            "due_date", sa.Date(), **_audit("回答希望日", "超過時に強調する期限")
        ),
        sa.Column(
            "category_id",
            sa.Integer(),
            sa.ForeignKey("qa_categories.id"),
            index=True,
            **_audit("分類ID", "削除済みの分類は分類なしとして扱う"),
        ),
        sa.Column(
            "answer", sa.Text(), **_audit("回答内容", "質問とは別に保持する回答")
        ),
        _user("answered_by", "回答した人", "最後に回答した人"),
        sa.Column(
            "answered_at",
            sa.DateTime(timezone=True),
            **_audit("回答日時", "最後に回答した時刻"),
        ),
        _user("resolved_by", "解決した人", "了承した人"),
        sa.Column(
            "resolved_at",
            sa.DateTime(timezone=True),
            **_audit("解決日時", "了承した時刻"),
        ),
        _user("withdrawn_by", "取り下げた人", "取り下げ操作者"),
        sa.Column(
            "withdrawn_at",
            sa.DateTime(timezone=True),
            **_audit("取り下げ日時", "取り下げ時刻"),
        ),
        sa.Column(
            "withdrawn_reason",
            sa.Text(),
            **_audit("取り下げ理由", "取り下げ時に必須の理由"),
        ),
        sa.Column(
            "requirement_document_id",
            sa.Integer(),
            sa.ForeignKey("requirement_documents.id"),
            index=True,
            **_audit("要件定義書ID", "未決事項の役割を持つ場合の対象文書"),
        ),
        sa.Column(
            "blocks_approval",
            sa.Boolean(),
            server_default="false",
            nullable=False,
            **_audit("承認前に解決が必要", "要件定義書がある場合だけ設定可"),
        ),
        sa.Column(
            "impact_scope",
            sa.Text(),
            **_audit("影響範囲", "未決事項としての影響範囲"),
        ),
        _version(),
        _user("created_by", "作成者", "作成ユーザー"),
        _user("updated_by", "更新者", "更新ユーザー"),
        *_timestamps(),
        sa.UniqueConstraint("project_id", "qa_code", name="uq_qa_items_project_code"),
        sa.CheckConstraint(
            "status IN ('awaiting_answer', 'awaiting_confirmation', 'resolved', "
            "'withdrawn')",
            name="ck_qa_items_status",
        ),
        sa.CheckConstraint(
            "visibility IN ('internal', 'customer')", name="ck_qa_items_visibility"
        ),
        sa.CheckConstraint(
            "NOT blocks_approval OR requirement_document_id IS NOT NULL",
            name="ck_qa_items_blocks_requires_document",
        ),
        comment=db_comment("Q&A", "案件内の質問・回答・確認状態"),
    )
    op.create_index("ix_qa_items_project_status", "qa_items", ["project_id", "status"])
    op.create_index(
        "ix_qa_items_answerer_status", "qa_items", ["answerer_id", "status"]
    )
    op.create_index("ix_qa_items_asker_status", "qa_items", ["asker_id", "status"])

    op.create_table(
        "qa_item_links",
        *_link_columns("qa_item_id", "qa_items"),
        sa.UniqueConstraint(
            "qa_item_id", "target_kind", "target_id", name="uq_qa_item_links_target"
        ),
        comment=db_comment("Q&A関連", "Q&Aから成果物への関連と作成経緯"),
    )
    op.create_index(
        "ix_qa_item_links_reverse",
        "qa_item_links",
        ["project_id", "target_kind", "target_id"],
    )

    op.create_table(
        "qa_comments",
        sa.Column(
            "id",
            sa.Integer(),
            primary_key=True,
            **_audit("コメントID", "コメントの識別子"),
        ),
        sa.Column(
            "qa_item_id",
            sa.Integer(),
            sa.ForeignKey("qa_items.id"),
            nullable=False,
            index=True,
            **_audit("Q&A内部ID", "コメント対象のQ&A"),
        ),
        sa.Column(
            "parent_comment_id",
            sa.Integer(),
            sa.ForeignKey("qa_comments.id"),
            **_audit("親コメントID", "返信先のコメント"),
        ),
        sa.Column(
            "audience",
            sa.String(16),
            server_default="internal",
            nullable=False,
            **_audit("公開先", "社内向けまたは顧客向け"),
        ),
        sa.Column("body", sa.Text(), nullable=False, **_audit("本文", "コメント本文")),
        sa.Column(
            "is_resolved",
            sa.Boolean(),
            server_default="false",
            nullable=False,
            **_audit("解決済み", "スレッドの解決状態"),
        ),
        _version(),
        _user("created_by", "投稿者", "投稿ユーザー"),
        _user("updated_by", "更新者", "更新ユーザー"),
        *_timestamps(),
        sa.CheckConstraint(
            "audience IN ('internal', 'customer')", name="ck_qa_comments_audience"
        ),
        comment=db_comment("Q&Aコメント", "社内向け・顧客向けのコメント"),
    )

    op.create_table(
        "qa_change_logs",
        sa.Column(
            "id", sa.Integer(), primary_key=True, **_audit("履歴ID", "変更履歴の識別子")
        ),
        sa.Column(
            "qa_item_id",
            sa.Integer(),
            sa.ForeignKey("qa_items.id"),
            nullable=False,
            index=True,
            **_audit("Q&A内部ID", "変更したQ&A"),
        ),
        sa.Column(
            "action",
            sa.String(64),
            nullable=False,
            **_audit("操作", "作成・更新・回答などの操作種別"),
        ),
        sa.Column("field_name", sa.String(64), **_audit("項目", "変更した項目")),
        sa.Column("old_value", JSONB(), **_audit("変更前", "変更前の値")),
        sa.Column("new_value", JSONB(), **_audit("変更後", "変更後の値")),
        sa.Column(
            "reason", sa.Text(), **_audit("理由", "代理解決・取り下げなどの理由")
        ),
        sa.Column(
            "guest_visible",
            sa.Boolean(),
            server_default="false",
            nullable=False,
            **_audit("ゲスト表示可", "顧客公開の質問でゲストへ見せてよい履歴"),
        ),
        _user("changed_by", "操作者", "変更したユーザー"),
        *_timestamps(deleted=False, updated=False),
        comment=db_comment("Q&A変更履歴", "操作と項目の前後の値"),
    )

    op.create_table(
        "todos",
        sa.Column(
            "id", sa.Integer(), primary_key=True, **_audit("ToDo ID", "ToDoの識別子")
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id"),
            nullable=False,
            index=True,
            **_audit("Project ID", "ToDoの所有Project"),
        ),
        sa.Column(
            "title", sa.String(255), nullable=False, **_audit("ToDo内容", "1行の内容")
        ),
        _user("assignee_id", "担当者", "初期値は作成者"),
        sa.Column("due_date", sa.Date(), **_audit("期限", "超過時に強調する期限")),
        sa.Column("note", sa.Text(), **_audit("補足メモ", "ToDoの補足")),
        sa.Column(
            "is_done",
            sa.Boolean(),
            server_default="false",
            nullable=False,
            **_audit("完了", "未完了・完了の2値"),
        ),
        _user("completed_by", "完了した人", "完了操作者"),
        sa.Column(
            "completed_at",
            sa.DateTime(timezone=True),
            **_audit("完了日時", "完了した時刻"),
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            **_audit("表示順", "同じ期限内の並び"),
        ),
        _version(),
        _user("created_by", "作成者", "作成ユーザー"),
        _user("updated_by", "更新者", "更新ユーザー"),
        *_timestamps(),
        comment=db_comment("ToDo", "案件内の軽い作業と完了状態"),
    )
    op.create_index(
        "ix_todos_project_done_due", "todos", ["project_id", "is_done", "due_date"]
    )
    op.create_index("ix_todos_assignee_done", "todos", ["assignee_id", "is_done"])

    op.create_table(
        "todo_links",
        *_link_columns("todo_id", "todos"),
        sa.UniqueConstraint(
            "todo_id", "target_kind", "target_id", name="uq_todo_links_target"
        ),
        comment=db_comment("ToDo関連", "ToDoから成果物・Q&Aへの関連"),
    )
    op.create_index(
        "ix_todo_links_reverse",
        "todo_links",
        ["project_id", "target_kind", "target_id"],
    )

    op.add_column(
        "comment_mentions",
        sa.Column(
            "qa_comment_id",
            sa.Integer(),
            sa.ForeignKey("qa_comments.id", ondelete="CASCADE"),
        ),
    )
    op.create_unique_constraint(
        "uq_mentions_qa_comment_id_user",
        "comment_mentions",
        ["qa_comment_id", "user_id"],
    )
    op.drop_constraint("ck_comment_mentions_one_parent", "comment_mentions")
    op.create_check_constraint(
        "ck_comment_mentions_one_parent", "comment_mentions", NEW_MENTION_CHECK
    )

    bind = op.get_bind()
    for code, description in PERMISSIONS:
        bind.execute(
            sa.text("""
                INSERT INTO permissions (code, description, created_at, updated_at)
                VALUES (:code, :description, now(), now())
                ON CONFLICT (code) DO NOTHING
            """),
            {"code": code, "description": description},
        )
    for role, codes in GRANTS.items():
        bind.execute(
            sa.text("""
                INSERT INTO role_permissions (role_id, permission_id, created_at)
                SELECT roles.id, permissions.id, now()
                FROM roles CROSS JOIN permissions
                WHERE roles.scope = 'project' AND roles.key = :role
                  AND permissions.code = ANY(:codes)
                ON CONFLICT (role_id, permission_id) DO NOTHING
            """),
            {"role": role, "codes": codes},
        )


def downgrade() -> None:
    """追加した権限・列・テーブルを削除する。Q&A宛てのメンションも削除する。"""
    bind = op.get_bind()
    codes = [code for code, _ in PERMISSIONS]
    bind.execute(
        sa.text("""
            DELETE FROM role_permissions WHERE permission_id IN (
                SELECT id FROM permissions WHERE code = ANY(:codes)
            )
        """),
        {"codes": codes},
    )
    bind.execute(
        sa.text("DELETE FROM permissions WHERE code = ANY(:codes)"), {"codes": codes}
    )
    bind.execute(
        sa.text("DELETE FROM comment_mentions WHERE qa_comment_id IS NOT NULL")
    )
    bind.execute(
        sa.text(
            "DELETE FROM notifications WHERE target_type IN ('qa_item', 'qa_comment')"
        )
    )
    op.drop_constraint("ck_comment_mentions_one_parent", "comment_mentions")
    op.create_check_constraint(
        "ck_comment_mentions_one_parent", "comment_mentions", OLD_MENTION_CHECK
    )
    op.drop_constraint(
        "uq_mentions_qa_comment_id_user", "comment_mentions", type_="unique"
    )
    op.drop_column("comment_mentions", "qa_comment_id")
    op.drop_table("todo_links")
    op.drop_table("todos")
    op.drop_table("qa_change_logs")
    op.drop_table("qa_comments")
    op.drop_table("qa_item_links")
    op.drop_table("qa_items")
    op.drop_table("qa_categories")
