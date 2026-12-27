"""タスク管理のビジネスロジックを提供するモジュール。"""

from datetime import date

from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    NotFoundError,
)
from app.models.task import (
    Milestone,
    Task,
    TaskDependency,
)
from app.repositories.project import ProjectRepository
from app.repositories.task_change_log import TaskChangeLogRepository
from app.repositories.task_comment import TaskCommentRepository
from app.repositories.task_dependency import TaskDependencyRepository
from app.repositories.task_item import GanttWorkbookTask, TaskRepository
from app.repositories.task_milestone import MilestoneRepository
from app.repositories.task_requirement import (
    RequirementTaskRelationRepository,
    TaskRequirementLookupRepository,
)
from app.schemas.task import (
    TaskBoardPreviewQuery,
)
from app.schemas.task_phase import PhaseScope
from app.services.audit_log import AuditLogService
from app.services.authorization import AuthorizationService
from app.services.task_phase import TaskPhaseService
from app.services.task_presentation import (
    TaskPresentationDataService,
)

TASK_STATUS_LABELS = {
    "backlog": "バックログ",
    "todo": "未着手",
    "in_progress": "作業中",
    "resolved": "対応済",
    "in_review": "レビュー中",
    "returned": "差し戻し",
    "done": "完了",
    "blocked": "ブロック中",
    "cancelled": "中止",
}


