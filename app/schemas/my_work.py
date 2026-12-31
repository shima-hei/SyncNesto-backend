"""「自分の作業」の一覧・予定と、相手待ちの読み取り契約。"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.home import HomeDueCounts

MyWorkKind = Literal["task", "todo", "qa", "review"]
MyWorkDue = Literal["overdue", "today", "soon", "later", "none"]
MyWorkType = Literal[
    "task",
    "todo",
    "qa",
    "requirement_review",
    "requirement_formal_approval",
    "requirement_correction",
    "design_review",
    "design_approval",
]


class MyWorkProject(BaseModel):
    """絞り込みに使う参加案件。countは種類によらない件数。"""

    id: int
    name: str
    count: int
    can_add_todo: bool


class MyWorkKindCounts(BaseModel):
    """案件の絞り込みを反映した、種類ごとの件数。"""

    task: int
    todo: int
    qa: int
    review: int


class MyWorkGroupCounts(BaseModel):
    """案件と種類の絞り込みを反映した、期限の区分ごとの件数。soonは7日以内。"""

    overdue: int
    today: int
    soon: int
    later: int
    none: int


class MyWorkItem(BaseModel):
    """一覧と予定に必要な項目と、その場で操作するための版。"""

    type: MyWorkType
    kind: MyWorkKind
    id: str
    project_id: int
    project_name: str
    code: str | None
    title: str
    status: str | None
    start_date: date | None
    due_date: date | None
    # 本人の対応を待っている人。タスク・ToDo・要件の依頼はnull。
    person_name: str | None
    # タスクとToDoだけが持つ。
    version: int | None
    can_update: bool
    request_id: UUID | None
    node_id: UUID | None


class MyWorkRead(BaseModel):
    """本人が対応する作業のページ。totalはすべての絞り込みを反映する。"""

    today: date
    timezone: str
    projects: list[MyWorkProject]
    kind_counts: MyWorkKindCounts
    group_counts: MyWorkGroupCounts
    due_counts: HomeDueCounts
    waiting_total: int
    items: list[MyWorkItem]
    total: int
    page: int
    page_size: int


class MyWaitingItem(BaseModel):
    """本人が出したもののうち、相手の対応を待つもの。"""

    type: MyWorkType
    kind: Literal["qa", "review"]
    id: str
    project_id: int
    project_name: str
    code: str | None
    title: str
    status: str | None
    due_date: date | None
    # 対応する人。複数人への依頼は未対応の1人、回答者が未定のQ&Aはnull。
    person_name: str | None
    pending_count: int
    participant_count: int
    waiting_days: int
    request_id: UUID | None


class MyWaitingRead(BaseModel):
    """相手待ちのページ。"""

    today: date
    timezone: str
    projects: list[MyWorkProject]
    kind_counts: MyWorkKindCounts
    items: list[MyWaitingItem]
    total: int
    page: int
    page_size: int
