"""要件APIのルーティングを定義するモジュール。"""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.auth import require_project_permission
from app.db.session import get_db
from app.models.user import User
from app.presenters.requirement import (
    build_requirement_comment_responses,
    build_requirement_list_response,
    build_requirement_response,
    build_requirement_revision_responses,
    build_requirement_summary_response,
)
from app.routers import requirements_shared as shared
from app.schemas.requirement import (
    RequirementCreate,
    RequirementItemCounts,
    RequirementListResponse,
    RequirementRead,
    RequirementRevisionRead,
    RequirementSummaryRead,
    RequirementUpdate,
)
from app.services.authorization import AuthorizationService

router = APIRouter(prefix="/projects/{project_id}", tags=["requirements"])


@router.post(
    "/requirements",
    response_model=RequirementRead,
    status_code=status.HTTP_201_CREATED,
)
def create_requirement(
    project_id: int,
    requirement_in: RequirementCreate,
    current_user: User = Depends(require_project_permission("requirement:create")),
    db: Session = Depends(get_db),
) -> RequirementRead:
    """要件を作成する。

    Args:
        project_id: 作成対象のプロジェクトID。
        requirement_in: 要件の作成入力値。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        作成された要件。
    """
    requirement = shared.requirement_service.create_requirement(
        db,
        project_id=project_id,
        requirement_in=requirement_in,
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


@router.get(
    "/requirements",
    response_model=RequirementListResponse,
)
def list_requirements(
    project_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    document_id: int | None = Query(default=None),
    section_id: int | None = Query(default=None),
    unclassified: bool = Query(default=False),
    q: str | None = Query(default=None),
    status: str | None = Query(default=None),
    requirement_type: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    owner_id: int | None = Query(default=None),
    sort: str | None = Query(default=None),
    sort_by: str | None = Query(default=None),
    sort_order: str | None = Query(default=None),
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> RequirementListResponse:
    """要件一覧を取得する。

    Args:
        project_id: 一覧取得対象のプロジェクトID。
        page: 取得ページ番号。
        page_size: 1ページあたりの取得件数。
        document_id: 絞り込み対象の要件定義書ID。
        section_id: 絞り込み対象の要件定義セクションID。
        unclassified: 章に属さない要件に絞り込む。
        q: 検索キーワード。
        status: 絞り込み対象のステータス。
        requirement_type: 絞り込み対象の要件種別。
        priority: 絞り込み対象の優先度。
        owner_id: 絞り込み対象のオーナーID。
        sort: ソート指定。
        sort_by: ソート対象フィールド。
        sort_order: ソート順。
        _: 認可済みユーザー。
        db: DBセッション。

    Returns:
        要件のページング済み一覧。
    """
    requirements, total = shared.requirement_service.list_requirements_paginated(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
        document_id=document_id,
        section_id=section_id,
        unclassified=unclassified,
        q=q,
        status=status,
        requirement_type=requirement_type,
        priority=priority,
        owner_id=owner_id,
        sort=sort,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    return build_requirement_list_response(
        requirements,
        total=total,
        page=page,
        page_size=page_size,
        users_by_id=shared.get_requirement_owner_users_by_id(db, requirements),
        storage_service=shared.storage_service,
    )


@router.get(
    "/requirement-documents/{document_id}/item-counts",
    response_model=RequirementItemCounts,
)
def read_requirement_item_counts(
    project_id: int,
    document_id: int,
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> RequirementItemCounts:
    """定義書の章別・未分類の要件件数を取得する。"""
    return shared.requirement_service.document_item_counts(db, project_id, document_id)


@router.get(
    "/requirements/{requirement_id}",
    response_model=RequirementRead,
)
def read_requirement(
    project_id: int,
    requirement_id: int,
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> RequirementRead:
    """要件を取得する。

    Args:
        project_id: 取得対象のプロジェクトID。
        requirement_id: 取得対象の要件ID。
        _: 認可済みユーザー。
        db: DBセッション。

    Returns:
        取得した要件。
    """
    requirement = shared.requirement_service.get_requirement(
        db,
        project_id=project_id,
        requirement_id=requirement_id,
    )
    return build_requirement_response(
        requirement,
        shared.get_requirement_owner_users_by_id(db, [requirement]),
        shared.storage_service,
    )


@router.get(
    "/requirements/{requirement_id}/summary",
    response_model=RequirementSummaryRead,
)
def read_requirement_summary(
    project_id: int,
    requirement_id: int,
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> RequirementSummaryRead:
    """要件詳細画面用の集約情報を取得する。

    Args:
        project_id: 取得対象のプロジェクトID。
        requirement_id: 取得対象の要件ID。
        _: 認可済みユーザー。
        db: DBセッション。

    Returns:
        要件詳細画面用の集約情報。
    """
    summary = shared.requirement_child_service.get_summary(
        db,
        project_id=project_id,
        requirement_id=requirement_id,
    )
    return build_requirement_summary_response(
        requirement=summary["requirement"],
        details=summary["details"],
        links=summary["links"],
        comments=build_requirement_comment_responses(
            summary["comments"],
            users_by_id=shared.get_requirement_comment_users_by_id(
                db,
                summary["comments"],
            ),
        ),
        reviews=summary["reviews"],
        revisions=summary["revisions"],
        users_by_id=shared.get_requirement_owner_users_by_id(
            db, [summary["requirement"]]
        ),
        storage_service=shared.storage_service,
    )


@router.patch(
    "/requirements/{requirement_id}",
    response_model=RequirementRead,
)
def update_requirement(
    project_id: int,
    requirement_id: int,
    requirement_in: RequirementUpdate,
    current_user: User = Depends(require_project_permission("requirement:update")),
    db: Session = Depends(get_db),
) -> RequirementRead:
    """要件を更新する。

    Args:
        project_id: 更新対象のプロジェクトID。
        requirement_id: 更新対象の要件ID。
        requirement_in: 要件の更新入力値。
        current_user: 認証済みユーザー。
        db: DBセッション。

    Returns:
        更新された要件。
    """
    requirement = shared.requirement_service.update_requirement(
        db,
        project_id=project_id,
        requirement_id=requirement_id,
        requirement_in=requirement_in,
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


@router.delete(
    "/requirements/{requirement_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_requirement(
    project_id: int,
    requirement_id: int,
    current_user: User = Depends(require_project_permission("requirement:delete")),
    db: Session = Depends(get_db),
) -> None:
    """要件を論理削除する。

    Args:
        project_id: 削除対象のプロジェクトID。
        requirement_id: 削除対象の要件ID。
        current_user: 認証済みユーザー。
        db: DBセッション。
    """
    shared.requirement_service.delete_requirement(
        db,
        project_id=project_id,
        requirement_id=requirement_id,
        actor_id=current_user.id,
    )


@router.get(
    "/requirements/{requirement_id}/revisions",
    response_model=list[RequirementRevisionRead],
)
def list_requirement_revisions(
    project_id: int,
    requirement_id: int,
    _: User = Depends(require_project_permission("requirement:read")),
    db: Session = Depends(get_db),
) -> list[RequirementRevisionRead]:
    """要件の改訂履歴一覧を取得する。

    Args:
        project_id: 取得対象のプロジェクトID。
        requirement_id: 改訂履歴を取得する要件ID。
        _: 認可済みユーザー。
        db: DBセッション。

    Returns:
        要件の改訂履歴一覧。
    """
    revisions = shared.requirement_service.list_revisions(
        db,
        project_id=project_id,
        requirement_id=requirement_id,
    )
    return build_requirement_revision_responses(revisions)