class TaskQueries:
    """タスク一覧・親子関係・ガントの照会とスコープ確認。"""

    def __init__(
        self,
        task_repository: TaskRepository | None = None,
        relation_repository: RequirementTaskRelationRepository | None = None,
        dependency_repository: TaskDependencyRepository | None = None,
        milestone_repository: MilestoneRepository | None = None,
        requirement_lookup_repository: TaskRequirementLookupRepository | None = None,
        project_repository: ProjectRepository | None = None,
        authorization_service: AuthorizationService | None = None,
        change_log_repository: TaskChangeLogRepository | None = None,
        comment_repository: TaskCommentRepository | None = None,
        audit_log_service: AuditLogService | None = None,
        presentation_data_service: TaskPresentationDataService | None = None,
    ) -> None:
        """TaskServiceを初期化する。"""
        self.task_repository = task_repository or TaskRepository()
        self.relation_repository = (
            relation_repository or RequirementTaskRelationRepository()
        )
        self.dependency_repository = dependency_repository or TaskDependencyRepository()
        self.milestone_repository = milestone_repository or MilestoneRepository()
        self.requirement_lookup_repository = (
            requirement_lookup_repository or TaskRequirementLookupRepository()
        )
        self.project_repository = project_repository or ProjectRepository()
        self.authorization_service = authorization_service or AuthorizationService()
        self.change_log_repository = change_log_repository or TaskChangeLogRepository()
        self.comment_repository = comment_repository or TaskCommentRepository()
        self.audit_log_service = audit_log_service or AuditLogService()
        self.presentation_data_service = (
            presentation_data_service
            or TaskPresentationDataService(
                task_repository=self.task_repository,
                relation_repository=self.relation_repository,
                dependency_repository=self.dependency_repository,
            )
        )

    def list_tasks(
        self,
        db: Session,
        *,
        project_id: int,
        page: int,
        page_size: int,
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
        sort: str | None = None,
        q: str | None = None,
    ) -> tuple[list[Task], int]:
        """プロジェクト内タスク一覧を取得する。"""
        self._validate_list_scope(
            db,
            project_id,
            requirement_id,
            parent_task_id,
            root_only,
            phase_scope,
            phase_id,
        )
        return self.task_repository.list_paginated(
            db,
            project_id=project_id,
            page=page,
            page_size=page_size,
            status=status,
            statuses=statuses,
            exclude_statuses=exclude_statuses,
            hierarchy=hierarchy,
            assignee_id=assignee_id,
            requirement_id=requirement_id,
            parent_task_id=parent_task_id,
            phase_scope=phase_scope,
            phase_id=phase_id,
            root_only=root_only,
            start_date_from=start_date_from,
            due_date_to=due_date_to,
            overdue=overdue,
            task_type=task_type,
            priority=priority,
            tag=tag,
            sort=sort,
            q=q,
        )

    def list_board_column_previews(
        self, db: Session, project_id: int, query: TaskBoardPreviewQuery
    ) -> dict[str, tuple[list[Task], int]]:
        """一覧と同じ案件境界を検証してボードの初回または追加ページを取得する。"""
        self._validate_list_scope(
            db,
            project_id,
            query.requirement_id,
            query.parent_task_id,
            query.root_only,
            query.phase_scope,
            query.phase_id,
        )
        statuses = [
            status
            for status in TASK_STATUS_LABELS
            if query.statuses is None or status in query.statuses
        ]
        filters = query.model_dump(exclude={"page", "fold_completed", "statuses"})
        if query.page > 1 and query.status is not None:
            if query.status not in statuses:
                return {}
            return {
                query.status: self.task_repository.list_paginated(
                    db, project_id=project_id, page=query.page, **filters
                )
            }
        return self.task_repository.list_board_column_previews(
            db,
            project_id=project_id,
            statuses=statuses,
            fold_completed=query.fold_completed,
            **filters,
        )

    def count_board_children(
        self, db: Session, project_id: int, tasks: list[Task]
    ) -> dict[int, int]:
        """ボードに表示する行の、同じ案件内の直接の子件数を返す。"""
        return self.task_repository.count_children_by_parent(
            db, project_id, [task.id for task in tasks]
        )

    def _validate_list_scope(
        self,
        db: Session,
        project_id: int,
        requirement_id: int | None,
        parent_task_id: int | None,
        root_only: bool | None,
        phase_scope: PhaseScope | None,
        phase_id: int | None,
    ) -> None:
        self._ensure_project_exists(db, project_id)
        if requirement_id is not None:
            self._ensure_requirement_in_project(db, project_id, requirement_id)
        if parent_task_id is not None and root_only:
            raise BadRequestError(error_messages.TASK_PARENT_FILTER_CONFLICT)
        if parent_task_id is not None:
            self._validate_parent_task(db, project_id, parent_task_id)
        if phase_id is not None:
            if phase_scope not in (None, "phase"):
                raise BadRequestError(error_messages.TASK_PHASE_FILTER_CONFLICT)
            TaskPhaseService().read(db, project_id, phase_id)

    def get_task(self, db: Session, task_id: int) -> Task:
        """タスクを取得する。"""
        task = self.task_repository.get_by_id(db, task_id)
        if task is None:
            raise NotFoundError(error_messages.TASK_NOT_FOUND)
        return task

    def list_task_tags(self, db: Session, project_id: int) -> list[str]:
        """プロジェクト内で利用済みのタスクタグ候補を取得する。"""
        self._ensure_project_exists(db, project_id)
        return self.task_repository.list_tags(db, project_id)

    def get_gantt(
        self,
        db: Session,
        *,
        project_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
        requirement_id: int | None = None,
        assignee_id: int | None = None,
    ) -> tuple[list[Task], list[TaskDependency], list[Milestone], set[int]]:
        """ガントチャート用データを取得する。"""
        self._ensure_project_exists(db, project_id)
        tasks = self.task_repository.list_for_gantt(
            db,
            project_id=project_id,
            start_date=start_date,
            end_date=end_date,
            requirement_id=requirement_id,
            assignee_id=assignee_id,
        )
        dependencies, blocked_task_ids = self.dependency_repository.list_for_gantt(
            db, project_id
        )
        milestones = self.milestone_repository.list_by_project(db, project_id)
        return tasks, dependencies, milestones, blocked_task_ids

    def get_gantt_workbook(
        self, db: Session, project_id: int, task_ids: set[int] | None
    ) -> tuple[list[GanttWorkbookTask], list[TaskDependency], list[Milestone]]:
        self._ensure_project_exists(db, project_id)
        tasks = self.task_repository.list_for_gantt_workbook(db, project_id, task_ids)
        if task_ids is not None and len(tasks) != len(task_ids):
            raise NotFoundError()
        dependencies, _ = self.dependency_repository.list_for_gantt(db, project_id)
        milestones = self.milestone_repository.list_by_project(db, project_id)
        return tasks, dependencies, milestones

    def _ensure_project_exists(self, db: Session, project_id: int) -> None:
        """プロジェクトが存在することを確認する。"""
        if self.project_repository.get_by_id(db, project_id) is None:
            raise NotFoundError(error_messages.PROJECT_NOT_FOUND)

    def _ensure_requirement_in_project(
        self,
        db: Session,
        project_id: int,
        requirement_id: int,
    ) -> None:
        """要件がプロジェクトに属することを確認する。"""
        requirement_project_id = self._get_requirement_project_id(db, requirement_id)
        if requirement_project_id != project_id:
            raise NotFoundError(error_messages.REQUIREMENT_NOT_FOUND)

    def _get_requirement_project_id(self, db: Session, requirement_id: int) -> int:
        """要件が属するプロジェクトIDを取得する。"""
        project_id = self.requirement_lookup_repository.get_requirement_project_id(
            db,
            requirement_id,
        )
        if project_id is None:
            raise NotFoundError(error_messages.REQUIREMENT_NOT_FOUND)
        return project_id

    def _validate_parent_task(
        self,
        db: Session,
        project_id: int,
        parent_task_id: int | None,
        task_id: int | None = None,
    ) -> None:
        """親タスクが同じプロジェクトに存在することを確認する。"""
        if parent_task_id is None:
            return
        if task_id is not None and parent_task_id == task_id:
            raise BadRequestError(error_messages.TASK_PARENT_SELF_REFERENCE)
        parent = self.task_repository.get_by_id(db, parent_task_id)
        if parent is None or parent.project_id != project_id:
            raise NotFoundError(error_messages.TASK_PARENT_NOT_FOUND)
        if task_id is not None and self._creates_parent_cycle(
            db,
            task_id=task_id,
            parent_task_id=parent_task_id,
        ):
            raise BadRequestError(error_messages.TASK_PARENT_CYCLE)

    def _creates_parent_cycle(
        self,
        db: Session,
        *,
        task_id: int,
        parent_task_id: int,
    ) -> bool:
        """親タスク変更により循環参照が発生するか判定する。

        Args:
            db: DBセッション。
            task_id: 更新対象タスクID。
            parent_task_id: 新しい親タスクID。

        Returns:
            循環参照が発生する場合はTrue。
        """
        current_parent_id: int | None = parent_task_id
        visited_task_ids: set[int] = set()
        while current_parent_id is not None:
            if current_parent_id == task_id:
                return True
            if current_parent_id in visited_task_ids:
                return True
            visited_task_ids.add(current_parent_id)
            parent = self.task_repository.get_by_id(db, current_parent_id)
            current_parent_id = parent.parent_task_id if parent is not None else None
        return False
