"""案件概要の「止まっていること」を、種類ごとの件数と上位の行だけで取得する。"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.orm import Session

from app.models.qa import QA_OPEN_STATUSES, QaItem
from app.models.task import Task
from app.models.user import User

GROUP_ITEM_LIMIT = 3


@dataclass(frozen=True)
class QaCounts:
    """閲覧できるQ&Aの件数と、種類ごとの一番古い期限。"""

    total: int
    unresolved: int
    overdue: int
    blocks_approval: int
    oldest_overdue: date | None
    oldest_blocking: date | None


class ProjectOverviewRepository:
    """全件をアプリ側に読み込まず、件数はSQLで数える。"""

    def tasks(
        self,
        db: Session,
        scope: tuple[ColumnElement[bool], ...],
        *order: ColumnElement,
    ) -> list[tuple[Task, str | None]]:
        """条件に合うタスクの上位と、担当者の名前を1回で返す。"""
        rows = db.execute(
            select(Task, User.name)
            .outerjoin(User, User.id == Task.assignee_id)
            .where(*scope)
            .order_by(*order)
            .limit(GROUP_ITEM_LIMIT)
        )
        return [(task, name) for task, name in rows]

    def qa_scope(
        self, project_id: int, *, customer_only: bool
    ) -> tuple[ColumnElement[bool], ...]:
        """案件内の未削除のQ&A。ゲスト種別には顧客公開だけを渡す。"""
        scope = (QaItem.project_id == project_id, QaItem.deleted_at.is_(None))
        return (*scope, QaItem.visibility == "customer") if customer_only else scope

    def qa_counts(
        self, db: Session, scope: tuple[ColumnElement[bool], ...], today: date
    ) -> QaCounts:
        """未解決・期限超過・承認前に解決の件数を1回で数える。"""
        unresolved = QaItem.status.in_(QA_OPEN_STATUSES)
        overdue = unresolved & (QaItem.due_date < today)
        blocking = unresolved & QaItem.blocks_approval.is_(True)
        row = db.execute(
            select(
                func.count(),
                func.count().filter(unresolved),
                func.count().filter(overdue),
                func.count().filter(blocking),
                func.min(QaItem.due_date).filter(overdue),
                func.min(QaItem.due_date).filter(blocking),
            )
            .select_from(QaItem)
            .where(*scope)
        ).one()
        return QaCounts(*row)

    def qa(
        self, db: Session, scope: tuple[ColumnElement[bool], ...]
    ) -> list[tuple[QaItem, str | None]]:
        """未解決のQ&Aを期限の早い順に返す。回答待ちは回答者、確認待ちは質問者が担当。"""
        owner_id = case(
            (QaItem.status == "awaiting_answer", QaItem.answerer_id),
            else_=QaItem.asker_id,
        )
        rows = db.execute(
            select(QaItem, User.name)
            .outerjoin(User, User.id == owner_id)
            .where(*scope, QaItem.status.in_(QA_OPEN_STATUSES))
            .order_by(QaItem.due_date.asc().nulls_last(), QaItem.id)
            .limit(GROUP_ITEM_LIMIT)
        )
        return [(item, name) for item, name in rows]
