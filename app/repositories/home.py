"""HOMEの所属・権限による絞り込みとDB集計。"""

from datetime import date, timedelta

from sqlalchemy import (
    Integer,
    Select,
    String,
    case,
    cast,
    false,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session

from app.models.project import Project, ProjectMember
from app.models.qa import QaItem
from app.models.rbac import Permission, Role, RolePermission
from app.models.task import Task
from app.models.todo import Todo
from app.models.user import User
from app.repositories.home_due import NEAR_DUE_DAYS, due_buckets, due_counts

FINISHED_STATUSES = ("done", "cancelled")


class HomeRepository:
    """業務データを変更せず、必要な行と集計だけを取得する。"""

    def member_projects(
        self, user_id: int, system_permissions: dict[str, bool], *, tasks: bool
    ) -> Select:
        """system権限があってもHOMEは有効な参加案件に限定する。"""
        codes = ("project:read", "task:read") if tasks else ("project:read",)
        return self.permitted_projects(user_id, codes)

    def permitted_projects(self, user_id: int, codes: tuple[str, ...]) -> Select:
        """有効な参加案件のうち、ロールがすべての権限を持つものに限定する。"""
        scope = (
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(
                Project.deleted_at.is_(None),
                ProjectMember.deleted_at.is_(None),
                ProjectMember.user_id == user_id,
            )
        )
        for code in codes:
            allowed_roles = (
                select(RolePermission.role_id)
                .join(Role, Role.id == RolePermission.role_id)
                .join(Permission, Permission.id == RolePermission.permission_id)
                .where(Role.scope == "project", Permission.code == code)
            )
            scope = scope.where(ProjectMember.role_id.in_(allowed_roles))
        return scope

    def task_scope(self, user_id: int) -> tuple:
        """本人が担当する未完了タスクのうち、閲覧できる案件のもの。"""
        projects = self.permitted_projects(user_id, ("project:read", "task:read"))
        return (
            Task.project_id.in_(projects.with_only_columns(Project.id)),
            Task.deleted_at.is_(None),
            Task.assignee_id == user_id,
            Task.status.not_in(FINISHED_STATUSES),
        )

    def todo_scope(self, user_id: int, *, guest: bool) -> tuple:
        """本人が担当する未完了のToDo。ゲストには返さない（Q-03）。"""
        projects = self.permitted_projects(user_id, ("project:read", "todo:read"))
        return (
            Todo.project_id.in_(projects.with_only_columns(Project.id)),
            Todo.deleted_at.is_(None),
            Todo.assignee_id == user_id,
            Todo.is_done.is_(False),
            *((false(),) if guest else ()),
        )

    def qa_scope(self, user_id: int, *, guest: bool) -> tuple:
        """閲覧できるQ&A。ゲストには社内限定を返さない（Q-03）。"""
        projects = self.permitted_projects(user_id, ("project:read", "qa:read"))
        return (
            QaItem.project_id.in_(projects.with_only_columns(Project.id)),
            QaItem.deleted_at.is_(None),
            *((QaItem.visibility == "customer",) if guest else ()),
        )

    @staticmethod
    def qa_mine(user_id: int):
        """本人の番のQ&A。回答者で回答待ちか、質問者で確認待ち。"""
        return or_(
            (QaItem.answerer_id == user_id) & (QaItem.status == "awaiting_answer"),
            (QaItem.asker_id == user_id) & (QaItem.status == "awaiting_confirmation"),
        )

    def work(
        self,
        db: Session,
        user_id: int,
        permissions: dict[str, bool],
        today: date,
        limit: int,
    ) -> tuple[dict, dict, list[dict]]:
        """本人の未完了タスクを期限・優先度順で上限付き取得する。"""
        scope = self.task_scope(user_id)
        near_date = today + timedelta(days=NEAR_DUE_DAYS)
        open_tasks = select(Task.due_date).where(*scope).subquery()
        buckets = due_buckets(db, open_tasks, open_tasks.c.due_date, today)
        counts = due_counts(buckets, today)
        summary = dict(
            total=sum(buckets.values()),
            overdue=counts["overdue"],
            due_today=counts["days"][0]["count"],
            due_soon=sum(day["count"] for day in counts["days"][1:]),
        )
        bucket = case(
            (Task.due_date < today, 0),
            (Task.due_date == today, 1),
            (Task.due_date <= near_date, 2),
            else_=3,
        )
        priority = case(
            (Task.priority == "critical", 0),
            (Task.priority == "high", 1),
            (Task.priority == "medium", 2),
            else_=3,
        )
        items = (
            db.execute(
                select(
                    Task.id,
                    Task.project_id,
                    Project.name.label("project_name"),
                    Project.project_code,
                    Task.task_code,
                    Task.title,
                    Task.status,
                    Task.priority,
                    Task.start_date,
                    Task.due_date,
                )
                .join(Project, Project.id == Task.project_id)
                .where(*scope)
                .order_by(bucket, Task.due_date.asc().nulls_last(), priority, Task.id)
                .limit(limit)
            )
            .mappings()
            .all()
        )
        return summary, counts, [dict(item) for item in items]

    def projects(
        self,
        db: Session,
        user_id: int,
        permissions: dict[str, bool],
        today: date,
        limit: int,
    ) -> tuple[int, list[dict]]:
        """先に案件を上限で絞り、その案件のタスクを一括集計する。"""
        scope = self.member_projects(user_id, permissions, tasks=False)
        total = db.scalar(select(func.count()).select_from(scope.subquery())) or 0
        task_projects = self.member_projects(
            user_id, permissions, tasks=True
        ).with_only_columns(Project.id)
        projects = (
            db.execute(
                scope.with_only_columns(
                    Project.id,
                    Project.project_code,
                    Project.name,
                    Project.id.in_(task_projects).label("can_read_tasks"),
                )
                .order_by(Project.id)
                .limit(limit)
            )
            .mappings()
            .all()
        )
        ids = [item["id"] for item in projects if item["can_read_tasks"]]
        stats = {}
        if ids:
            open_task = Task.status.not_in(FINISHED_STATUSES)
            rows = (
                db.execute(
                    select(
                        Task.project_id,
                        func.count(Task.id)
                        .filter(open_task, Task.assignee_id == user_id)
                        .label("my_open_count"),
                        func.count(Task.id)
                        .filter(open_task, Task.due_date < today)
                        .label("overdue_count"),
                        func.count(Task.id)
                        .filter(Task.status == "done")
                        .label("done_count"),
                        func.count(Task.id).label("total_count"),
                        func.min(Task.due_date)
                        .filter(open_task, Task.due_date >= today)
                        .label("next_due_date"),
                    )
                    .where(Task.project_id.in_(ids), Task.deleted_at.is_(None))
                    .group_by(Task.project_id)
                )
                .mappings()
                .all()
            )
            stats = {row["project_id"]: dict(row) for row in rows}
        empty = dict(
            my_open_count=0,
            overdue_count=0,
            done_count=0,
            total_count=0,
            next_due_date=None,
        )
        return total, [
            {
                "id": item["id"],
                "project_code": item["project_code"],
                "name": item["name"],
                "tasks": stats.get(item["id"], empty)
                if item["can_read_tasks"]
                else None,
            }
            for item in projects
        ]

    def qa_todo(
        self,
        db: Session,
        user_id: int,
        today: date,
        limit: int,
        *,
        guest: bool,
        kind: str | None = None,
        todo_within_days: int = 0,
    ) -> tuple[dict, dict, list[dict]]:
        """本人のToDo・Q&Aの件数と一覧を期限順で上限付き取得する。

        ToDoは担当で未完了・期限がtodo_within_days日後まで、Q&Aは回答者で
        回答待ちか質問者で確認待ち（Q-07）。閲覧権限のない案件は含めない。
        ゲストにはToDoと社内限定のQ&Aを件数にも含めない。kindは一覧だけを絞る。
        """
        last_due = today + timedelta(days=todo_within_days)
        todo_scope = self.todo_scope(user_id, guest=guest)
        editable_projects = self.permitted_projects(
            user_id, ("project:read", "todo:update")
        ).with_only_columns(Project.id)
        qa_scope = (*self.qa_scope(user_id, guest=guest), self.qa_mine(user_id))
        todo_counts = db.execute(
            select(
                func.count(Todo.id).label("todo_open"),
                func.count(Todo.id).filter(Todo.due_date <= last_due).label("todo_due"),
            ).where(*todo_scope)
        ).one()
        qa_counts = db.execute(
            select(
                func.count(QaItem.id)
                .filter(
                    QaItem.answerer_id == user_id,
                    QaItem.status == "awaiting_answer",
                )
                .label("answer"),
                func.count(QaItem.id)
                .filter(
                    QaItem.asker_id == user_id,
                    QaItem.status == "awaiting_confirmation",
                )
                .label("confirm"),
            ).where(*qa_scope)
        ).one()
        summary = dict(
            todo_open=todo_counts.todo_open,
            todo_due=todo_counts.todo_due,
            qa_awaiting_answer=qa_counts.answer,
            qa_awaiting_confirmation=qa_counts.confirm,
        )
        todos = select(
            literal("todo").label("kind"),
            Todo.id.label("id"),
            Todo.project_id.label("project_id"),
            null().label("code"),
            Todo.title.label("title"),
            literal("open").label("status"),
            Todo.due_date.label("due_date"),
            cast(null(), String).label("waiting_user_name"),
            Todo.version.label("version"),
            Todo.project_id.in_(editable_projects).label("can_update"),
        ).where(*todo_scope, Todo.due_date <= last_due)
        waiting_user = (
            select(User.name)
            .where(
                User.id
                == case(
                    (QaItem.status == "awaiting_answer", QaItem.asker_id),
                    else_=QaItem.answerer_id,
                )
            )
            .scalar_subquery()
        )
        qa = select(
            literal("qa").label("kind"),
            QaItem.id.label("id"),
            QaItem.project_id.label("project_id"),
            QaItem.qa_code.label("code"),
            QaItem.title.label("title"),
            QaItem.status.label("status"),
            QaItem.due_date.label("due_date"),
            waiting_user.label("waiting_user_name"),
            cast(null(), Integer).label("version"),
            false().label("can_update"),
        ).where(*qa_scope)
        work = union_all(todos, qa).subquery()
        buckets = due_buckets(db, work, work.c.due_date, today)
        rows = (
            db.execute(
                select(
                    work,
                    Project.name.label("project_name"),
                    Project.project_code,
                )
                .join(Project, Project.id == work.c.project_id)
                .where(*((work.c.kind == kind,) if kind else ()))
                .order_by(
                    work.c.due_date.asc().nulls_last(), work.c.kind.desc(), work.c.id
                )
                .limit(limit)
            )
            .mappings()
            .all()
        )
        items = [
            dict(
                row,
                is_overdue=row["due_date"] is not None and row["due_date"] < today,
            )
            for row in rows
        ]
        return summary, due_counts(buckets, today), items
