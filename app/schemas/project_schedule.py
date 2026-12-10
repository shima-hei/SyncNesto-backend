"""案件内の日程策定補助データの入出力。"""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.task import TaskPlanningUpdate

CalendarEventKind = Literal["regular", "meeting", "leave", "holiday"]
ScheduleAssumptionState = Literal["unconfirmed", "waiting", "resolved"]
ScheduleSourceKind = Literal["task", "document", "requirement"]
Version = Annotated[int, Field(ge=1)]
PositiveId = Annotated[int, Field(gt=0)]


class CalendarEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_date: date
    kind: CalendarEventKind
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ]


class CalendarEventUpdate(CalendarEventInput):
    version: Version


class CalendarEventRead(CalendarEventInput, from_attributes=True):
    id: PositiveId
    version: Version


class ScheduleSource(BaseModel):
    kind: ScheduleSourceKind
    id: PositiveId


class ScheduleAssumptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)
    ]
    needed_on: date | None = None
    contact: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] | None
    ) = None
    state: ScheduleAssumptionState
    task_ids: list[PositiveId] = Field(default_factory=list, max_length=100)
    source: ScheduleSource | None = None


class ScheduleAssumptionUpdate(ScheduleAssumptionInput):
    version: Version


class ScheduleAssumptionRead(ScheduleAssumptionInput):
    id: PositiveId
    version: Version
    source_unavailable: bool = False
    source_document_id: PositiveId | None = None


class GanttPlanningChange(TaskPlanningUpdate):
    task_id: PositiveId


class GanttPlanningConfirmation(BaseModel):
    expires_at: int
    confirmation_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class GanttPlanningBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[GanttPlanningChange] = Field(min_length=1, max_length=100)
    preview: GanttPlanningConfirmation | None = None

    @model_validator(mode="after")
    def require_distinct_tasks(self):
        if len({row.task_id for row in self.rows}) != len(self.rows):
            raise ValueError("同じタスクが複数行に含まれています。")
        return self


class GanttWorkbookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date
    end: date
    scope: Literal["visible", "all"]
    audience: Literal["internal", "external"]
    task_ids: list[PositiveId] = Field(default_factory=list, max_length=20000)
