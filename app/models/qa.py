"""案件内の質問票（Q&A）と分類・関連・コメント・変更履歴。"""

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.comment_image import CommentImage, comment_images
from app.models.comment_mention import MentionedComment
from app.models.comments import db_comment

QA_STATUSES = ("awaiting_answer", "awaiting_confirmation", "resolved", "withdrawn")
QA_OPEN_STATUSES = ("awaiting_answer", "awaiting_confirmation")
QA_VISIBILITIES = ("internal", "customer")
QA_COMMENT_AUDIENCES = ("internal", "customer")


def _in(column: str, values: tuple[str, ...]) -> str:
    """CHECK制約用に許可値の一覧を組み立てる。"""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class QaCategory(Base):
    """案件ごとに管理するQ&Aの分類。"""

    __tablename__ = "qa_categories"
    __table_args__ = (
        Index(
            "uq_qa_categories_name",
            "project_id",
            text("lower(btrim(name))"),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        {"comment": db_comment("Q&A分類", "案件ごとの分類と表示順")},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("分類ID", "分類の識別子")
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
        index=True,
        comment=db_comment("Project ID", "分類の所有Project"),
    )
    name: Mapped[str] = mapped_column(
        String(100), comment=db_comment("分類名", "削除済みを除き案件内で一意")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        comment=db_comment("表示順", "一覧と選択肢の並び"),
    )
    version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", comment=db_comment("版", "楽観的排他")
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("作成者", "作成ユーザー")
    )
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("更新者", "更新ユーザー")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("作成日時", "分類の作成時刻"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        comment=db_comment("更新日時", "分類の更新時刻"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        comment=db_comment("削除日時", "削除後のQ&Aは分類なしとして表示"),
    )


class QaItem(Base):
    """質問・回答・確認の状態を持つQ&A。"""

    __tablename__ = "qa_items"
    __table_args__ = (
        UniqueConstraint("project_id", "qa_code", name="uq_qa_items_project_code"),
        CheckConstraint(_in("status", QA_STATUSES), name="ck_qa_items_status"),
        CheckConstraint(
            _in("visibility", QA_VISIBILITIES), name="ck_qa_items_visibility"
        ),
        CheckConstraint(
            "NOT blocks_approval OR requirement_document_id IS NOT NULL",
            name="ck_qa_items_blocks_requires_document",
        ),
        Index("ix_qa_items_project_status", "project_id", "status"),
        Index("ix_qa_items_answerer_status", "answerer_id", "status"),
        Index("ix_qa_items_asker_status", "asker_id", "status"),
        Index(
            "uq_qa_items_legacy_open_issue_id",
            "legacy_open_issue_id",
            unique=True,
            postgresql_where=text("legacy_open_issue_id IS NOT NULL"),
        ),
        {"comment": db_comment("Q&A", "案件内の質問・回答・確認状態")},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("Q&A内部ID", "Q&Aの識別子")
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
        index=True,
        comment=db_comment("Project ID", "Q&Aの所有Project"),
    )
    qa_code: Mapped[str] = mapped_column(
        String(32),
        comment=db_comment(
            "Q&A ID", "案件内で一意のQA-n。削除済みも番号を再利用しない"
        ),
    )
    title: Mapped[str] = mapped_column(
        String(255), comment=db_comment("件名", "一覧に表示する質問の件名")
    )
    question: Mapped[str] = mapped_column(
        Text,
        default="",
        server_default="",
        comment=db_comment("質問内容", "質問の本文"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default="awaiting_answer",
        server_default="awaiting_answer",
        comment=db_comment("ステータス", "回答待ち・確認待ち・解決済み・取り下げ"),
    )
    visibility: Mapped[str] = mapped_column(
        String(16),
        default="internal",
        server_default="internal",
        comment=db_comment("公開範囲", "社内限定または顧客公開"),
    )
    asker_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"),
        comment=db_comment("質問者", "起票したユーザー"),
    )
    answerer_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"),
        comment=db_comment("回答者", "未割当はNULL"),
    )
    due_date: Mapped[date | None] = mapped_column(
        Date, comment=db_comment("回答希望日", "超過時に強調する期限")
    )
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("qa_categories.id"),
        index=True,
        comment=db_comment("分類ID", "削除済みの分類は分類なしとして扱う"),
    )
    answer: Mapped[str | None] = mapped_column(
        Text, comment=db_comment("回答内容", "質問とは別に保持する回答")
    )
    answered_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("回答した人", "最後に回答した人")
    )
    answered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("回答日時", "最後に回答した時刻")
    )
    resolved_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("解決した人", "了承した人")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("解決日時", "了承した時刻")
    )
    withdrawn_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("取り下げた人", "取り下げ操作者")
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("取り下げ日時", "取り下げ時刻")
    )
    withdrawn_reason: Mapped[str | None] = mapped_column(
        Text, comment=db_comment("取り下げ理由", "取り下げ時に必須の理由")
    )
    requirement_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("requirement_documents.id"),
        index=True,
        comment=db_comment("要件定義書ID", "未決事項の役割を持つ場合の対象文書"),
    )
    blocks_approval: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        comment=db_comment("承認前に解決が必要", "要件定義書がある場合だけ設定可"),
    )
    impact_scope: Mapped[str | None] = mapped_column(
        Text, comment=db_comment("影響範囲", "未決事項としての影響範囲")
    )
    # 未決事項（requirement_open_issues、OI-003で廃止）から移したQ&Aだけが持つ。
    # 過去の記録が旧IDを指すため、旧ID・元のコード・元の要件定義書を残す。
    legacy_open_issue_id: Mapped[int | None] = mapped_column(
        Integer,
        comment=db_comment(
            "移行元の未決事項ID",
            "廃止した未決事項の旧ID。承認・履歴・コメント・関連・通知の旧IDから引く",
        ),
    )
    legacy_open_issue_code: Mapped[str | None] = mapped_column(
        String(100),
        comment=db_comment("移行元の未決事項コード", "廃止した未決事項のISSUE-n"),
    )
    legacy_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("requirement_documents.id"),
        comment=db_comment(
            "移行元の要件定義書ID", "廃止した未決事項が属していた要件定義書"
        ),
    )
    version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", comment=db_comment("版", "楽観的排他")
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("作成者", "作成ユーザー")
    )
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("更新者", "更新ユーザー")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("質問日時", "Q&Aの作成時刻"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        comment=db_comment("更新日時", "Q&Aの更新時刻"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("削除日時", "ごみ箱へ移した時刻")
    )


class QaItemLink(Base):
    """Q&Aと成果物の関連。参照形式はスマートリンクと同じ。"""

    __tablename__ = "qa_item_links"
    __table_args__ = (
        UniqueConstraint(
            "qa_item_id", "target_kind", "target_id", name="uq_qa_item_links_target"
        ),
        Index("ix_qa_item_links_reverse", "project_id", "target_kind", "target_id"),
        {"comment": db_comment("Q&A関連", "Q&Aから成果物への関連と作成経緯")},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("関連ID", "関連の識別子")
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
        comment=db_comment("Project ID", "逆引き用に保持する所有Project"),
    )
    qa_item_id: Mapped[int] = mapped_column(
        ForeignKey("qa_items.id"),
        index=True,
        comment=db_comment("Q&A内部ID", "関連元のQ&A"),
    )
    target_kind: Mapped[str] = mapped_column(
        String(32), comment=db_comment("対象種別", "スマートリンクの種別")
    )
    target_id: Mapped[str] = mapped_column(
        String(36), comment=db_comment("対象ID", "数値IDまたはUUID")
    )
    container_id: Mapped[int | None] = mapped_column(
        Integer, comment=db_comment("親成果物ID", "テスト項目などの所属")
    )
    relation_type: Mapped[str] = mapped_column(
        String(32),
        default="related",
        server_default="related",
        comment=db_comment("関連種別", "関連・タスク化"),
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("作成者", "関連付けたユーザー")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("作成日時", "関連付けた時刻"),
    )


class QaComment(MentionedComment, Base):
    """社内向けと顧客向けを区別するQ&Aのコメント。"""

    __tablename__ = "qa_comments"
    __table_args__ = (
        CheckConstraint(
            _in("audience", QA_COMMENT_AUDIENCES), name="ck_qa_comments_audience"
        ),
        {"comment": db_comment("Q&Aコメント", "社内向け・顧客向けのコメント")},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("コメントID", "コメントの識別子")
    )
    qa_item_id: Mapped[int] = mapped_column(
        ForeignKey("qa_items.id"),
        index=True,
        comment=db_comment("Q&A内部ID", "コメント対象のQ&A"),
    )
    parent_comment_id: Mapped[int | None] = mapped_column(
        ForeignKey("qa_comments.id"),
        comment=db_comment("親コメントID", "返信先のコメント"),
    )
    audience: Mapped[str] = mapped_column(
        String(16),
        default="internal",
        server_default="internal",
        comment=db_comment("公開先", "社内向けまたは顧客向け"),
    )
    body: Mapped[str] = mapped_column(Text, comment=db_comment("本文", "コメント本文"))
    is_resolved: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        comment=db_comment("解決済み", "スレッドの解決状態"),
    )
    version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", comment=db_comment("版", "楽観的排他")
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("投稿者", "投稿ユーザー")
    )
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("更新者", "更新ユーザー")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("投稿日時", "コメントの作成時刻"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        comment=db_comment("更新日時", "コメントの更新時刻"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("削除日時", "論理削除の時刻")
    )
    images: Mapped[list[CommentImage]] = comment_images(CommentImage.qa_comment_id)


class QaChangeLog(Base):
    """状態・回答・担当などの前後の値。ゲストへ見せてよいかを保持する。"""

    __tablename__ = "qa_change_logs"
    __table_args__ = {"comment": db_comment("Q&A変更履歴", "操作と項目の前後の値")}

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("履歴ID", "変更履歴の識別子")
    )
    qa_item_id: Mapped[int] = mapped_column(
        ForeignKey("qa_items.id"),
        index=True,
        comment=db_comment("Q&A内部ID", "変更したQ&A"),
    )
    action: Mapped[str] = mapped_column(
        String(64), comment=db_comment("操作", "作成・更新・回答などの操作種別")
    )
    field_name: Mapped[str | None] = mapped_column(
        String(64), comment=db_comment("項目", "変更した項目")
    )
    old_value: Mapped[dict | list | str | int | bool | None] = mapped_column(
        JSONB, comment=db_comment("変更前", "変更前の値")
    )
    new_value: Mapped[dict | list | str | int | bool | None] = mapped_column(
        JSONB, comment=db_comment("変更後", "変更後の値")
    )
    reason: Mapped[str | None] = mapped_column(
        Text, comment=db_comment("理由", "代理解決・取り下げなどの理由")
    )
    guest_visible: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        comment=db_comment("ゲスト表示可", "顧客公開の質問でゲストへ見せてよい履歴"),
    )
    changed_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("操作者", "変更したユーザー")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("変更日時", "変更した時刻"),
    )
