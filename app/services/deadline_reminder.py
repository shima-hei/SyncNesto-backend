"""期限が今日か明日のQ&AとToDoを、日次で担当者へ知らせる。"""

import logging
from datetime import date, timedelta
from time import monotonic

from sqlalchemy import literal, select, text, union_all
from sqlalchemy.orm import Session

from app.db.session import session_local
from app.models.demo import DemoSession
from app.models.notification import NotificationTargetType, NotificationType
from app.models.project import Project
from app.models.qa import QaItem
from app.models.tenant import Tenant
from app.models.todo import Todo
from app.schemas.deadline_reminder import DeadlineReminderResult
from app.services.home import home_today
from app.services.notification import NotificationService
from app.services.qa import QaService

logger = logging.getLogger(__name__)
REMINDER_LOCK = 731892606
REMINDER_ZONE = "Asia/Tokyo"
BUDGET_SECONDS = 40


class DeadlineReminderService:
    """同じ期限につき一度だけ、アプリ内の通知を残す。

    重複は通知の一意制約で防ぐため、同じ日に再実行しても増えない。
    期限を変えた場合は、新しい期限で改めて知らせる。
    """

    def run(self) -> DeadlineReminderResult:
        """多重実行を避け、時間内に終わらない分は次回に回す。"""
        result = DeadlineReminderResult()
        deadline = monotonic() + BUDGET_SECONDS
        with session_local() as lock_db:
            if not lock_db.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": REMINDER_LOCK}
            ):
                result.status = "busy"
                return result
            for tenant_id, kind, identifier in self._due(home_today(REMINDER_ZONE)):
                if monotonic() >= deadline:
                    result.has_more = True
                    break
                result.checked_count += 1
                try:
                    self._remind(tenant_id, kind, identifier)
                except Exception:
                    result.failed_count += 1
                    logger.error("Deadline reminder failed: %s %s", kind, identifier)
        logger.info(
            "Deadline reminders finished: checked=%s failed=%s has_more=%s",
            result.checked_count,
            result.failed_count,
            result.has_more,
        )
        return result

    def _due(self, today: date) -> list[tuple[int, str, int]]:
        """期限の近い順に、有効な組織・案件の未完了分だけを返す。"""
        window = (today, today + timedelta(days=1))

        def query(model, kind: str, *conditions):
            return (
                select(
                    Project.tenant_id,
                    literal(kind).label("kind"),
                    model.id.label("id"),
                    model.due_date.label("due_date"),
                )
                .join(Project, Project.id == model.project_id)
                .join(Tenant, Tenant.id == Project.tenant_id)
                .where(
                    model.due_date.between(*window),
                    model.deleted_at.is_(None),
                    Project.deleted_at.is_(None),
                    Tenant.status == "active",
                    ~select(DemoSession.id)
                    .where(DemoSession.tenant_id == Tenant.id)
                    .exists(),
                    *conditions,
                )
            )

        due = union_all(
            query(
                QaItem,
                "qa",
                QaItem.status == "awaiting_answer",
                QaItem.answerer_id.is_not(None),
            ),
            query(Todo, "todo", Todo.is_done.is_(False), Todo.assignee_id.is_not(None)),
        ).subquery()
        with session_local() as db:
            rows = db.execute(
                select(due.c.tenant_id, due.c.kind, due.c.id).order_by(
                    due.c.due_date, due.c.kind, due.c.id
                )
            )
            return [(row.tenant_id, row.kind, row.id) for row in rows]

    def _remind(self, tenant_id: int, kind: str, identifier: int) -> None:
        """1件ごとに確定し、失敗を他の対象へ広げない。"""
        with session_local() as db:
            db.info["tenant_id"] = tenant_id
            if kind == "qa":
                if item := db.get(QaItem, identifier):
                    QaService().remind_due(db, item)
            elif todo := db.get(Todo, identifier):
                self._remind_todo(db, todo)
            db.commit()

    def _remind_todo(self, db: Session, todo: Todo) -> None:
        if todo.assignee_id is None or todo.due_date is None:
            return
        NotificationService().emit(
            db,
            recipient_ids={todo.assignee_id},
            actor_id=None,
            project_id=todo.project_id,
            kind=NotificationType.TODO_DUE,
            target_type=NotificationTargetType.TODO,
            target_id=todo.id,
            version=int(f"{todo.due_date:%Y%m%d}"),
            target_title=todo.title,
            context={},
            excerpt=f"期限：{todo.due_date:%Y/%m/%d}",
        )
