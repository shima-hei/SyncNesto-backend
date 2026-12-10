"""案件内だけに表示する予定と前提の保存。"""

from datetime import UTC, date, datetime
from typing import cast

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError, ForbiddenError
from app.db.demo_scope import lock_active_demo
from app.models.project_schedule import (
    ProjectCalendarEvent,
    ProjectScheduleAssumption,
    ProjectScheduleAssumptionTask,
)
from app.models.user import User, UserType
from app.repositories import project_schedule as repository
from app.schemas.project_schedule import (
    CalendarEventInput,
    CalendarEventRead,
    ScheduleAssumptionInput,
    ScheduleAssumptionRead,
    ScheduleAssumptionState,
    ScheduleSource,
)
from app.services.audit_log import AuditLogService
from app.services.authorization import AuthorizationService
from app.services.conflict import raise_if_version_conflict


def require_internal(user: User) -> None:
    if user.user_type != UserType.INTERNAL:
        raise ForbiddenError()


def read_calendar(db: Session, project_id: int, start: date | None, end: date | None):
    if start is not None and end is not None and start > end:
        raise BadRequestError("表示期間の開始日と終了日を確認してください。")
    return [
        CalendarEventRead.model_validate(row)
        for row in repository.list_calendar(db, project_id, start, end)
    ]


def save_calendar(
    db: Session,
    project_id: int,
    data: CalendarEventInput,
    user: User,
    *,
    item_id: int | None = None,
    version: int | None = None,
) -> CalendarEventRead:
    if db.info.get("demo_id") is not None:
        lock_active_demo(db)
    if item_id is None:
        row = ProjectCalendarEvent(
            project_id=project_id, **data.model_dump(exclude={"version"})
        )
        db.add(row)
    else:
        assert version is not None
        row = repository.lock_record(db, ProjectCalendarEvent, project_id, item_id)
        raise_if_version_conflict(
            current_version=row.version,
            requested_version=version,
            current=lambda: CalendarEventRead.model_validate(row).model_dump(
                mode="json"
            ),
        )
        row.event_date = data.event_date
        row.kind = data.kind
        row.title = data.title
        row.version += 1
    db.flush()
    result = CalendarEventRead.model_validate(row)
    _record(db, project_id, user.id, "calendar_event", row.id, row.version, "saved")
    db.commit()
    return result


def _allowed_sources(
    db: Session, project_id: int, user: User, sources: list[ScheduleSource]
):
    auth = AuthorizationService()
    tasks = {source.id for source in sources if source.kind == "task"}
    docs = {source.id for source in sources if source.kind == "document"}
    requirements = {source.id for source in sources if source.kind == "requirement"}
    return (
        repository.visible_task_ids(db, project_id, tasks),
        repository.visible_document_ids(db, project_id, docs)
        if docs
        and auth.has_project_permission(
            db, user=user, project_id=project_id, permission_code="document:read"
        )
        else set(),
        repository.visible_requirements(db, project_id, requirements)
        if requirements
        and auth.has_project_permission(
            db, user=user, project_id=project_id, permission_code="requirement:read"
        )
        else {},
    )


def _source(row: ProjectScheduleAssumption) -> ScheduleSource | None:
    if row.source_task_id:
        return ScheduleSource(kind="task", id=row.source_task_id)
    if row.source_document_id:
        return ScheduleSource(kind="document", id=row.source_document_id)
    if row.source_requirement_id:
        return ScheduleSource(kind="requirement", id=row.source_requirement_id)
    return None


def _assumption_reads(
    db: Session, project_id: int, user: User, rows: list[ProjectScheduleAssumption]
):
    sources = {row.id: _source(row) for row in rows}
    tasks, documents, requirements = _allowed_sources(
        db,
        project_id,
        user,
        [source for source in sources.values() if source is not None],
    )
    allowed = {"task": tasks, "document": documents, "requirement": requirements}
    links = repository.assumption_task_ids(db, project_id, list(sources))
    result = []
    for row in rows:
        source = sources[row.id]
        visible = source is not None and source.id in allowed[source.kind]
        result.append(
            ScheduleAssumptionRead(
                id=row.id,
                title=row.title,
                state=cast(ScheduleAssumptionState, row.state),
                needed_on=row.needed_on,
                contact=row.contact,
                version=row.version,
                task_ids=links.get(row.id, []),
                source=source if visible else None,
                source_unavailable=source is not None and not visible,
                source_document_id=requirements.get(source.id)
                if visible and source and source.kind == "requirement"
                else None,
            )
        )
    return result


