"""個人HOMEの作業と参加案件の読み取り契約。"""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel


def validate_timezone(value: str) -> str:
    """サーバーと表示で同じIANAタイムゾーンを使用する。"""
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("有効なIANAタイムゾーンを指定してください") from error
    return value


HomeTimezone = Annotated[str, AfterValidator(validate_timezone)]


class HomeDueDay(BaseModel):
    """1日分の期限の件数。"""

    date: date
    count: int


class HomeDueCounts(BaseModel):
    """期限別の件数。3つの区分の合計は、HOMEに出す対象の全件数と一致する。"""

    overdue: int
    days: list[HomeDueDay]
    later_or_none: int


class HomeTaskRead(BaseModel):
    """HOMEに必要なタスク識別情報だけを返す。"""

    id: int
    project_id: int
    project_name: str
    project_code: str
    task_code: str
    title: str
    status: str
    priority: str
    start_date: date | None
    due_date: date | None


class HomeTaskSummary(BaseModel):
    """表示上限とは独立した本人の未完了タスク集計。"""

    total: int
    overdue: int
    due_today: int
    due_soon: int


class HomeTasksRead(BaseModel):
    """今日の基準日、集計、件数を制限した作業一覧。"""

    today: date
    timezone: str
    summary: HomeTaskSummary
    due_counts: HomeDueCounts
    items: list[HomeTaskRead]


class HomeProjectTaskSummary(BaseModel):
    """本人の未完了件数と案件全体のタスク状況。"""

    my_open_count: int
    overdue_count: int
    done_count: int
    total_count: int
    next_due_date: date | None


class HomeProjectRead(BaseModel):
    """参加案件。タスク閲覧権限がなければ集計は返さない。"""

    id: int
    project_code: str
    name: str
    tasks: HomeProjectTaskSummary | None


class HomeProjectsRead(BaseModel):
    """参加案件の総数と件数を制限したサマリー。"""

    today: date
    timezone: str
    total: int
    items: list[HomeProjectRead]


class HomeRequirementWorkItem(BaseModel):
    """本人が次に操作する依頼または修正指摘。"""

    id: UUID
    request_id: UUID
    project_id: int
    project_name: str
    version_label: str
    title: str
    kind: Literal["review", "formal_approval", "correction"]
    status: Literal["pending", "open", "in_progress", "awaiting_confirmation"]
    due_on: date | None
    node_id: UUID | None


class HomeRequirementWorkRead(BaseModel):
    """現在の権限で操作できる依頼のページ。"""

    today: date
    timezone: str
    due_counts: HomeDueCounts
    items: list[HomeRequirementWorkItem]
    total: int
    page: int
    page_size: int


class HomeQaTodoSummary(BaseModel):
    """本人のToDo・Q&Aの件数。種類の絞り込みによらず両方を返す。

    todo_dueは一覧に出す範囲（今日からtodo_within_days日後まで）の件数。
    期限なしのToDoはtodo_openにだけ含める（Q-07）。
    """

    todo_open: int
    todo_due: int
    qa_awaiting_answer: int
    qa_awaiting_confirmation: int


class HomeQaTodoItem(BaseModel):
    """今日やることに混ぜるToDoとQ&A。"""

    kind: Literal["todo", "qa"]
    id: int
    project_id: int
    project_name: str
    project_code: str
    code: str | None
    title: str
    status: str
    due_date: date | None
    is_overdue: bool
    # Q&Aで本人の対応を待つ相手。回答待ちは質問者、確認待ちは回答者。
    waiting_user_name: str | None
    # ToDoを一覧から完了にするための版と、更新できるか。Q&Aはnullとfalse。
    version: int | None
    can_update: bool


class HomeQaTodoRead(BaseModel):
    """今日の基準日、件数、件数を制限した今日やること。"""

    today: date
    timezone: str
    summary: HomeQaTodoSummary
    due_counts: HomeDueCounts
    items: list[HomeQaTodoItem]
