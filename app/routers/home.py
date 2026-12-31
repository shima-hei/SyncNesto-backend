"""認証済みユーザー本人のHOME表示API。"""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.home import (
    HomeProjectsRead,
    HomeQaTodoRead,
    HomeRequirementWorkRead,
    HomeTasksRead,
    HomeTimezone,
)
from app.schemas.my_work import MyWaitingRead, MyWorkDue, MyWorkKind, MyWorkRead
from app.services.home import HomeService
from app.services.my_work import MyWorkFilter, MyWorkService

router = APIRouter(prefix="/home", tags=["home"])
service = HomeService()
my_work_service = MyWorkService()


@router.get("/requirement-work", response_model=HomeRequirementWorkRead)
def read_home_requirement_work(
    response: Response,
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=8, ge=1, le=20),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HomeRequirementWorkRead:
    """参加案件から本人のレビュー・正式承認・修正指摘を取得する。"""
    response.headers["Cache-Control"] = "private, no-store"
    return service.requirement_work(db, current_user, timezone, page, page_size)


@router.get("/tasks", response_model=HomeTasksRead)
def read_home_tasks(
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    limit: int = Query(default=8, ge=1, le=10),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HomeTasksRead:
    """参加案件内の本人の未完了タスクと件数を返す。"""
    return service.tasks(db, current_user, timezone, limit)


@router.get("/projects", response_model=HomeProjectsRead)
def read_home_projects(
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    limit: int = Query(default=8, ge=1, le=10),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HomeProjectsRead:
    """参加案件の総数と権限のあるタスク集計を返す。"""
    return service.projects(db, current_user, timezone, limit)


@router.get("/qa-todo", response_model=HomeQaTodoRead)
def read_home_qa_todo(
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    limit: int = Query(default=8, ge=1, le=10),
    kind: Literal["todo", "qa"] | None = None,
    todo_within_days: int = Query(default=0, ge=0, le=7),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HomeQaTodoRead:
    """参加案件内の本人のToDo・Q&Aの件数と一覧を返す。kindは一覧だけを絞る。"""
    return service.qa_todo(db, current_user, timezone, limit, kind, todo_within_days)


@router.get("/my-work", response_model=MyWorkRead)
def read_my_work(
    response: Response,
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    kind: MyWorkKind | None = None,
    project_id: int | None = Query(default=None, ge=1),
    due: MyWorkDue | None = None,
    range_start: date | None = None,
    range_end: date | None = None,
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MyWorkRead:
    """参加案件内で本人が対応する作業の全件を、期限の近い順にページで返す。

    range_startとrange_endを指定すると、その期間に予定が重なる作業だけを返す。
    """
    response.headers["Cache-Control"] = "private, no-store"
    scope = MyWorkFilter(kind, project_id, due, range_start, range_end)
    return my_work_service.work(db, current_user, timezone, scope, page, page_size)


@router.get("/waiting", response_model=MyWaitingRead)
def read_my_waiting(
    response: Response,
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    kind: Literal["qa", "review"] | None = None,
    project_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MyWaitingRead:
    """本人が出した質問・回答・依頼のうち、相手の対応を待つものを返す。"""
    response.headers["Cache-Control"] = "private, no-store"
    scope = MyWorkFilter(kind, project_id)
    return my_work_service.waiting(db, current_user, timezone, scope, page, page_size)
