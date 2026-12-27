"""案件内の軽いToDoと、タスク・Q&Aなどとの関連。"""

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.comments import db_comment


class Todo(Base):
    """1行の内容・担当・期限・完了状態だけを持つToDo。"""

    __tablename__ = "todos"
    __table_args__ = (
        Index("ix_todos_project_done_due", "project_id", "is_done", "due_date"),
        Index("ix_todos_assignee_done", "assignee_id", "is_done"),
        {"comment": db_comment("ToDo", "案件内の軽い作業と完了状態")},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("ToDo ID", "ToDoの識別子")
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
        index=True,
        comment=db_comment("Project ID", "ToDoの所有Project"),
    )
    title: Mapped[str] = mapped_column(
        String(255), comment=db_comment("ToDo内容", "1行の内容")
    )
    assignee_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("担当者", "初期値は作成者")
    )
    due_date: Mapped[date | None] = mapped_column(
        Date, comment=db_comment("期限", "超過時に強調する期限")
    )
    note: Mapped[str | None] = mapped_column(
        Text, comment=db_comment("補足メモ", "ToDoの補足")
    )
    is_done: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        comment=db_comment("完了", "未完了・完了の2値"),
    )
    completed_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("完了した人", "完了操作者")
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("完了日時", "完了した時刻")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        comment=db_comment("表示順", "同じ期限内の並び"),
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
        comment=db_comment("作成日時", "ToDoの作成時刻"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        comment=db_comment("更新日時", "ToDoの更新時刻"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment=db_comment("削除日時", "ごみ箱へ移した時刻")
    )


class TodoLink(Base):
    """ToDoと成果物・Q&Aの関連と、タスク昇格などの経緯。"""

    __tablename__ = "todo_links"
    __table_args__ = (
        UniqueConstraint(
            "todo_id", "target_kind", "target_id", name="uq_todo_links_target"
        ),
        Index("ix_todo_links_reverse", "project_id", "target_kind", "target_id"),
        {"comment": db_comment("ToDo関連", "ToDoから成果物・Q&Aへの関連")},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, comment=db_comment("関連ID", "関連の識別子")
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
        comment=db_comment("Project ID", "逆引き用に保持する所有Project"),
    )
    todo_id: Mapped[int] = mapped_column(
        ForeignKey("todos.id"),
        index=True,
        comment=db_comment("ToDo ID", "関連元のToDo"),
    )
    target_kind: Mapped[str] = mapped_column(
        String(32), comment=db_comment("対象種別", "スマートリンクの種別またはqa_item")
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
        comment=db_comment("関連種別", "関連・Q&AからのToDo化・タスク昇格"),
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment=db_comment("作成者", "関連付けたユーザー")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("作成日時", "関連付けた時刻"),
    )
