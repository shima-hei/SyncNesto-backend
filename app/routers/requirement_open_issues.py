"""要件定義未決事項APIのルーティングを定義するモジュール。"""

from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.auth import require_project_permission
from app.db.session import get_db
from app.models.user import User
from app.presenters.requirement import (
    build_requirement_open_issue_list_response,
    build_requirement_open_issue_response,
    build_requirement_response,
)
from app.routers import requirements_shared as shared
from app.schemas.requirement import (
    RequirementOpenIssueCreate,
    RequirementOpenIssueListResponse,
    RequirementOpenIssuePromoteCreate,
    RequirementOpenIssueRead,
    RequirementOpenIssueUpdate,
    RequirementRead,
)
from app.services.authorization import AuthorizationService

router = APIRouter(prefix="/projects/{project_id}", tags=["requirements"])


@router.post(
    "/open-issues",
    response_model=RequirementOpenIssueRead,
    status_code=status.HTTP_201_CREATED,
)
def create_open_issue(
    project_id: int,
    issue_in: RequirementOpenIssueCreate,
    current_user: User = Depends(require_project_permission("requirement:create")),
    db: Session = Depends(get_db),
) -> RequirementOpenIssueRead:
    """未決事項を作成する。

    Args:
        project_id: 作成対象のプロジェクトID。
        issue_in: 未決事項作成入力値。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        作成された未決事項。
    """
    issue = shared.open_issue_service.create_open_issue(
        db,
        project_id=project_id,
        issue_in=issue_in,
        actor_id=current_user.id,
    )
    return build_requirement_open_issue_response(issue)


@router.get(
    "/open-issues",
    response_model=RequirementOpenIssueListResponse,
)
def list_open_issues(
    project_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    document_id: int | None = Query(default=None),
    q: str | None = Query(default=None),
    status: str | None = Query(default=None),
    resolved: bool | None = Query(default=None),
    assignee_id: int | None = Query(default=None),
    due_date_from: date | None = Query(default=None),
    due_date_to: date | None = Query(default=None),
    related_requirement_id: int | None = Query(default=None),
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> RequirementOpenIssueListResponse:
    """未決事項一覧を取得する。

    Args:
        project_id: 一覧取得対象のプロジェクトID。
        page: 取得ページ番号。
        page_size: 1ページあたりの取得件数。
        document_id: 絞り込み対象の要件定義書ID。
        q: 検索キーワード。
        status: 絞り込み対象のステータス。
        resolved: 解決済みかどうかで絞り込む。
        assignee_id: 絞り込み対象の担当者ID。
        due_date_from: 期限の開始日。
        due_date_to: 期限の終了日。
        related_requirement_id: 絞り込み対象の関連要件ID。
        _: 認可済みユーザー。
        db: DBセッション。

    Returns:
        未決事項のページング済み一覧。
    """
    issues, total = shared.open_issue_service.list_open_issues_paginated(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
        document_id=document_id,
        q=q,
        status=status,
        resolved=resolved,
        assignee_id=assignee_id,
        due_date_from=due_date_from,
        due_date_to=due_date_to,
        related_requirement_id=related_requirement_id,
    )
    return build_requirement_open_issue_list_response(
        issues,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/open-issues/{issue_id}",
    response_model=RequirementOpenIssueRead,
)
def read_open_issue(
    project_id: int,
    issue_id: int,
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> RequirementOpenIssueRead:
    """未決事項を取得する。

    Args:
        project_id: 取得対象のプロジェクトID。
        issue_id: 取得対象の未決事項ID。
        _: 認可済みユーザー。
        db: DBセッション。

    Returns:
        取得した未決事項。
    """
    issue = shared.open_issue_service.get_open_issue(
        db,
        project_id=project_id,
        issue_id=issue_id,
    )
    return build_requirement_open_issue_response(
        issue, shared.open_issue_service.migrated_qa_item(db, issue)
    )


@router.patch(
    "/open-issues/{issue_id}",
    response_model=RequirementOpenIssueRead,
)
def update_open_issue(
    project_id: int,
    issue_id: int,
    issue_in: RequirementOpenIssueUpdate,
    current_user: User = Depends(require_project_permission("requirement:update")),
    db: Session = Depends(get_db),
) -> RequirementOpenIssueRead:
    """未決事項を更新する。

    Args:
        project_id: 更新対象のプロジェクトID。
        issue_id: 更新対象の未決事項ID。
        issue_in: 未決事項更新入力値。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        更新された未決事項。
    """
    issue = shared.open_issue_service.update_open_issue(
        db,
        project_id=project_id,
        issue_id=issue_id,
        issue_in=issue_in,
        actor_id=current_user.id,
    )
    return build_requirement_open_issue_response(issue)


@router.delete(
    "/open-issues/{issue_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_open_issue(
    project_id: int,
    issue_id: int,
    current_user: User = Depends(require_project_permission("requirement:delete")),
    db: Session = Depends(get_db),
) -> None:
    """未決事項を論理削除する。

    Args:
        project_id: 削除対象のプロジェクトID。
        issue_id: 削除対象の未決事項ID。
        current_user: 認証済みユーザー。
        db: DBセッション。
    """
    shared.open_issue_service.delete_open_issue(
        db,
        project_id=project_id,
        issue_id=issue_id,
        actor_id=current_user.id,
    )


@router.post(
    "/open-issues/{issue_id}/promote-to-requirement",
    response_model=RequirementRead,
    status_code=status.HTTP_201_CREATED,
)
def promote_open_issue_to_requirement(
    project_id: int,
    issue_id: int,
    promote_in: RequirementOpenIssuePromoteCreate,
    current_user: User = Depends(require_project_permission("requirement:create")),
    db: Session = Depends(get_db),
) -> RequirementRead:
    """未決事項を要件へ昇格する。

    Args:
        project_id: 対象プロジェクトID。
        issue_id: 昇格対象の未決事項ID。
        promote_in: 昇格入力値。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        作成された要件。
    """
    requirement = shared.open_issue_service.promote_to_requirement(
        db,
        project_id=project_id,
        issue_id=issue_id,
        promote_in=promote_in,
        actor_id=current_user.id,
        can_approve=AuthorizationService().has_project_permission(
            db,
            user=current_user,
            project_id=project_id,
            permission_code="requirement:approve",
        ),
    )
    return build_requirement_response(
        requirement,
        shared.get_requirement_owner_users_by_id(db, [requirement]),
        shared.storage_service,
    )
