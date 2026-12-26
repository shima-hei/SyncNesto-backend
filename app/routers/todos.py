"""ToDo API。ゲストには公開しない。"""

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.auth import require_project_permission
from app.db.session import get_db
from app.models.user import User
from app.schemas.todo import (
    TodoAssigneeFilter,
    TodoCreate,
    TodoLinkKind,
    TodoList,
    TodoPromote,
    TodoPromoted,
    TodoRead,
    TodoState,
    TodoUpdate,
)
from app.services.todo import TodoFilters, TodoService

router = APIRouter(prefix="/projects/{project_id}", tags=["todos"])
service = TodoService()


@router.get("/todos", response_model=TodoList)
def list_todos(
    project_id: int,
    state: TodoState = "all",
    assignee: TodoAssigneeFilter = "all",
    assignee_id: int | None = None,
    target_kind: TodoLinkKind | None = None,
    target_id: str | None = Query(None, min_length=1, max_length=36),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    user: User = Depends(require_project_permission("todo:read")),
    db: Session = Depends(get_db),
):
    """未完了を先に期限の近い順。タスク詳細などは関連先で絞り込む。"""
    filters = TodoFilters(
        state=state,
        assignee_id=user.id if assignee == "me" else assignee_id,
        target_kind=target_kind if target_id is not None else None,
        target_id=target_id if target_kind is not None else None,
    )
    return service.list(db, user, project_id, filters, page=page, page_size=page_size)


@router.post("/todos", response_model=TodoRead, status_code=201)
def create_todo(
    project_id: int,
    data: TodoCreate,
    user: User = Depends(require_project_permission("todo:create")),
    db: Session = Depends(get_db),
):
    """1行で追加する。担当は省略時に自分。"""
    return service.create(db, user, project_id, data)


@router.patch("/todos/{todo_id}", response_model=TodoRead)
def update_todo(
    project_id: int,
    todo_id: int,
    data: TodoUpdate,
    user: User = Depends(require_project_permission("todo:update")),
    db: Session = Depends(get_db),
):
    """内容・担当・期限・メモの編集と完了の切り替え。"""
    return service.update(db, user, project_id, todo_id, data)


@router.delete("/todos/{todo_id}", status_code=204)
def delete_todo(
    project_id: int,
    todo_id: int,
    version: int,
    user: User = Depends(require_project_permission("todo:update")),
    db: Session = Depends(get_db),
):
    """ごみ箱へ移す。"""
    service.delete(db, user, project_id, todo_id, version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/todos/{todo_id}/promote-to-task", response_model=TodoPromoted, status_code=201
)
def promote_todo(
    project_id: int,
    todo_id: int,
    data: TodoPromote,
    user: User = Depends(require_project_permission("todo:update")),
    db: Session = Depends(get_db),
):
    """タスクへ昇格する。task:createも必要。"""
    return service.promote(db, user, project_id, todo_id, data)
