"""ガントから扱う案件内の予定と前提。"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth import require_project_permission
from app.db.session import get_db
from app.models.user import User
from app.routers.tasks_shared import (
    task_presentation_data_service,
    task_presenter,
    task_service,
)
from app.schemas.project_schedule import (
    CalendarEventInput,
    CalendarEventRead,
    CalendarEventUpdate,
    GanttPlanningBatch,
    GanttPlanningConfirmation,
    GanttWorkbookRequest,
    ScheduleAssumptionInput,
    ScheduleAssumptionRead,
    ScheduleAssumptionUpdate,
)
from app.schemas.task import TaskRead
from app.services import project_schedule as service
from app.services.gantt_planning import preview_gantt_planning, update_gantt_planning
from app.services.gantt_workbook import generate_gantt_workbook

router = APIRouter(prefix="/projects/{project_id}/gantt", tags=["project-schedule"])
Reader = Annotated[User, Depends(require_project_permission("task:read"))]
Writer = Annotated[User, Depends(require_project_permission("task:update"))]
Database = Annotated[Session, Depends(get_db)]
Version = Annotated[int, Query(ge=1)]


@router.post("/export", response_class=Response, include_in_schema=False)
def export_workbook(
    project_id: int, data: GanttWorkbookRequest, user: Reader, db: Database
):
    return Response(
        generate_gantt_workbook(db, project_id, data, user),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": "attachment; filename=gantt.xlsx",
            "Cache-Control": "private, no-store",
        },
    )


@router.patch("/planning", response_model=list[TaskRead])
def update_planning_batch(
    project_id: int, data: GanttPlanningBatch, user: Writer, db: Database
):
    tasks = update_gantt_planning(db, project_id, data, user.id, task_service)
    response = task_presenter.build_task_responses(
        tasks,
        presentation_data=task_presentation_data_service.get_task_presentation_data(
            db, tasks
        ),
    )
    db.commit()
    return response


@router.post("/planning-preview", response_model=GanttPlanningConfirmation)
def preview_planning_batch(
    project_id: int, data: GanttPlanningBatch, user: Writer, db: Database
):
    return preview_gantt_planning(db, project_id, data, user.id, task_service)


@router.get("/events", response_model=list[CalendarEventRead])
def list_events(
    project_id: int,
    user: Reader,
    db: Database,
    start: date | None = None,
    end: date | None = None,
):
    service.require_internal(user)
    return service.read_calendar(db, project_id, start, end)


@router.post("/events", response_model=CalendarEventRead, status_code=201)
def create_event(project_id: int, data: CalendarEventInput, user: Writer, db: Database):
    service.require_internal(user)
    return service.save_calendar(db, project_id, data, user)


@router.put("/events/{event_id}", response_model=CalendarEventRead)
def update_event(
    project_id: int,
    event_id: int,
    data: CalendarEventUpdate,
    user: Writer,
    db: Database,
):
    service.require_internal(user)
    return service.save_calendar(
        db, project_id, data, user, item_id=event_id, version=data.version
    )


@router.delete("/events/{event_id}", status_code=204)
def delete_event(
    project_id: int, event_id: int, version: Version, user: Writer, db: Database
):
    service.require_internal(user)
    service.remove(db, project_id, event_id, version, user, calendar=True)


@router.get("/assumptions", response_model=list[ScheduleAssumptionRead])
def list_assumptions(project_id: int, user: Reader, db: Database):
    service.require_internal(user)
    return service.read_assumptions(db, project_id, user)


@router.post("/assumptions", response_model=ScheduleAssumptionRead, status_code=201)
def create_assumption(
    project_id: int, data: ScheduleAssumptionInput, user: Writer, db: Database
):
    service.require_internal(user)
    return service.save_assumption(db, project_id, data, user)


@router.put("/assumptions/{assumption_id}", response_model=ScheduleAssumptionRead)
def update_assumption(
    project_id: int,
    assumption_id: int,
    data: ScheduleAssumptionUpdate,
    user: Writer,
    db: Database,
):
    service.require_internal(user)
    return service.save_assumption(
        db, project_id, data, user, item_id=assumption_id, version=data.version
    )


@router.delete("/assumptions/{assumption_id}", status_code=204)
def delete_assumption(
    project_id: int, assumption_id: int, version: Version, user: Writer, db: Database
):
    service.require_internal(user)
    service.remove(db, project_id, assumption_id, version, user, calendar=False)
