"""プロジェクトAPIのルーティングを定義するモジュール。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.auth import (
    get_current_user,
    require_project_permission,
)
from app.core.tenant import require_project_management, require_tenant_admin
from app.db.session import get_db
from app.models.project import Project
from app.models.user import User
from app.presenters.project import (
    build_current_project_role_response,
    build_project_list_response,
    build_project_member_response,
    build_project_member_responses,
    build_project_member_user_list_response,
)
from app.schemas.comment_mention import MentionPermission
from app.schemas.home import HomeTimezone
from app.schemas.project import (
    CurrentProjectRoleRead,
    ProjectCreate,
    ProjectListResponse,
    ProjectMemberCreate,
    ProjectMemberRead,
    ProjectMemberUpdate,
    ProjectRead,
    ProjectUpdate,
)
from app.schemas.project_overview import ProjectActivityListRead, ProjectOverviewRead
from app.schemas.user import UserSummaryListResponse
from app.services.project import ProjectMemberService, ProjectService
from app.services.project_overview import ProjectOverviewService
from app.services.storage import StorageService

router = APIRouter(prefix="/projects", tags=["projects"])
project_service = ProjectService()
project_member_service = ProjectMemberService()
storage_service = StorageService()
overview_service = ProjectOverviewService()


@router.post(
    "",
    response_model=ProjectRead,
    status_code=status.HTTP_201_CREATED,
)
def create_project(
    project_in: ProjectCreate,
    current_user: User = Depends(require_tenant_admin),
    db: Session = Depends(get_db),
) -> Project:
    """プロジェクトを作成する。

    Args:
        project_in: プロジェクト作成リクエストの入力値。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        作成されたプロジェクト。
    """
    return project_service.create_project(db, project_in, actor_id=current_user.id)


@router.get(
    "",
    response_model=ProjectListResponse,
)
def list_projects(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None),
    status: str | None = Query(default=None),
    member_only: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProjectListResponse:
    """プロジェクト一覧を取得する。

    Args:
        page: ページ番号。
        page_size: 1ページあたりの件数。
        q: 検索キーワード。
        status: ステータス絞り込み。
        member_only: system権限を持つ場合も参加案件だけに絞る。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        閲覧可能なプロジェクト一覧。
    """
    projects, total = project_service.list_projects_paginated(
        db,
        current_user,
        page=page,
        page_size=page_size,
        q=q,
        status=status,
        member_only=member_only,
    )
    return build_project_list_response(
        projects,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{project_id}/overview", response_model=ProjectOverviewRead)
def read_project_overview(
    project_id: int,
    timezone: Annotated[HomeTimezone, Query(max_length=64)] = "Asia/Tokyo",
    current_user: User = Depends(require_project_permission("project:read")),
    db: Session = Depends(get_db),
) -> ProjectOverviewRead:
    """プロジェクトの現在値と優先対応、直近の履歴を返す。"""
    return overview_service.read(db, project_id, current_user, timezone)


@router.get("/{project_id}/activities", response_model=ProjectActivityListRead)
def list_project_activities(
    project_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_project_permission("project:read")),
    db: Session = Depends(get_db),
) -> ProjectActivityListRead:
    """プロジェクト横断の変更履歴を日時順に返す。"""
    return overview_service.activities(db, project_id, current_user, page, page_size)


@router.get(
    "/{project_id}",
    response_model=ProjectRead,
)
def read_project(
    project_id: int,
    _: User = Depends(require_project_management("project:read")),
    db: Session = Depends(get_db),
) -> Project:
    """プロジェクトを取得する。

    Args:
        project_id: 取得対象プロジェクトID。
        db: DBセッション。

    Returns:
        取得されたプロジェクト。
    """
    return project_service.get_project(db, project_id)


@router.get(
    "/{project_id}/me",
    response_model=CurrentProjectRoleRead,
)
def read_current_project_role(
    project_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CurrentProjectRoleRead:
    """現在のログインユーザーの対象プロジェクト内ロールを取得する。

    Args:
        project_id: 対象プロジェクトID。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        対象プロジェクト内ロールとsystem_admin判定。
    """
    role, is_system_admin = project_service.get_current_project_role(
        db,
        project_id=project_id,
        current_user=current_user,
    )
    return build_current_project_role_response(
        project_id=project_id,
        role=role,
        is_system_admin=is_system_admin,
    )


@router.get(
    "/{project_id}/member-users",
    response_model=UserSummaryListResponse,
)
def list_project_member_users(
    project_id: int,
    q: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    mention_permission: MentionPermission | None = Query(default=None),
    _: User = Depends(require_project_permission("project:read")),
    db: Session = Depends(get_db),
) -> UserSummaryListResponse:
    """プロジェクト所属ユーザー一覧を取得する。

    Args:
        project_id: プロジェクトID。
        q: 検索キーワード。
        limit: 最大取得件数。
        db: DBセッション。

    Returns:
        プロジェクト所属ユーザー一覧。
    """
    users = project_member_service.list_member_users(
        db,
        project_id=project_id,
        q=q,
        limit=limit,
        mention_permission=mention_permission,
    )
    return build_project_member_user_list_response(
        users,
        storage_service,
    )


@router.get(
    "/{project_id}/member-candidates",
    response_model=UserSummaryListResponse,
)
def list_project_member_candidates(
    project_id: int,
    q: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    _: User = Depends(require_project_management("project:invite_member")),
    db: Session = Depends(get_db),
) -> UserSummaryListResponse:
    """プロジェクトへ追加可能なユーザー候補一覧を取得する。

    Args:
        project_id: プロジェクトID。
        q: 検索キーワード。
        limit: 最大取得件数。
        db: DBセッション。

    Returns:
        プロジェクト未所属の有効ユーザー一覧。
    """
    users = project_member_service.list_member_candidates(
        db,
        project_id=project_id,
        q=q,
        limit=limit,
    )
    return build_project_member_user_list_response(
        users,
        storage_service,
    )


@router.patch(
    "/{project_id}",
    response_model=ProjectRead,
)
def update_project(
    project_id: int,
    project_in: ProjectUpdate,
    current_user: User = Depends(require_project_management("project:update")),
    db: Session = Depends(get_db),
) -> Project:
    """プロジェクトを更新する。

    Args:
        project_id: 更新対象プロジェクトID。
        project_in: プロジェクト更新リクエストの入力値。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        更新されたプロジェクト。
    """
    return project_service.update_project(
        db,
        project_id,
        project_in,
        actor_id=current_user.id,
    )


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_project(
    project_id: int,
    current_user: User = Depends(require_project_management("project:delete")),
    db: Session = Depends(get_db),
) -> None:
    """プロジェクトを論理削除する。

    Args:
        project_id: 削除対象プロジェクトID。
        current_user: 認可済みユーザー。
        db: DBセッション。
    """
    project_service.delete_project(db, project_id, actor_id=current_user.id)


@router.post(
    "/{project_id}/members",
    response_model=ProjectMemberRead,
    status_code=status.HTTP_201_CREATED,
)
def add_project_member(
    project_id: int,
    member_in: ProjectMemberCreate,
    current_user: User = Depends(require_project_management("project:invite_member")),
    db: Session = Depends(get_db),
) -> ProjectMemberRead:
    """プロジェクトメンバーを追加する。

    Args:
        project_id: プロジェクトID。
        member_in: メンバー追加リクエストの入力値。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        追加されたプロジェクトメンバー。
    """
    member = project_member_service.add_member(
        db,
        project_id=project_id,
        member_in=member_in,
        actor_id=current_user.id,
    )
    role = project_member_service.get_member_role(db, member)
    return build_project_member_response(member, role)


@router.get(
    "/{project_id}/members",
    response_model=list[ProjectMemberRead],
)
def list_project_members(
    project_id: int,
    _: User = Depends(require_project_management("project:read")),
    db: Session = Depends(get_db),
) -> list[ProjectMemberRead]:
    """プロジェクトメンバー一覧を取得する。

    Args:
        project_id: プロジェクトID。
        db: DBセッション。

    Returns:
        プロジェクトメンバー一覧。
    """
    members = project_member_service.list_members(db, project_id)
    roles_by_id = project_member_service.list_member_roles_by_role_id(db, members)
    return build_project_member_responses(members, roles_by_id)


@router.patch(
    "/{project_id}/members/{user_id}",
    response_model=ProjectMemberRead,
)
def update_project_member(
    project_id: int,
    user_id: int,
    member_in: ProjectMemberUpdate,
    current_user: User = Depends(require_project_management("project:invite_member")),
    db: Session = Depends(get_db),
) -> ProjectMemberRead:
    """プロジェクトメンバーのロールを更新する。

    Args:
        project_id: プロジェクトID。
        user_id: 更新対象ユーザーID。
        member_in: メンバー更新リクエストの入力値。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        更新されたプロジェクトメンバー。
    """
    member = project_member_service.update_member(
        db,
        project_id=project_id,
        user_id=user_id,
        member_in=member_in,
        actor_id=current_user.id,
    )
    role = project_member_service.get_member_role(db, member)
    return build_project_member_response(member, role)


@router.delete(
    "/{project_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_project_member(
    project_id: int,
    user_id: int,
    current_user: User = Depends(require_project_management("project:remove_member")),
    db: Session = Depends(get_db),
) -> None:
    """プロジェクトメンバーを物理削除する。

    Args:
        project_id: プロジェクトID。
        user_id: 削除対象ユーザーID。
        current_user: 認可済みユーザー。
        db: DBセッション。
    """
    project_member_service.remove_member(
        db,
        project_id=project_id,
        user_id=user_id,
        actor_id=current_user.id,
    )
