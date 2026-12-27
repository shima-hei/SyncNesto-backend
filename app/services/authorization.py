"""認可判定のサービス層を定義するモジュール。"""

from sqlalchemy.orm import Session

from app.db.read_cache import cached_read
from app.models.user import User
from app.repositories.rbac import RbacRepository
from app.services.review_account import (
    REVIEW_PERMISSIONS,
    REVIEW_WORK_PERMISSIONS,
    ReviewAccountService,
    in_review_work_sample,
)


class AuthorizationService:
    """ユーザーが操作権限を持つか判定するサービス。"""

    def __init__(self, repository: RbacRepository | None = None) -> None:
        """AuthorizationServiceを初期化する。

        Args:
            repository: RBAC Repository。
        """
        self.repository = repository or RbacRepository()

    def has_system_permission(
        self,
        db: Session,
        *,
        user: User,
        permission_code: str,
    ) -> bool:
        """ユーザーがシステム権限を持つか判定する。

        Args:
            db: DBセッション。
            user: 判定対象ユーザー。
            permission_code: 権限コード。

        Returns:
            権限を持つ場合はTrue。
        """
        return self.repository.user_has_system_permission(
            db,
            user_id=user.id,
            permission_code=permission_code,
        )

    def can_moderate_requirement_comments(
        self,
        db: Session,
        *,
        user: User,
        project_id: int,
    ) -> bool:
        """Project管理権限で要件コメントを管理できるか判定する。

        Args:
            db: DBセッション。
            user: 判定対象ユーザー。

        Returns:
            要件コメントを管理できる場合はTrue。
        """
        return self.has_project_permission(
            db,
            user=user,
            project_id=project_id,
            permission_code="project:update",
        )

    def has_project_permission(
        self,
        db: Session,
        *,
        user: User,
        project_id: int,
        permission_code: str,
    ) -> bool:
        """ユーザーがプロジェクト権限を持つか判定する。

        Args:
            db: DBセッション。
            user: 判定対象ユーザー。
            project_id: 判定対象プロジェクトID。
            permission_code: 権限コード。

        Returns:
            権限を持つ場合はTrue。
        """
        tenant_id = db.info.get("tenant_id")
        review = ReviewAccountService().grant(db, user)
        if review is not None and (
            tenant_id != review.tenant_id
            or (
                permission_code not in REVIEW_PERMISSIONS
                and not (
                    permission_code in REVIEW_WORK_PERMISSIONS
                    and in_review_work_sample(user, project_id)
                )
            )
        ):
            return False
        if tenant_id is None:
            return False
        permissions = cached_read(
            db,
            "project_permissions",
            (user.id, project_id, tenant_id),
            lambda: self.repository.project_permission_codes(
                db, user_id=user.id, project_id=project_id, tenant_id=tenant_id
            ),
        )
        return permission_code in permissions
