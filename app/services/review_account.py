"""審査専用Identityの例外を通常のMFA・RBACから分離する。"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError
from app.core.mcp import PLUGIN_CLIENT_ID
from app.db.read_cache import cached_read
from app.models.mcp import McpConnection
from app.models.review_account import ReviewAccountGrant
from app.models.user import User, UserType
from app.repositories.review_account import ReviewAccountRepository

# Roleを変更されても、運営・組織・Projectメンバー管理を審査Identityへ開放しない。
REVIEW_PERMISSIONS = frozenset(
    {
        "mcp:connect",
        "project:read",
        "requirement:read",
        "requirement:create",
        "requirement:update",
        "requirement:comment",
        "requirement:review",
        "requirement:link",
        "test_plan:read",
        "test_plan:create",
        "test_plan:update",
        "test_plan:comment",
        "test_case:read",
        "test_case:create",
        "test_case:update",
        "test_case:execute",
        "task:read",
        "task:create",
        "task:update",
        "task:delete",
        "task:comment",
        "document:read",
        "document:create",
        "document:update",
    }
)


REVIEW_WORK_PERMISSIONS = frozenset(
    {
        "todo:read",
        "todo:create",
        "todo:update",
        "qa:read",
        "qa:create",
        "qa:update",
        "qa:comment",
        "qa:manage",
    }
)
_work_sample: ContextVar[tuple[User, int] | None] = ContextVar(
    "review_work_sample", default=None
)


def in_review_work_sample(user: User, project_id: int | None = None) -> bool:
    """同じ呼出しで扱う審査本人以外に例外を広げない。"""
    scope = _work_sample.get()
    return (
        scope is not None
        and scope[0] is user
        and (project_id is None or project_id == scope[1])
    )


@contextmanager
def review_work_scope(
    db: Session,
    connection: McpConnection,
    user: User,
    project_id: int,
    permissions: tuple[str, ...],
):
    """valid_connectionで期限・隔離を検証済みの公開接続。RBACと再認可は通常通り行う。"""
    if (
        connection.client_id != PLUGIN_CLIENT_ID
        or project_id not in connection.project_ids
        or not REVIEW_WORK_PERMISSIONS.intersection(permissions)
    ):
        yield
        return
    grant = ReviewAccountService().grant(db, user)
    if (
        grant is None
        or grant.tenant_id != connection.tenant_id
        or not cached_read(
            db,
            "review_work_sample",
            (user.id, grant.tenant_id, project_id),
            lambda: ReviewAccountRepository().is_work_sample(
                db, user.id, grant.tenant_id, project_id
            ),
        )
    ):
        yield
        return
    token = _work_sample.set((user, project_id))
    try:
        yield
    finally:
        _work_sample.reset(token)


class ReviewAccountService:
    """運営CLIで発行した専用Identityだけをサンプル組織へ固定する。"""

    def grant(self, db: Session, user: User) -> ReviewAccountGrant | None:
        """通常Identityと匿名デモには例外を適用しない。"""
        if db.info.get("data_realm") == "demo" or db.info.get("demo_id"):
            return None
        return ReviewAccountRepository().get(db, user.id)

    def validate(self, db: Session, user: User) -> ReviewAccountGrant | None:
        """各認証で期限と隔離を再検証する。異常時は利用全体を拒否する。"""
        grant = self.grant(db, user)
        if grant is None:
            return None
        if (
            grant.revoked_at is not None
            or grant.expires_at <= datetime.now(UTC)
            or not user.is_active
            or user.deleted_at is not None
            or user.password_change_required
            or user.mfa_recovery_pending
            or not ReviewAccountRepository().isolated(db, user.id, grant.tenant_id)
        ):
            raise ForbiddenError()
        return grant

    def reject_identity_change(self, db: Session, user: User) -> None:
        """共有審査資格情報の変更・回復は運営CLIに限定する。"""
        if self.grant(db, user) is not None:
            raise ForbiddenError()

    def require_mcp_actor(self, db: Session, user: User) -> None:
        """社内本人と、有効な隔離審査Identityだけに追加MCP操作を許可する。"""
        if (
            user.id is None
            or db.info.get("data_realm") == "demo"
            or db.info.get("demo_id")
        ):
            raise ForbiddenError()
        grant = self.validate(db, user)
        if grant is None:
            if user.user_type != UserType.INTERNAL.value:
                raise ForbiddenError()
        elif grant.tenant_id != db.info.get("tenant_id"):
            raise ForbiddenError()
