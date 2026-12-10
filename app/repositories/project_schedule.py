"""案件カレンダーと日程の前提の検索。"""

from datetime import date
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.document import ProjectDocument
from app.models.project_schedule import (
    ProjectCalendarEvent,
    ProjectScheduleAssumption,
    ProjectScheduleAssumptionTask,
)
from app.models.requirement import Requirement, RequirementDocument
from app.models.task import Task

ScheduleRecord = TypeVar(
    "ScheduleRecord", ProjectCalendarEvent, ProjectScheduleAssumption
)


def lock_record(
    db: Session, model: type[ScheduleRecord], project_id: int, item_id: int
) -> ScheduleRecord:
    row = db.scalar(
        select(model)
        .where(
            model.project_id == project_id,
            model.id == item_id,
            model.deleted_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFoundError()
    return row


def list_calendar(db: Session, project_id: int, start: date | None, end: date | None):
    query = select(ProjectCalendarEvent).where(
        ProjectCalendarEvent.project_id == project_id,
        ProjectCalendarEvent.deleted_at.is_(None),
    )
    if start is not None:
        query = query.where(ProjectCalendarEvent.event_date >= start)
    if end is not None:
        query = query.where(ProjectCalendarEvent.event_date <= end)
    return list(
        db.scalars(
            query.order_by(ProjectCalendarEvent.event_date, ProjectCalendarEvent.id)
        )
    )


def list_assumptions(db: Session, project_id: int):
    return list(
        db.scalars(
            select(ProjectScheduleAssumption)
            .where(
                ProjectScheduleAssumption.project_id == project_id,
                ProjectScheduleAssumption.deleted_at.is_(None),
            )
            .order_by(
                ProjectScheduleAssumption.needed_on.asc().nulls_last(),
                ProjectScheduleAssumption.id,
            )
        )
    )


def assumption_task_ids(
    db: Session, project_id: int, ids: list[int]
) -> dict[int, list[int]]:
    if not ids:
        return {}
    grouped: dict[int, list[int]] = {}
    for assumption_id, task_id in db.execute(
        select(ProjectScheduleAssumptionTask.assumption_id, Task.id)
        .join(Task, Task.id == ProjectScheduleAssumptionTask.task_id)
        .where(
            ProjectScheduleAssumptionTask.assumption_id.in_(ids),
            Task.project_id == project_id,
            Task.deleted_at.is_(None),
        )
        .order_by(Task.id)
    ):
        grouped.setdefault(assumption_id, []).append(task_id)
    return grouped


def visible_task_ids(db: Session, project_id: int, ids: set[int]) -> set[int]:
    if not ids:
        return set()
    return set(
        db.scalars(
            select(Task.id).where(
                Task.project_id == project_id,
                Task.deleted_at.is_(None),
                Task.id.in_(ids),
            )
        )
    )


def visible_document_ids(db: Session, project_id: int, ids: set[int]) -> set[int]:
    if not ids:
        return set()
    return set(
        db.scalars(
            select(ProjectDocument.id).where(
                ProjectDocument.project_id == project_id,
                ProjectDocument.id.in_(ids),
                ProjectDocument.deleted_at.is_(None),
            )
        )
    )


def visible_requirements(db: Session, project_id: int, ids: set[int]) -> dict[int, int]:
    if not ids:
        return {}
    return {
        requirement_id: document_id
        for requirement_id, document_id in db.execute(
            select(Requirement.id, Requirement.document_id)
            .join(
                RequirementDocument, RequirementDocument.id == Requirement.document_id
            )
            .where(
                RequirementDocument.project_id == project_id,
                RequirementDocument.deleted_at.is_(None),
                Requirement.deleted_at.is_(None),
                Requirement.id.in_(ids),
            )
        )
    }
