"""RBAC初期データを作成するseedスクリプト。"""

import argparse
import logging

from app.core.config import settings
from app.core.security import get_password_hash
from app.db.session import session_local
from app.models.user import User
from app.repositories.rbac import RbacRepository
from app.repositories.user import UserRepository

logger = logging.getLogger(__name__)


PERMISSIONS = [
    ("requirement_verification:decide", "指定された固定要件の最終合否を判断する"),
    ("requirement_verification:submit", "固定要件へ検証証拠を提出する"),
    ("requirement_verification:read", "固定要件の確認表を閲覧する"),
    ("requirement_verification:prepare", "固定要件の確認表を準備する"),
    ("artifact_publication:manage", "成果物の公開準備版を生成する"),
    ("artifact_publication:read", "成果物の公開準備版を内部で確認する"),
    ("artifact_publication:publish", "固定内容の本人別公開許可・停止を管理する"),
    ("artifact_release:create", "成果物の固定版を作成する"),
    ("artifact_release:read", "成果物の固定版を閲覧する"),
    ("mcp:connect", "本人の権限でMCPを利用する"),
    ("tenant:manage", "運営者として組織を作成・管理する"),
    ("user:read", "ユーザーを閲覧する"),
    ("user:create", "ユーザーを作成する"),
    ("user:update", "ユーザーを更新する"),
    ("user:mfa_recover", "本人確認後のMFA復旧支援"),
    ("user:delete", "ユーザーを削除する"),
    ("project:read", "プロジェクトを閲覧する"),
    ("project:create", "プロジェクトを作成する"),
    ("project:update", "プロジェクトを更新する"),
    ("project:manage_goal_source", "案件共通の目標参照文書を指定する"),
    ("project:delete", "プロジェクトを削除する"),
    ("project:invite_member", "プロジェクトメンバーを招待する"),
    ("project:remove_member", "プロジェクトメンバーを削除する"),
    ("task:read", "タスクを閲覧する"),
    ("task:create", "タスクを作成する"),
    ("task:update", "タスクを更新する"),
    ("task:delete", "タスクを削除する"),
    ("task:comment", "タスクにコメントする"),
    ("qa:read", "Q&Aを閲覧・出力する"),
    ("qa:create", "Q&Aを起票する"),
    ("qa:update", "自分が関わるQ&Aを回答・編集・確認する"),
    ("qa:comment", "Q&Aにコメントする"),
    ("qa:manage", "他人のQ&Aの編集・代理解決・公開範囲・分類・削除を管理する"),
    ("todo:read", "ToDoを閲覧する"),
    ("todo:create", "ToDoを追加する"),
    ("todo:update", "ToDoを編集・完了・削除・昇格する"),
    ("test_plan:read", "テスト設計書を閲覧する"),
    ("test_plan:create", "テスト設計書を作成する"),
    ("test_plan:update", "テスト設計書を更新する"),
    ("test_plan:comment", "テスト設計書にコメントする"),
    ("test_plan:delete", "テスト設計書を削除する"),
    ("test_case:read", "テストケースを閲覧する"),
    ("test_case:create", "テストケースを作成する"),
    ("test_case:update", "テストケースを更新する"),
    ("test_case:delete", "テストケースを削除する"),
    ("test_case:execute", "テストケースを実行する"),
    ("document:read", "ドキュメントを閲覧する"),
    ("document:create", "ドキュメントを作成する"),
    ("document:update", "ドキュメントを更新する"),
    ("document:delete", "ドキュメントを削除する"),
    ("requirement:read", "要件定義を閲覧する"),
    ("requirement:create", "要件定義を作成する"),
    ("requirement:update", "要件定義を更新する"),
    ("requirement:delete", "要件定義を削除する"),
    ("requirement:comment", "要件定義にコメントする"),
    ("requirement:review", "要件定義をレビューする"),
    ("requirement:approve", "要件定義を承認する"),
    ("requirement:link", "要件定義と成果物を紐づける"),
]

ROLES = [
    ("tenant_owner", "組織所有者", "tenant", "組織設定とOwner委譲を管理する"),
    ("tenant_admin", "組織管理者", "tenant", "組織内ユーザーとProject作成を管理する"),
    ("tenant_member", "組織メンバー", "tenant", "所属Projectで業務を行う"),
    ("system_admin", "システム管理者", "system", "システム全体の管理者"),
    ("project_admin", "プロジェクト管理者", "project", "プロジェクト管理者"),
    ("manager", "マネージャー", "project", "プロジェクト運用担当者"),
    ("member", "メンバー", "project", "通常メンバー"),
    ("viewer", "閲覧者", "project", "閲覧専用ユーザー"),
]

SYSTEM_ADMIN_PERMISSIONS = (
    "tenant:manage",
    "user:read",
    "user:create",
    "user:update",
    "user:mfa_recover",
    "user:delete",
)