def read_assumptions(db: Session, project_id: int, user: User):
    return _assumption_reads(
        db, project_id, user, repository.list_assumptions(db, project_id)
    )


def save_assumption(
    db: Session,
    project_id: int,
    data: ScheduleAssumptionInput,
    user: User,
    *,
    item_id: int | None = None,
    version: int | None = None,
) -> ScheduleAssumptionRead:
    if db.info.get("demo_id") is not None:
        lock_active_demo(db)
    ids = set(data.task_ids)
    if repository.visible_task_ids(db, project_id, ids) != ids:
        raise BadRequestError("影響先は案件内の有効なタスクを指定してください。")
    source = data.source
    if source is not None:
        tasks, documents, requirements = _allowed_sources(
            db, project_id, user, [source]
        )
        if (
            source.id
            not in {"task": tasks, "document": documents, "requirement": requirements}[
                source.kind
            ]
        ):
            raise BadRequestError(
                "出典は案件内で閲覧できる要件・文書・タスクを指定してください。"
            )
    if item_id is None:
        row = ProjectScheduleAssumption(project_id=project_id)
        db.add(row)
    else:
        assert version is not None
        row = repository.lock_record(db, ProjectScheduleAssumption, project_id, item_id)
        current = _assumption_reads(db, project_id, user, [row])[0]
        if current.source_unavailable:
            raise ForbiddenError()
        raise_if_version_conflict(
            current_version=row.version,
            requested_version=version,
            current=current.model_dump(mode="json"),
        )
        row.version += 1
    row.title, row.state, row.contact, row.needed_on = (
        data.title,
        data.state,
        data.contact,
        data.needed_on,
    )
    row.source_task_id = source.id if source and source.kind == "task" else None
    row.source_document_id = source.id if source and source.kind == "document" else None
    row.source_requirement_id = (
        source.id if source and source.kind == "requirement" else None
    )
    db.flush()
    db.execute(
        delete(ProjectScheduleAssumptionTask).where(
            ProjectScheduleAssumptionTask.assumption_id == row.id
        )
    )
    db.add_all(
        ProjectScheduleAssumptionTask(assumption_id=row.id, task_id=task_id)
        for task_id in sorted(ids)
    )
    db.flush()
    result = _assumption_reads(db, project_id, user, [row])[0]
    _record(
        db, project_id, user.id, "schedule_assumption", row.id, row.version, "saved"
    )
    db.commit()
    return result


def remove(
    db: Session,
    project_id: int,
    item_id: int,
    version: int,
    user: User,
    *,
    calendar: bool,
) -> None:
    if db.info.get("demo_id") is not None:
        lock_active_demo(db)
    if calendar:
        row = repository.lock_record(db, ProjectCalendarEvent, project_id, item_id)
        kind = "calendar_event"
    else:
        row = repository.lock_record(db, ProjectScheduleAssumption, project_id, item_id)
        kind = "schedule_assumption"
    raise_if_version_conflict(
        current_version=row.version,
        requested_version=version,
        current={"id": row.id, "version": row.version},
    )
    row.deleted_at = datetime.now(UTC)
    row.version += 1
    _record(db, project_id, user.id, kind, row.id, row.version, "removed")
    db.commit()


def _record(
    db: Session,
    project_id: int,
    actor_id: int,
    kind: str,
    item_id: int,
    version: int,
    action: str,
):
    AuditLogService().record(
        db,
        event_type=f"{kind}.{action}",
        actor_user_id=actor_id,
        project_id=project_id,
        resource_type=kind,
        resource_id=item_id,
        metadata={"version": version},
        commit=False,
    )
