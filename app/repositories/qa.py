"""Q&A・分類・関連・コメント・履歴のDBアクセス。"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import Integer, Select, case, cast, func, or_, select, text, true
from sqlalchemy.orm import Session

from app.models.qa import (
    QA_OPEN_STATUSES,
    QaCategory,
    QaChangeLog,
    QaComment,
    QaItem,
    QaItemLink,
)

# タスク採番（1398362937）・ボード（1398362938）と重ならない案件単位のロック。
QA_CODE_LOCK = 1398362950
# 未決事項から移したQ&Aの監査ログ。ロールバック後も番号を再利用しないために読む。
QA_MIGRATED_EVENT = "qa_item.migrated_from_open_issue"


def guest_hidden_open_issue_ids() -> Select[tuple[int | None]]:
    """移行先のQ&Aが社内限定か削除済みで、ゲスト種別に見せない旧未決事項のID。"""
    return select(QaItem.legacy_open_issue_id).where(
        QaItem.legacy_open_issue_id.is_not(None),
        or_(QaItem.visibility != "customer", QaItem.deleted_at.is_not(None)),
    )


@dataclass(frozen=True)
class QaListFilters:
    """一覧・件数・出力で共通に使う絞り込み。"""

    q: str | None = None
    statuses: tuple[str, ...] = ()
    category_id: int | None = None
    answerer_id: int | None = None
    asker_id: int | None = None
    visibility: str | None = None
    overdue: bool | None = None
    customer_only: bool = False
    requirement_document_id: int | None = None
    blocks_approval: bool | None = None


class QaRepository:
    """論理削除済みを除いて案件内のQ&Aを扱う。"""

    def next_code(self, db: Session, project_id: int) -> str:
        """同じ案件の採番をtransaction終了まで直列化し、削除済みも数える。

        未決事項の移行をロールバックして消したQ&Aの番号も、移行時の監査ログから
        数えて再利用しない（OI-002）。
        """
        db.execute(
            text("SELECT pg_advisory_xact_lock(:lock, :project_id)"),
            {"lock": QA_CODE_LOCK, "project_id": project_id},
        )
        maximum = db.execute(
            text("""
                SELECT GREATEST(
                    (SELECT COALESCE(MAX(CAST(
                        substring(qa_code from '^QA-([0-9]+)$') AS INTEGER)), 0)
                    FROM qa_items WHERE project_id = :project_id),
                    (SELECT COALESCE(MAX(CAST(
                        substring(metadata->>'qa_code' from '^QA-([0-9]+)$')
                        AS INTEGER)), 0)
                    FROM audit_logs
                    WHERE project_id = :project_id AND event_type = :migrated)
                )
            """),
            {"project_id": project_id, "migrated": QA_MIGRATED_EVENT},
        ).scalar_one()
        return f"QA-{maximum + 1}"

    def get(
        self, db: Session, project_id: int, qa_id: int, *, lock: bool = False
    ) -> QaItem | None:
        """案件と一致する未削除のQ&Aを返す。"""
        statement = select(QaItem).where(
            QaItem.id == qa_id,
            QaItem.project_id == project_id,
            QaItem.deleted_at.is_(None),
        )
        if lock:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return db.scalar(statement)

    def _filtered(
        self, project_id: int, filters: QaListFilters, today: date
    ) -> Select[tuple[QaItem]]:
        statement = select(QaItem).where(
            QaItem.project_id == project_id, QaItem.deleted_at.is_(None)
        )
        if filters.customer_only:
            statement = statement.where(QaItem.visibility == "customer")
        if filters.q:
            pattern = f"%{filters.q}%"
            statement = statement.where(
                or_(
                    QaItem.title.ilike(pattern),
                    QaItem.question.ilike(pattern),
                    QaItem.answer.ilike(pattern),
                    QaItem.qa_code.ilike(pattern),
                )
            )
        if filters.statuses:
            statement = statement.where(QaItem.status.in_(filters.statuses))
        if filters.category_id is not None:
            statement = statement.where(QaItem.category_id == filters.category_id)
        if filters.answerer_id is not None:
            statement = statement.where(QaItem.answerer_id == filters.answerer_id)
        if filters.asker_id is not None:
            statement = statement.where(QaItem.asker_id == filters.asker_id)
        if filters.visibility is not None:
            statement = statement.where(QaItem.visibility == filters.visibility)
        if filters.requirement_document_id is not None:
            statement = statement.where(
                QaItem.requirement_document_id == filters.requirement_document_id
            )
        if filters.blocks_approval is not None:
            statement = statement.where(
                QaItem.blocks_approval.is_(filters.blocks_approval)
            )
        if filters.overdue is not None:
            overdue = (
                QaItem.due_date.is_not(None)
                & (QaItem.due_date < today)
                & QaItem.status.in_(QA_OPEN_STATUSES)
            )
            statement = statement.where(overdue if filters.overdue else ~overdue)
        return statement

    def page(
        self,
        db: Session,
        project_id: int,
        filters: QaListFilters,
        *,
        sort: str,
        page: int,
        page_size: int,
        today: date,
    ) -> tuple[list[QaItem], int]:
        """1回の件数取得と1回の行取得で返す。"""
        statement = self._filtered(project_id, filters, today)
        total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
        number = func.coalesce(
            cast(func.substring(QaItem.qa_code, "^QA-([0-9]+)$"), Integer), 0
        )
        orders = {
            "code": [number.asc()],
            "-code": [number.desc()],
            "due_date": [QaItem.due_date.asc().nulls_last(), number.asc()],
            "-due_date": [QaItem.due_date.desc().nulls_last(), number.desc()],
            "updated_at": [QaItem.updated_at.asc(), QaItem.id.asc()],
            "-updated_at": [QaItem.updated_at.desc(), QaItem.id.desc()],
        }
        rows = db.scalars(
            statement.order_by(*orders[sort], QaItem.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return list(rows), total

    def summary(
        self, db: Session, project_id: int, filters: QaListFilters, today: date
    ) -> dict[str, int]:
        """状態ごとの件数と期限超過件数を1回で数える。"""
        statement = self._filtered(project_id, filters, today).subquery()
        overdue = (
            statement.c.due_date.is_not(None)
            & (statement.c.due_date < today)
            & statement.c.status.in_(QA_OPEN_STATUSES)
        )
        counts = {
            name: func.count(case((statement.c.status == name, 1)))
            for name in (
                "awaiting_answer",
                "awaiting_confirmation",
                "resolved",
                "withdrawn",
            )
        }
        row = (
            db.execute(
                select(
                    func.count().label("total"),
                    func.count(case((overdue, 1))).label("overdue"),
                    *(value.label(name) for name, value in counts.items()),
                ).select_from(statement)
            )
            .mappings()
            .one()
        )
        return dict(row)

    def document_counts(
        self, db: Session, project_id: int, document_id: int
    ) -> tuple[int, int, int]:
        """要件定義書に紐付いた未解決件数、そのうち承認前に解決が必要な件数、
        解決済み・取り下げの件数。"""
        open_ = QaItem.status.in_(QA_OPEN_STATUSES)
        row = db.execute(
            select(
                func.count().filter(open_),
                func.count().filter(open_, QaItem.blocks_approval.is_(True)),
                func.count().filter(~open_),
            ).where(
                QaItem.project_id == project_id,
                QaItem.requirement_document_id == document_id,
                QaItem.deleted_at.is_(None),
            )
        ).one()
        return int(row[0]), int(row[1]), int(row[2])

    def document_items(
        self, db: Session, project_id: int, document_id: int, *, customer_only: bool
    ) -> list[tuple[QaItem, int | None]]:
        """要件定義書の未決事項の章に載せるQ&Aと、関連する要件ID（OI-002）。

        移行した未決事項は元の順、その後に新しく紐付いたQ&Aを並べる。
        """
        items = list(
            db.scalars(
                select(QaItem)
                .where(
                    QaItem.project_id == project_id,
                    QaItem.requirement_document_id == document_id,
                    QaItem.deleted_at.is_(None),
                    QaItem.visibility == "customer" if customer_only else true(),
                )
                .order_by(
                    QaItem.legacy_open_issue_id.is_(None),
                    QaItem.legacy_open_issue_id,
                    QaItem.id,
                )
            )
        )
        related: dict[int, int] = {}
        if items:
            for qa_item_id, target_id in db.execute(
                select(QaItemLink.qa_item_id, QaItemLink.target_id)
                .where(
                    QaItemLink.qa_item_id.in_([item.id for item in items]),
                    QaItemLink.target_kind == "requirement",
                    QaItemLink.container_id == document_id,
                )
                .order_by(QaItemLink.id)
            ):
                if target_id.isdigit():
                    related.setdefault(qa_item_id, int(target_id))
        return [(item, related.get(item.id)) for item in items]

    def categories(self, db: Session, project_id: int) -> list[QaCategory]:
        """未削除の分類を表示順で返す。"""
        return list(
            db.scalars(
                select(QaCategory)
                .where(
                    QaCategory.project_id == project_id,
                    QaCategory.deleted_at.is_(None),
                )
                .order_by(QaCategory.sort_order, QaCategory.id)
            )
        )

    def get_category(
        self, db: Session, project_id: int, category_id: int, *, lock: bool = False
    ) -> QaCategory | None:
        """案件と一致する未削除の分類を返す。"""
        statement = select(QaCategory).where(
            QaCategory.id == category_id,
            QaCategory.project_id == project_id,
            QaCategory.deleted_at.is_(None),
        )
        if lock:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return db.scalar(statement)

    def links(self, db: Session, qa_item_id: int) -> list[QaItemLink]:
        """関連を作成順で返す。"""
        return list(
            db.scalars(
                select(QaItemLink)
                .where(QaItemLink.qa_item_id == qa_item_id)
                .order_by(QaItemLink.id)
            )
        )

    def reverse(
        self,
        db: Session,
        project_id: int,
        target_kind: str,
        target_id: str,
        *,
        customer_only: bool,
    ) -> list[QaItem]:
        """対象に関連付いた未削除のQ&Aを番号順で返す。"""
        statement = (
            select(QaItem)
            .join(QaItemLink, QaItemLink.qa_item_id == QaItem.id)
            .where(
                QaItemLink.project_id == project_id,
                QaItemLink.target_kind == target_kind,
                QaItemLink.target_id == target_id,
                QaItem.project_id == project_id,
                QaItem.deleted_at.is_(None),
            )
            .order_by(QaItem.id)
        )
        if customer_only:
            statement = statement.where(QaItem.visibility == "customer")
        return list(db.scalars(statement))

    def guest_question_usage(
        self,
        db: Session,
        project_id: int,
        user_id: int,
        *,
        exclude_id: int | None = None,
    ) -> tuple[int, int]:
        """本人が登録した、解決していない質問の件数と質問内容の合計文字数。

        自分で取り下げて枠を空けられないよう、取り下げた質問も数える。
        """
        statement = select(
            func.count(), func.coalesce(func.sum(func.length(QaItem.question)), 0)
        ).where(
            QaItem.project_id == project_id,
            QaItem.asker_id == user_id,
            QaItem.status != "resolved",
            QaItem.deleted_at.is_(None),
        )
        if exclude_id is not None:
            statement = statement.where(QaItem.id != exclude_id)
        count, size = db.execute(statement).one()
        return count, size

    def comment_usage(
        self,
        db: Session,
        qa_item_id: int,
        user_id: int,
        *,
        exclude_id: int | None = None,
    ) -> tuple[int, int]:
        """本人が質問に投稿したコメントの件数と本文の合計文字数。"""
        statement = select(
            func.count(), func.coalesce(func.sum(func.length(QaComment.body)), 0)
        ).where(
            QaComment.qa_item_id == qa_item_id,
            QaComment.created_by == user_id,
            QaComment.deleted_at.is_(None),
        )
        if exclude_id is not None:
            statement = statement.where(QaComment.id != exclude_id)
        count, size = db.execute(statement).one()
        return count, size

    def comments(
        self, db: Session, qa_item_id: int, *, customer_only: bool
    ) -> list[QaComment]:
        """未削除のコメントを投稿順で返す。"""
        statement = select(QaComment).where(
            QaComment.qa_item_id == qa_item_id, QaComment.deleted_at.is_(None)
        )
        if customer_only:
            statement = statement.where(QaComment.audience == "customer")
        return list(db.scalars(statement.order_by(QaComment.id)))

    def get_comment(
        self, db: Session, qa_item_id: int, comment_id: int, *, lock: bool = False
    ) -> QaComment | None:
        """Q&Aと一致する未削除のコメントを返す。"""
        statement = select(QaComment).where(
            QaComment.id == comment_id,
            QaComment.qa_item_id == qa_item_id,
            QaComment.deleted_at.is_(None),
        )
        if lock:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return db.scalar(statement)

    def change_logs(
        self, db: Session, qa_item_id: int, *, guest_only: bool
    ) -> list[QaChangeLog]:
        """履歴を時系列で返す。"""
        statement = select(QaChangeLog).where(QaChangeLog.qa_item_id == qa_item_id)
        if guest_only:
            statement = statement.where(QaChangeLog.guest_visible.is_(True))
        return list(db.scalars(statement.order_by(QaChangeLog.id)))
