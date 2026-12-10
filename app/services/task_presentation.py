"""タスクレスポンスの表示補助データを収集するService。"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models.task import Task
from app.repositories.task_dependency import TaskDependencyRepository
from app.repositories.task_item import TaskRepository
from app.repositories.task_phase import TaskPhaseRepository
from app.repositories.task_requirement import RequirementTaskRelationRepository
from app.repositories.task_type import TaskTypeRepository


@dataclass(frozen=True)
class TaskPresentationData:
    """タスクレスポンス整形に必要な表示補助データ。"""

    requirements_by_task_id: dict[int, list[dict[str, Any]]]
    blocked_task_ids: set[int]
    phase_fields: dict[int, dict[str, Any]] = field(default_factory=dict)
    parents_by_task_id: dict[int, Task] = field(default_factory=dict)
    task_ids_with_children: set[int] = field(default_factory=set)
    type_names: dict[tuple[int, str], str] = field(default_factory=dict)


class TaskPresentationDataService:
    """タスクレスポンス用の表示補助データ取得を担当する。"""

    def __init__(
        self,
        *,
        task_repository: TaskRepository | None = None,
        relation_repository: RequirementTaskRelationRepository | None = None,
        dependency_repository: TaskDependencyRepository | None = None,
    ) -> None:
        """TaskPresentationDataServiceを初期化する。"""
        self.task_repository = task_repository or TaskRepository()
        self.relation_repository = (
            relation_repository or RequirementTaskRelationRepository()
        )
        self.dependency_repository = dependency_repository or TaskDependencyRepository()

    def get_task_presentation_data(
        self,
        db: Session,
        tasks: list[Task],
        *,
        child_counts: dict[int, int] | None = None,
        complete_project_task_set: bool = False,
        blocked_task_ids: set[int] | None = None,
    ) -> TaskPresentationData:
        """タスクレスポンス整形に必要な表示補助データを取得する。

        Args:
            db: DBセッション。
            tasks: レスポンスへ変換するタスク一覧。
            child_counts: 呼び出し元が取得済みの直接の子件数。
            complete_project_task_set: 単一案件の未削除タスクを全件取得済み。
            blocked_task_ids: 呼び出し元が依存一覧と一緒に取得済みのID。

        Returns:
            タスクレスポンス整形に必要な表示補助データ。
        """
        task_ids = [task.id for task in tasks]
        requirements_by_task_id = (
            self.relation_repository.list_requirement_summaries_by_task_ids(
                db,
                task_ids,
            )
        )
        if blocked_task_ids is None:
            blocked_task_ids = self.dependency_repository.blocked_task_ids(db, task_ids)
        parent_ids = sorted(
            {task.parent_task_id for task in tasks if task.parent_task_id is not None}
        )
        parents = {task.id: task for task in tasks}
        if not complete_project_task_set:
            parents.update(
                (parent.id, parent)
                for parent in self.task_repository.list_by_ids(
                    db,
                    [parent_id for parent_id in parent_ids if parent_id not in parents],
                )
            )
        if child_counts is not None:
            task_ids_with_children = set(child_counts)
        elif complete_project_task_set:
            task_ids_with_children = set(parent_ids).intersection(parents)
        else:
            task_ids_with_children = self.task_repository.list_ids_with_children(
                db, task_ids
            )
        return TaskPresentationData(
            type_names={
                (row.project_id, row.key): row.name
                for row in TaskTypeRepository().list(
                    db, sorted({task.project_id for task in tasks})
                )
            },
            task_ids_with_children=task_ids_with_children,
            phase_fields=TaskPhaseRepository().presentation(db, tasks),
            requirements_by_task_id=requirements_by_task_id,
            blocked_task_ids=blocked_task_ids,
            parents_by_task_id={
                task.id: parents[task.parent_task_id]
                for task in tasks
                if task.parent_task_id in parents
                and parents[task.parent_task_id].project_id == task.project_id
            },
        )

    def is_blocked(self, db: Session, task: Task) -> bool:
        """タスクが依存関係によりブロックされているか判定する。"""
        return task.id in self.dependency_repository.blocked_task_ids(db, [task.id])
