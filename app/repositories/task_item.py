"""タスク管理Repositoryを定義するモジュール。"""

from datetime import UTC, date, datetime
from typing import Any, NamedTuple

from sqlalchemy import case, delete, func, or_, select, text, update
from sqlalchemy.orm import Session, aliased, load_only

from app.models.task import (
    RequirementTaskRelation,
    Task,
    TaskGanttOrder,
)
from app.models.task_phase import ProjectPhase
from app.schemas.task import (
    TaskCreate,
    TaskUpdate,
)
from app.schemas.task_phase import PhaseScope


class GanttWorkbookTask(NamedTuple):
    id: int
    parent_task_id: int | None
    task_code: str
    title: str
    start_date: date | None
    due_date: date | None
    status: str
    assignee_id: int | None
    estimated_minutes: int | None
    planned_minutes: int | None
    actual_minutes: int | None
    remaining_minutes: int | None
    version: int
    phase_name: str | None


class TaskRepository:
    """Taskテーブルへのデータアクセス処理を提供する。"""

    @staticmethod
    def _has_children():
        """一覧条件に依存せず、同Projectの未削除の子を判定する。"""
        child = aliased(Task)
        return (
            select(child.id)
            .where(
                child.parent_task_id == Task.id,
                child.project_id == Task.project_id,
                child.deleted_at.is_(None),
            )
            .exists()
        )

    def list_ids_with_children(self, db: Session, task_ids: list[int]) -> set[int]:
        """表示対象の子の有無を一括取得する。"""
        if not task_ids:
            return set()
        return set(
            db.scalars(
                select(Task.id).where(
                    Task.id.in_(task_ids),
                    Task.deleted_at.is_(None),
                    self._has_children(),
                )
            ).all()
        )

    def count_children_by_parent(
        self, db: Session, project_id: int, task_ids: list[int]
    ) -> dict[int, int]:
        """ボードに表示するタスクの直接の子を、同じ案件内で集計する。"""
        if not task_ids:
            return {}
        rows = db.execute(
            select(Task.parent_task_id, func.count())
            .where(
                Task.project_id == project_id,
                Task.parent_task_id.in_(task_ids),
                Task.deleted_at.is_(None),
            )
            .group_by(Task.parent_task_id)
        )
        return {parent_id: count for parent_id, count in rows if parent_id is not None}

    def create(
        self,
        db: Session,
        *,
        project_id: int,
        task_in: TaskCreate,
        actor_id: int | None,
        commit: bool = True,
    ) -> Task:
        """タスクを作成する。"""
        if task_in.task_code is None:
            raise ValueError("task_code is required")
        task = Task(
            project_id=project_id,
            parent_task_id=task_in.parent_task_id,
            task_code=task_in.task_code,
            title=task_in.title,
            description=task_in.description,
            task_type=task_in.task_type,
            status=task_in.status,
            priority=task_in.priority,
            assignee_id=task_in.assignee_id,
            reporter_id=task_in.reporter_id,
            start_date=task_in.start_date,
            due_date=task_in.due_date,
            actual_start_date=task_in.actual_start_date,
            actual_end_date=task_in.actual_end_date,
            progress_percent=task_in.progress_percent,
            estimated_minutes=task_in.estimated_minutes,
            actual_minutes=task_in.actual_minutes,
            estimated_basis=task_in.estimated_basis,
            actual_basis=task_in.actual_basis,
            phase_scope=task_in.phase_assignment.kind
            if task_in.phase_assignment
            else "unclassified",
            phase_id=task_in.phase_assignment.phase_id
            if task_in.phase_assignment
            else None,
            sort_order=task_in.sort_order,
            tags=task_in.tags,
            created_by=actor_id,
            updated_by=actor_id,
        )
        db.add(task)
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(task)
        return task

    def get_by_id(
        self, db: Session, task_id: int, *, for_update: bool = False
    ) -> Task | None:
        """idに一致する未削除タスクを取得する。"""
        query = select(Task).where(Task.id == task_id, Task.deleted_at.is_(None))
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return db.scalar(query)

    def list_by_ids(self, db: Session, task_ids: list[int]) -> list[Task]:
        """id一覧に一致する未削除タスクを取得する。

        Args:
            db: DBセッション。
            task_ids: 取得対象のタスクID一覧。

        Returns:
            未削除タスク一覧。
        """
        if not task_ids:
            return []
        return (
            db.query(Task)
            .filter(Task.id.in_(task_ids), Task.deleted_at.is_(None))
            .all()
        )

    def lock_project_tasks(
        self, db: Session, project_id: int, task_ids: list[int]
    ) -> list[Task]:
        """案件内の未削除タスクをID順でロックする。"""
        return list(
            db.scalars(
                select(Task)
                .where(
                    Task.project_id == project_id,
                    Task.id.in_(task_ids),
                    Task.deleted_at.is_(None),
                )
                .order_by(Task.id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        )

    def lock_board_destination(
        self, db: Session, project_id: int, task_id: int, status: str
    ) -> list[Task]:
        """既存カードがない列への同時移動も順序づけ、ID順で行をロックする。"""
        db.execute(
            text("SELECT pg_advisory_xact_lock(1398362938, :project_id)"),
            {"project_id": project_id},
        )
        return list(
            db.scalars(
                select(Task)
                .where(
                    Task.project_id == project_id,
                    or_(Task.id == task_id, Task.status == status),
                    Task.deleted_at.is_(None),
                )
                .options(
                    load_only(
                        Task.status, Task.sort_order, Task.version, Task.updated_at
                    )
                )
                .order_by(Task.id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        )

    def rebase_board_ranks(self, db: Session, ranks: list[tuple[Task, int]]) -> None:
        """順序用の値を詰め直し、補正だけで編集日時を変えない。"""
        changes = [
            {
                "id": task.id,
                "sort_order": rank,
                "version": task.version + 1,
                "updated_at": task.updated_at,
            }
            for task, rank in ranks
            if task.sort_order != rank
        ]
        if changes:
            db.execute(update(Task), changes)

    def get_by_project_code(
        self,
        db: Session,
        *,
        project_id: int,
        task_code: str,
    ) -> Task | None:
        """project_idとtask_codeに一致する未削除タスクを取得する。"""
        return (
            db.query(Task)
            .filter(
                Task.project_id == project_id,
                Task.task_code == task_code,
                Task.deleted_at.is_(None),
            )
            .first()
        )

    def get_next_auto_task_number(
        self, db: Session, project_id: int, prefix: str
    ) -> int:
        """案件内の自動採番を直列化し、接頭辞ごとに次の番号を取得する。"""
        db.execute(
            text("SELECT pg_advisory_xact_lock(1398362937, :project_id)"),
            {"project_id": project_id},
        )
        # 旧形式のゼロ埋めと、論理削除済みのコードも連番に含める。
        maximum = db.execute(
            text(
                """
                SELECT COALESCE(
                    MAX(CAST(substring(task_code from :pattern) AS NUMERIC)),
                    0
                )
                FROM tasks
                WHERE project_id = :project_id
                """
            ),
            {"project_id": project_id, "pattern": f"^{prefix}-([0-9]+)$"},
        ).scalar_one()
        return int(maximum) + 1

    def filtered_query(
        self,
        db: Session,
        *,
        project_id: int,
        status: str | None = None,
        statuses: list[str] | None = None,
        exclude_statuses: list[str] | None = None,
        hierarchy: str | None = None,
        assignee_id: int | None = None,
        requirement_id: int | None = None,
        parent_task_id: int | None = None,
        phase_scope: PhaseScope | None = None,
        phase_id: int | None = None,
        root_only: bool | None = None,
        start_date_from: date | None = None,
        due_date_to: date | None = None,
        overdue: bool | None = None,
        task_type: str | None = None,
        priority: str | None = None,
        tag: str | None = None,
        q: str | None = None,
    ):
        """プロジェクト内タスク一覧をページング付きで取得する。"""
        query = db.query(Task).filter(
            Task.project_id == project_id,
            Task.deleted_at.is_(None),
        )
        if requirement_id is not None:
            query = query.join(
                RequirementTaskRelation,
                RequirementTaskRelation.task_id == Task.id,
            ).filter(RequirementTaskRelation.requirement_id == requirement_id)
        if parent_task_id is not None:
            query = query.filter(Task.parent_task_id == parent_task_id)
        if phase_scope is not None:
            query = query.filter(Task.phase_scope == phase_scope)
        if phase_id is not None:
            query = query.filter(Task.phase_id == phase_id)
        if root_only:
            query = query.filter(Task.parent_task_id.is_(None))
        if status is not None:
            query = query.filter(Task.status == status)
        if statuses is not None:
            query = query.filter(Task.status.in_(statuses))
        if exclude_statuses:
            query = query.filter(Task.status.notin_(exclude_statuses))
        if hierarchy in {"parent", "root_parent", "middle_parent"}:
            query = query.filter(self._has_children())
        elif hierarchy in {"leaf", "standalone"}:
            query = query.filter(~self._has_children())
        if hierarchy in {"root_parent", "standalone"}:
            query = query.filter(Task.parent_task_id.is_(None))
        elif hierarchy in {"middle_parent", "leaf"}:
            query = query.filter(Task.parent_task_id.is_not(None))
        if task_type is not None:
            query = query.filter(Task.task_type == task_type)
        if priority is not None:
            query = query.filter(Task.priority == priority)
        if assignee_id is not None:
            query = query.filter(Task.assignee_id == assignee_id)
        if tag is not None:
            query = query.filter(Task.tags.contains([tag]))
        if start_date_from is not None:
            query = query.filter(Task.start_date >= start_date_from)
        if due_date_to is not None:
            query = query.filter(Task.due_date <= due_date_to)
        if overdue is not None:
            today = date.today()
            overdue_filter = (
                Task.due_date < today,
                Task.status.notin_(["done", "cancelled"]),
            )
            query = (
                query.filter(*overdue_filter)
                if overdue
                else query.filter(
                    or_(Task.due_date >= today, Task.status.in_(["done", "cancelled"]))
                )
            )
        if q:
            like_pattern = f"%{q}%"
            query = query.filter(
                or_(
                    Task.task_code.ilike(like_pattern),
                    Task.title.ilike(like_pattern),
                    Task.description.ilike(like_pattern),
                )
            )
        return query

    def list_paginated(
        self,
        db: Session,
        *,
        project_id: int,
        page: int,
        page_size: int,
        sort: str | None = None,
        **filters: Any,
    ) -> tuple[list[Task], int]:
        """既存条件とページ契約を保持する。"""
        query = self.filtered_query(db, project_id=project_id, **filters)
        total = query.count()
        return query.order_by(*self._build_order_by(sort)).offset(
            (page - 1) * page_size
        ).limit(page_size).all(), total

    def _build_order_by(self, sort: str | None) -> list[Any]:
        """タスク一覧のソート条件を作成する。

        Args:
            sort: ソート指定。

        Returns:
            SQLAlchemyのorder_byに渡す条件一覧。
        """
        sort_map: dict[str, list[Any]] = {
            "updated_desc": [Task.updated_at.desc(), Task.id.desc()],
            "updated_asc": [Task.updated_at.asc(), Task.id.asc()],
            "code_asc": [Task.task_code.asc(), Task.id.asc()],
            "code_desc": [Task.task_code.desc(), Task.id.desc()],
            "due_date_asc": [Task.due_date.asc().nullslast(), Task.id.asc()],
            "due_date_desc": [Task.due_date.desc().nullslast(), Task.id.desc()],
            "progress_desc": [Task.progress_percent.desc(), Task.id.desc()],
        }
        return sort_map.get(sort or "", [Task.sort_order.asc(), Task.id.asc()])

    def list_board_column_previews(
        self,
        db: Session,
        *,
        project_id: int,
        page_size: int,
        fold_completed: bool,
        sort: str | None,
        **filters: Any,
    ) -> dict[str, tuple[list[Task], int]]:
        """一覧と同じ条件・順序で、状態別件数と先頭ページを取得する。"""
        folded = ("done", "cancelled") if fold_completed else ()
        ranked = (
            self.filtered_query(db, project_id=project_id, **filters)
            .with_entities(
                Task.id,
                Task.status,
                func.count().over(partition_by=Task.status).label("total"),
                func.row_number()
                .over(partition_by=Task.status, order_by=self._build_order_by(sort))
                .label("position"),
            )
            .subquery()
        )
        # 折りたたんだ列では件数を受け取るための先頭行だけをSQLで取得する。
        limit = (
            case((ranked.c.status.in_(folded), 1), else_=page_size)
            if folded
            else page_size
        )
        rows = db.execute(
            select(Task, ranked.c.total)
            .join(ranked, ranked.c.id == Task.id)
            .where(ranked.c.position <= limit)
            .order_by(ranked.c.status, ranked.c.position)
        )
        columns: dict[str, tuple[list[Task], int]] = {}
        for task, total in rows:
            items, _ = columns.setdefault(task.status, ([], total))
            if task.status not in folded:
                items.append(task)
        return columns

    def list_tags(self, db: Session, project_id: int) -> list[str]:
        """プロジェクト内の未削除タスクで使われているタグを取得する。"""
        rows = db.execute(
            text(
                """
                SELECT DISTINCT tag
                FROM tasks, jsonb_array_elements_text(tasks.tags) AS task_tag(tag)
                WHERE tasks.project_id = :project_id
                  AND tasks.deleted_at IS NULL
                  AND tag <> ''
                ORDER BY tag ASC
                """
            ),
            {"project_id": project_id},
        )
        return [row[0] for row in rows]

    def list_for_gantt(
        self,
        db: Session,
        *,
        project_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
        requirement_id: int | None = None,
        assignee_id: int | None = None,
    ) -> list[Task]:
        """ガントチャート用タスク一覧を取得する。"""
        query = db.query(Task).filter(
            Task.project_id == project_id,
            Task.deleted_at.is_(None),
        )
        if requirement_id is not None:
            query = query.join(
                RequirementTaskRelation,
                RequirementTaskRelation.task_id == Task.id,
            ).filter(RequirementTaskRelation.requirement_id == requirement_id)
        if assignee_id is not None:
            query = query.filter(Task.assignee_id == assignee_id)
        if start_date is not None:
            query = query.filter(
                or_(Task.due_date.is_(None), Task.due_date >= start_date)
            )
        if end_date is not None:
            query = query.filter(
                or_(Task.start_date.is_(None), Task.start_date <= end_date)
            )
        return (
            query.outerjoin(TaskGanttOrder, TaskGanttOrder.task_id == Task.id)
            .order_by(*self._gantt_order_by())
            .all()
        )

    def list_for_gantt_workbook(
        self, db: Session, project_id: int, task_ids: set[int] | None
    ) -> list[GanttWorkbookTask]:
        """社内帳票で使う確定値と工程名をガントと同じ順で読む。"""
        query = (
            select(
                Task.id,
                Task.parent_task_id,
                Task.task_code,
                Task.title,
                Task.start_date,
                Task.due_date,
                Task.status,
                Task.assignee_id,
                Task.estimated_minutes,
                Task.planned_minutes,
                Task.actual_minutes,
                Task.remaining_minutes,
                Task.version,
                ProjectPhase.name,
            )
            .select_from(Task)
            .outerjoin(TaskGanttOrder, TaskGanttOrder.task_id == Task.id)
            .outerjoin(
                ProjectPhase,
                (ProjectPhase.project_id == Task.project_id)
                & (ProjectPhase.id == Task.phase_id),
            )
            .where(Task.project_id == project_id, Task.deleted_at.is_(None))
            .order_by(*self._gantt_order_by())
        )
        if task_ids is not None:
            query = query.where(Task.id.in_(task_ids))
        return [GanttWorkbookTask(*row) for row in db.execute(query).tuples()]

    @staticmethod
    def _gantt_order_by():
        return (
            TaskGanttOrder.sort_order.asc().nulls_last(),
            Task.start_date,
            Task.due_date,
            Task.id,
        )

    def gantt_siblings(self, db: Session, task: Task) -> list[int]:
        """未表示のタスクも含めて、同じ階層の並びと所属を固定する。"""
        return list(
            db.scalars(
                select(Task.id)
                .outerjoin(TaskGanttOrder, TaskGanttOrder.task_id == Task.id)
                .where(
                    Task.project_id == task.project_id,
                    Task.phase_scope == task.phase_scope,
                    Task.phase_id == task.phase_id,
                    Task.parent_task_id == task.parent_task_id,
                    Task.deleted_at.is_(None),
                )
                .order_by(*self._gantt_order_by())
                .with_for_update(of=Task)
            )
        )

    def save_gantt_order(self, db: Session, task_ids: list[int]) -> None:
        existing = {
            row.task_id: row
            for row in db.scalars(
                select(TaskGanttOrder).where(TaskGanttOrder.task_id.in_(task_ids))
            )
        }
        for index, task_id in enumerate(task_ids):
            row = existing.get(task_id)
            if row is None:
                db.add(TaskGanttOrder(task_id=task_id, sort_order=index))
            elif row.sort_order != index:
                row.sort_order = index

    def update(
        self,
        db: Session,
        *,
        task: Task,
        task_in: TaskUpdate,
        actor_id: int | None,
        commit: bool = True,
        defer_flush: bool = False,
    ) -> Task:
        """タスクを更新する。"""
        scope = (task.phase_scope, task.phase_id, task.parent_task_id)
        for field in [
            "parent_task_id",
            "task_code",
            "title",
            "description",
            "task_type",
            "status",
            "priority",
            "assignee_id",
            "reporter_id",
            "start_date",
            "due_date",
            "actual_start_date",
            "actual_end_date",
            "progress_percent",
            "estimated_minutes",
            "actual_minutes",
            "planned_minutes",
            "remaining_minutes",
            "estimated_basis",
            "actual_basis",
            "sort_order",
            "tags",
        ]:
            if field in task_in.model_fields_set:
                setattr(task, field, getattr(task_in, field))
        if "phase_assignment" in task_in.model_fields_set:
            task.phase_scope = (
                task_in.phase_assignment.kind
                if task_in.phase_assignment
                else "unclassified"
            )
            task.phase_id = (
                task_in.phase_assignment.phase_id if task_in.phase_assignment else None
            )
        task.updated_by = actor_id
        task.version += 1
        if scope != (task.phase_scope, task.phase_id, task.parent_task_id):
            db.flush([task])
            db.execute(delete(TaskGanttOrder).where(TaskGanttOrder.task_id == task.id))
        if commit:
            db.commit()
        elif not defer_flush:
            db.flush()
        if commit or not defer_flush:
            db.refresh(task)
        return task

    def refresh_planning_batch(self, db: Session, task_ids: list[int]) -> None:
        """一括flush後、更新日時を含む保存結果を一度のSELECTで反映する。"""
        db.scalars(
            select(Task)
            .where(Task.id.in_(task_ids))
            .execution_options(populate_existing=True)
        ).all()

    def move(
        self,
        db: Session,
        *,
        task: Task,
        status: str,
        sort_order: int,
        actor_id: int | None,
    ) -> Task:
        """タスクのボード上の位置を更新する。"""
        task.status = status
        task.sort_order = sort_order
        task.updated_by = actor_id
        task.version += 1
        return task

    def soft_delete(self, db: Session, *, task: Task, actor_id: int | None) -> Task:
        """タスクを論理削除する。"""
        task.deleted_at = datetime.now(UTC)
        task.updated_by = actor_id
        task.version += 1
        db.commit()
        db.refresh(task)
        return task
