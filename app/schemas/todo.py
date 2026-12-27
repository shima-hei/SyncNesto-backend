"""ToDo APIの入出力。"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.qa import QaUserRead

TodoState = Literal["all", "open", "done"]
TodoAssigneeFilter = Literal["all", "me"]
TodoRelationType = Literal["related", "from_qa", "promoted_task"]
TodoLinkKind = Literal[
    "specification",
    "requirement_document",
    "requirement",
    "task",
    "test_design",
    "test_item",
    "test_case",
    "document",
    "qa_item",
]


def _strip_required(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("Enter a value")
    return value


class TodoLinkTarget(BaseModel):
    """関連先。Q&Aは qa_item、それ以外はスマートリンクと同じ形式。"""

    kind: TodoLinkKind
    id: str = Field(min_length=1, max_length=36)
    container_id: int | None = Field(default=None, gt=0, le=2147483647)


class TodoCreate(BaseModel):
    """1行で追加する。担当の省略時は自分、期限なし。"""

    title: str = Field(min_length=1, max_length=255)
    assignee_id: int | None = None
    due_date: date | None = None
    note: str | None = Field(default=None, max_length=5000)
    link: TodoLinkTarget | None = None

    _title = field_validator("title")(_strip_required)


class TodoUpdate(BaseModel):
    """行の上での編集と完了の切り替え。"""

    version: int
    title: str | None = Field(default=None, min_length=1, max_length=255)
    assignee_id: int | None = None
    due_date: date | None = None
    note: str | None = Field(default=None, max_length=5000)
    is_done: bool | None = None

    @field_validator("title")
    @classmethod
    def strip_title(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value)


class TodoLinkRead(BaseModel):
    """関連の種別とID。表示名は画面で解決する。"""

    kind: str
    id: str
    container_id: int | None
    relation_type: TodoRelationType


class TodoRead(BaseModel):
    """ToDoの1行。"""

    id: int
    project_id: int
    title: str
    assignee: QaUserRead | None
    due_date: date | None
    is_overdue: bool
    note: str | None
    is_done: bool
    completed_by: QaUserRead | None
    completed_at: datetime | None
    links: list[TodoLinkRead]
    created_by: QaUserRead | None
    version: int
    created_at: datetime
    updated_at: datetime


class TodoList(BaseModel):
    """一覧と完了件数。"""

    items: list[TodoRead]
    total: int
    open_count: int
    done_count: int
    page: int
    page_size: int


class TodoPromote(BaseModel):
    """タスクへ昇格する。"""

    version: int
    task_type: str = "other"


class TodoPromoted(BaseModel):
    """作成したタスクと完了にしたToDo。"""

    task_id: int
    task_code: str
    todo: TodoRead