ROLE_PERMISSIONS = {
    "system_admin": list(SYSTEM_ADMIN_PERMISSIONS),
    "project_admin": [
        "requirement_verification:decide",
        "requirement_verification:submit",
        "requirement_verification:read",
        "requirement_verification:prepare",
        "project:manage_goal_source",
        "artifact_publication:manage",
        "artifact_publication:read",
        "artifact_publication:publish",
        "artifact_release:create",
        "artifact_release:read",
        "mcp:connect",
        "project:read",
        "project:update",
        "project:delete",
        "project:invite_member",
        "project:remove_member",
        "task:read",
        "task:create",
        "task:update",
        "task:delete",
        "task:comment",
        "qa:read",
        "qa:create",
        "qa:update",
        "qa:comment",
        "qa:manage",
        "todo:read",
        "todo:create",
        "todo:update",
        "test_plan:read",
        "test_plan:create",
        "test_plan:update",
        "test_plan:comment",
        "test_plan:delete",
        "test_case:read",
        "test_case:create",
        "test_case:update",
        "test_case:delete",
        "test_case:execute",
        "document:read",
        "document:create",
        "document:update",
        "document:delete",
        "requirement:read",
        "requirement:create",
        "requirement:update",
        "requirement:delete",
        "requirement:comment",
        "requirement:review",
        "requirement:approve",
        "requirement:link",
    ],
    "manager": [
        "requirement_verification:decide",
        "requirement_verification:submit",
        "requirement_verification:read",
        "requirement_verification:prepare",
        "project:manage_goal_source",
        "artifact_publication:manage",
        "artifact_publication:read",
        "artifact_publication:publish",
        "artifact_release:create",
        "artifact_release:read",
        "mcp:connect",
        "project:read",
        "task:read",
        "task:create",
        "task:update",
        "task:delete",
        "task:comment",
        "qa:read",
        "qa:create",
        "qa:update",
        "qa:comment",
        "qa:manage",
        "todo:read",
        "todo:create",
        "todo:update",
        "test_plan:read",
        "test_plan:create",
        "test_plan:update",
        "test_plan:comment",
        "test_case:read",
        "test_case:create",
        "test_case:update",
        "test_case:execute",
        "document:read",
        "document:create",
        "document:update",
        "requirement:read",
        "requirement:create",
        "requirement:update",
        "requirement:comment",
        "requirement:review",
        "requirement:link",
    ],
    "member": [
        "requirement_verification:decide",
        "requirement_verification:submit",
        "requirement_verification:read",
        "mcp:connect",
        "project:read",
        "task:read",
        "task:create",
        "task:update",
        "task:comment",
        "qa:read",
        "qa:create",
        "qa:update",
        "qa:comment",
        "todo:read",
        "todo:create",
        "todo:update",
        "test_plan:read",
        "test_plan:create",
        "test_plan:update",
        "test_plan:comment",
        "test_case:read",
        "test_case:execute",
        "document:read",
        "document:create",
        "document:update",
        "requirement:read",
        "requirement:create",
        "requirement:update",
        "requirement:comment",
        "requirement:link",
    ],
    "viewer": [
        "requirement_verification:read",
        "project:read",
        "task:read",
        "qa:read",
        "todo:read",
        "test_plan:read",
        "test_case:read",
        "document:read",
        "requirement:read",
    ],
}


def seed_roles_and_permissions(repository: RbacRepository) -> None:
    """ロール、権限、ロール権限を作成する。

    Args:
        repository: RBAC Repository。
    """
    with session_local() as db:
        permissions = {}
        for code, description in PERMISSIONS:
            permission = repository.get_permission_by_code(db, code)
            if permission is None:
                permission = repository.create_permission(
                    db,
                    code=code,
                    description=description,
                )
            permissions[code] = permission

        roles = {}
        for key, name, scope, description in ROLES:
            role = repository.get_role_by_key_scope(db, key=key, scope=scope)
            if role is None:
                role = repository.create_role(
                    db,
                    key=key,
                    name=name,
                    scope=scope,
                    description=description,
                )
            else:
                repository.update_role_display(
                    db,
                    role=role,
                    name=name,
                    description=description,
                )
            roles[key] = role

        for role_name, permission_codes in ROLE_PERMISSIONS.items():
            role = roles[role_name]
            if role_name == "system_admin":
                repository.remove_permissions_except(
                    db, role=role, permission_codes=permission_codes
                )
            for permission_code in permission_codes:
                repository.add_permission_to_role(
                    db,
                    role=role,
                    permission=permissions[permission_code],
                )

        db.commit()
        logger.info("RBAC roles and permissions seeded")


def seed_initial_admin(repository: RbacRepository) -> None:
    """環境変数から初期system_adminユーザーを作成する。

    Args:
        repository: RBAC Repository。

    Raises:
        RuntimeError: 初期管理者のemailまたはpasswordが未設定の場合。
    """
    if settings.initial_admin_email is None:
        raise RuntimeError("INITIAL_ADMIN_EMAIL is required")

    if settings.initial_admin_password is None:
        raise RuntimeError("INITIAL_ADMIN_PASSWORD is required")

    with session_local() as db:
        user_repository = UserRepository()
        user = user_repository.get_by_email(db, settings.initial_admin_email)
        if user is None:
            user = User(
                email=settings.initial_admin_email,
                name=settings.initial_admin_name,
                hashed_password=get_password_hash(settings.initial_admin_password),
                avatar_key=settings.default_avatar_key,
            )
            db.add(user)
            db.flush()
        elif user.avatar_key is None:
            user.avatar_key = settings.default_avatar_key

        role = repository.get_role_by_key_scope(
            db,
            key="system_admin",
            scope="system",
        )
        if role is None:
            raise RuntimeError("system_admin role is required")

        repository.assign_role_to_user(db, user=user, role=role)
        db.commit()
        logger.info("Initial system_admin ensured: email=%s", user.email)


def seed_rbac(*, roles_only: bool = False) -> None:
    """RBACを作成し、通常の初期化時だけ初期管理者も作成する。"""
    repository = RbacRepository()
    seed_roles_and_permissions(repository)
    if not roles_only:
        seed_initial_admin(repository)


def main() -> None:
    """デモDBでは明示的なroles-only指定で通常Identityを作らない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roles-only", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    seed_rbac(roles_only=args.roles_only)


if __name__ == "__main__":
    main()
