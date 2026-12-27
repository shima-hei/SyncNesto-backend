"""ユーザー管理APIのルーティングを定義するモジュール。"""

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.auth import require_system_permission
from app.core.logging import client_ip_context
from app.db.session import get_db
from app.models.user import User
from app.presenters.user import build_user_list_response, build_user_response
from app.schemas.account_action import AccountActionMessage
from app.schemas.user import (
    UserCreate,
    UserListResponse,
    UserRead,
    UserUpdate,
)
from app.services.account_action import AccountActionService
from app.services.request_limit import consume_email_request_budget
from app.services.storage import StorageService
from app.services.user import UserService

router = APIRouter(prefix="/users", tags=["users"])
user_service = UserService()
storage_service = StorageService()
account_action_service = AccountActionService()


@router.post(
    "",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
)
def create_user(
    user_in: UserCreate,
    current_user: User = Depends(require_system_permission("user:create")),
    db: Session = Depends(get_db),
) -> UserRead:
    """管理者としてユーザーを作成する。

    Args:
        user_in: ユーザー作成リクエストの入力値。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        作成されたユーザー情報。
    """
    user = user_service.create_user(db, user_in, actor_id=current_user.id)
    system_roles = user_service.list_system_roles_by_user(db, user.id)
    return build_user_response(user, system_roles, storage_service)


@router.get(
    "",
    response_model=UserListResponse,
)
def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    without_active_membership: bool = Query(default=False),
    _: User = Depends(require_system_permission("user:read")),
    db: Session = Depends(get_db),
) -> UserListResponse:
    """ユーザー一覧を取得する。

    Args:
        page: ページ番号。
        page_size: 1ページあたりの件数。
        q: 検索キーワード。
        is_active: 有効状態の絞り込み。
        db: DBセッション。

    Returns:
        ユーザー一覧。
    """
    users, total = user_service.list_users_paginated(
        db,
        page=page,
        page_size=page_size,
        q=q,
        is_active=is_active,
        without_active_membership=without_active_membership,
    )
    roles_by_user_id = user_service.list_system_roles_by_user_ids(
        db,
        [user.id for user in users],
    )
    return build_user_list_response(
        users,
        roles_by_user_id=roles_by_user_id,
        storage_service=storage_service,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{user_id}",
    response_model=UserRead,
)
def read_user(
    user_id: int,
    _: User = Depends(require_system_permission("user:read")),
    db: Session = Depends(get_db),
) -> UserRead:
    """ユーザーを取得する。

    Args:
        user_id: 取得対象ユーザーID。
        db: DBセッション。

    Returns:
        取得されたユーザー。
    """
    user = user_service.get_user(db, user_id)
    system_roles = user_service.list_system_roles_by_user(db, user.id)
    return build_user_response(user, system_roles, storage_service)


@router.patch(
    "/{user_id}",
    response_model=UserRead,
)
def update_user(
    user_id: int,
    user_in: UserUpdate,
    background: BackgroundTasks,
    current_user: User = Depends(require_system_permission("user:update")),
    db: Session = Depends(get_db),
) -> UserRead:
    """ユーザーを更新し、メールアドレスの変更は元のアドレスへ知らせる。

    Args:
        user_id: 更新対象ユーザーID。
        user_in: ユーザー更新リクエストの入力値。
        background: 応答後に通知を送るタスク。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        更新されたユーザー。
    """
    # 更新と同じロックの中で読み、並行する変更があっても直前の宛先へ知らせる。
    old_email = user_service.get_user(db, user_id, lock=True).email
    user = user_service.update_user(db, user_id, user_in, actor_id=current_user.id)
    if user.email != old_email:
        background.add_task(
            account_action_service.notify_email_changed_by_operator, old_email
        )
    system_roles = user_service.list_system_roles_by_user(db, user.id)
    return build_user_response(user, system_roles, storage_service)


@router.post(
    "/{user_id}/password-reset",
    response_model=AccountActionMessage,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_user_password_reset(
    user_id: int,
    current_user: User = Depends(require_system_permission("user:update")),
    db: Session = Depends(get_db),
) -> AccountActionMessage:
    """登録済みメールアドレスへ、本人がパスワードを選ぶ再設定リンクを送る。

    Args:
        user_id: 対象ユーザーID。
        current_user: 認可済みユーザー。
        db: DBセッション。

    Returns:
        送信結果の案内。
    """
    consume_email_request_budget(
        f"operator-user:{user_id}", client_ip_context.get() or "unknown"
    )
    account_action_service.request_password_reset(
        db, user_id=user_id, actor_id=current_user.id
    )
    return AccountActionMessage(
        message="登録済みメールアドレスに再設定メールを送信しました"
    )


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_user(
    user_id: int,
    current_user: User = Depends(require_system_permission("user:delete")),
    db: Session = Depends(get_db),
) -> None:
    """ユーザーを論理削除する。

    Args:
        user_id: 削除対象ユーザーID。
        current_user: 認可済みユーザー。
        db: DBセッション。
    """
    user_service.delete_user(db, user_id, actor_id=current_user.id)
