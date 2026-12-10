"""日程・担当・工数の版付き一括更新。"""

import hmac
import json
from time import time

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    VersionConflictError,
)
from app.db.demo_scope import lock_active_demo
from app.models.task import Task
from app.repositories.task_estimate import append_legacy_estimate
from app.schemas.project_schedule import GanttPlanningBatch, GanttPlanningConfirmation
from app.schemas.task import TaskUpdate
from app.services.task import TaskService

PREVIEW_SECONDS = 15 * 60


def _confirmation(
    db: Session,
    batch: GanttPlanningBatch,
    project_id: int,
    actor_id: int,
    expires_at: int,
) -> str:
    key = hmac.digest(
        settings.secret_key.encode(), b"syncnesto:gantt:planning-preview:v1", "sha256"
    )
    message = json.dumps(
        [
            db.info.get("demo_id"),
            project_id,
            actor_id,
            expires_at,
            [row.model_dump(mode="json", exclude_unset=True) for row in batch.rows],
        ],
        sort_keys=True,
        default=str,
    ).encode()
    return hmac.digest(key, message, "sha256").hex()


def _ensure_tasks(project_id: int, updates, tasks: list[Task]) -> None:
    if len(tasks) != len(updates) or any(
        task.project_id != project_id for task in tasks
    ):
        raise NotFoundError()
    conflicts = [task.id for task in tasks if task.version != updates[task.id].version]
    if conflicts:
        raise VersionConflictError(current={"task_ids": conflicts})


def preview_gantt_planning(
    db: Session,
    project_id: int,
    batch: GanttPlanningBatch,
    actor_id: int,
    task_service: TaskService,
) -> GanttPlanningConfirmation:
    updates = {row.task_id: row for row in batch.rows}
    tasks = task_service.task_repository.list_by_ids(db, list(updates))
    _ensure_tasks(project_id, updates, tasks)
    for task in tasks:
        update = TaskUpdate.model_validate(
            updates[task.id].model_dump(exclude={"task_id"}, exclude_unset=True)
        )
        task_service.validate_task_planning_change(db, task, update)
    expires_at = int(time()) + PREVIEW_SECONDS
    return GanttPlanningConfirmation(
        expires_at=expires_at,
        confirmation_hash=_confirmation(db, batch, project_id, actor_id, expires_at),
    )


def update_gantt_planning(
    db: Session,
    project_id: int,
    batch: GanttPlanningBatch,
    actor_id: int,
    task_service: TaskService,
) -> list[Task]:
    """全行の版を確認し、確定は呼び出し元に委ねる。"""
    preview = batch.preview
    now = int(time())
    if preview is None or not now <= preview.expires_at <= now + PREVIEW_SECONDS:
        raise ConflictError("日程の確認が有効期限を過ぎました。再度確認してください。")
    if not hmac.compare_digest(
        preview.confirmation_hash,
        _confirmation(db, batch, project_id, actor_id, preview.expires_at),
    ):
        raise BadRequestError("確認した内容と保存する変更が一致しません。")
    if db.info.get("demo_id") is not None:
        lock_active_demo(db)
    updates = {row.task_id: row for row in batch.rows}
    tasks = task_service.task_repository.lock_project_tasks(
        db, project_id, list(updates)
    )
    _ensure_tasks(project_id, updates, tasks)

    for task in tasks:
        update = TaskUpdate.model_validate(
            updates[task.id].model_dump(exclude={"task_id"}, exclude_unset=True)
        )
        estimated = task.estimated_minutes
        task_service.update_locked_task(
            db, task, update, actor_id, planning_only=True, defer_flush=True
        )
        if task.estimated_minutes != estimated:
            append_legacy_estimate(db, task, actor_id, update.change_reason)
    # 所属検証、タスク変更、履歴、監査を同じflushとトランザクションで確定する。
    db.flush()
    task_service.task_repository.refresh_planning_batch(db, list(updates))
    return tasks
