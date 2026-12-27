"""ユーザー管理APIのテスト。"""

import re
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import verify_password
from app.models.account_action import AccountAction
from app.models.audit_log import AuditLog
from app.models.user import User
from app.repositories.account_action import AccountActionRepository
from app.repositories.session import UserSessionRepository
from app.services.account_action import AccountActionService
from app.services.email import EmailService, OutgoingEmail
from tests.fakes.storage import FakeStorageService
from tests.helpers.auth import authorize_as, create_session_token


@pytest.fixture(autouse=True)
def use_fake_storage_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """ユーザーAPIテストではStorageServiceをfakeに差し替える。"""
    from app.routers import users

    monkeypatch.setattr(users, "storage_service", FakeStorageService())
    # 手元の配信設定が有効でも、メール変更のテストから実際の通知を送らない。
    monkeypatch.setattr(
        users.account_action_service,
        "notify_email_changed_by_operator",
        lambda _old_email: None,
    )


def test_create_user_returns_created_user(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """管理者がユーザーを作成できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "user@example.com",
            "name": "User Name",
            "password": "password123",
        },
    )

    assert response.status_code == 201
    assert response.json() == {
        "id": 2,
        "email": "user@example.com",
        "name": "User Name",
        "version": 1,
        "department": None,
        "position": None,
        "user_type": "internal",
        "avatar_url": "https://example.com/default-avatar.png?signature=test",
        "is_active": True,
        "last_login_at": None,
        "created_by": admin_user.id,
        "updated_by": admin_user.id,
        "system_roles": [],
    }
    assert "password" not in response.json()
    assert "hashed_password" not in response.json()


def test_create_user_stores_hashed_password(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """作成APIがハッシュ済みpasswordを保存することを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)
    plain_password = "password123"

    response = client.post(
        "/users",
        json={
            "email": "hash@example.com",
            "name": "Hash User",
            "password": plain_password,
        },
    )

    assert response.status_code == 201

    user = db.query(User).filter(User.email == "hash@example.com").one()
    assert user.hashed_password != plain_password
    assert verify_password(plain_password, user.hashed_password)


def test_create_user_stores_profile_fields_and_audit_users(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """作成APIがプロフィール項目と監査ユーザーを保存することを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "profile@example.com",
            "name": "Profile User",
            "password": "password123",
            "department": "QA",
            "position": "Tester",
            "is_active": False,
        },
    )

    assert response.status_code == 201
    assert response.json()["department"] == "QA"
    assert response.json()["position"] == "Tester"
    assert response.json()["avatar_url"] == (
        "https://example.com/default-avatar.png?signature=test"
    )
    assert response.json()["is_active"] is False
    assert response.json()["created_by"] == admin_user.id
    assert response.json()["updated_by"] == admin_user.id

    user = db.query(User).filter(User.email == "profile@example.com").one()
    assert user.department == "QA"
    assert user.position == "Tester"
    assert user.user_type == "internal"
    assert user.avatar_key == settings.default_avatar_key
    assert user.is_active is False
    assert user.created_by == admin_user.id
    assert user.updated_by == admin_user.id


def test_create_user_assigns_system_roles(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """作成APIが指定されたシステムロールを付与することを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "role@example.com",
            "name": "Role User",
            "password": "password123",
            "system_role_keys": ["system_admin"],
        },
    )

    assert response.status_code == 201
    assert response.json()["system_roles"] == [
        {"key": "system_admin", "name": "システム管理者"},
    ]


def test_create_user_accepts_guest_user_type(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """作成APIがguestユーザー区分を保存して返すことを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "guest@example.com",
            "name": "Guest User",
            "password": "password123",
            "user_type": "guest",
        },
    )

    assert response.status_code == 201
    assert response.json()["user_type"] == "guest"
    user = db.query(User).filter(User.email == "guest@example.com").one()
    assert user.user_type == "guest"


def test_create_user_rejects_guest_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """guestへのsystem_admin付与を拒否する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "guest-admin@example.com",
            "name": "Guest Admin",
            "password": "password123",
            "user_type": "guest",
            "system_role_keys": ["system_admin"],
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "message": "Guest users cannot have system_admin role",
        "code": "BAD_REQUEST",
    }


def test_create_user_records_audit_log(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """ユーザー作成時に監査ログを記録することを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "audit-create@example.com",
            "name": "Audit Create User",
            "password": "password123",
        },
    )

    audit_log = db.query(AuditLog).filter_by(event_type="user.created").one()
    assert response.status_code == 201
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.target_user_id == response.json()["id"]
    assert audit_log.resource_type == "user"
    assert audit_log.resource_id == response.json()["id"]
    assert audit_log.extra_metadata == {"email": "audit-create@example.com"}


def test_create_user_rejects_invalid_system_role_key(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """存在しないシステムロールkeyでのユーザー作成を拒否する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "invalid-role@example.com",
            "name": "Invalid Role User",
            "password": "password123",
            "system_role_keys": ["unknown_role"],
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "message": "Invalid system role key: unknown_role",
        "code": "BAD_REQUEST",
    }


def test_create_user_rejects_duplicate_email(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """ユーザー作成APIが重複emailを拒否することを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_user(email="duplicate@example.com")
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "duplicate@example.com",
            "name": "Duplicate User",
            "password": "password123",
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "message": "Email already registered",
        "code": "EMAIL_ALREADY_REGISTERED",
    }


def test_create_user_requires_password(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """作成APIがpassword未指定時に422を返すことを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/users",
        json={
            "email": "missing-password@example.com",
            "name": "Missing Password User",
        },
    )

    assert response.status_code == 422


def test_create_user_requires_login(client: TestClient) -> None:
    """作成APIが未ログインユーザーを拒否することを確認する。"""
    response = client.post(
        "/users",
        json={
            "email": "anonymous@example.com",
            "name": "Anonymous User",
            "password": "password123",
        },
    )

    assert response.status_code == 401
    assert response.json() == {
        "message": "Authentication required",
        "code": "AUTHENTICATION_REQUIRED",
    }


def test_create_user_requires_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """作成APIが一般ユーザーを拒否することを確認する。"""
    normal_user = create_test_user(email="normal@example.com")
    authorize_as(client, normal_user)

    response = client.post(
        "/users",
        json={
            "email": "forbidden@example.com",
            "name": "Forbidden User",
            "password": "password123",
        },
    )

    assert response.status_code == 403
    assert response.json() == {
        "message": "Forbidden",
        "code": "FORBIDDEN",
    }


def test_list_users_returns_users_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """system_adminがユーザー一覧を取得できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_user(email="user-a@example.com", name="User A")
    authorize_as(client, admin_user)

    response = client.get("/users")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["page"] == 1
    assert response.json()["page_size"] == 20
    assert [user["email"] for user in response.json()["items"]] == [
        "admin@example.com",
        "user-a@example.com",
    ]


def test_list_users_paginates_users_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """ユーザー一覧がページングされることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_user(email="user-a@example.com", name="User A")
    create_test_user(email="user-b@example.com", name="User B")
    authorize_as(client, admin_user)

    response = client.get("/users?page=2&page_size=1")

    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert response.json()["page"] == 2
    assert response.json()["page_size"] == 1
    assert response.json()["items"][0]["email"] == "user-a@example.com"


def test_list_users_searches_users(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """ユーザー一覧がキーワード検索できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com", name="Target User")
    target_user.department = "Quality Assurance"
    create_test_user(email="other@example.com", name="Other User")
    db.commit()
    authorize_as(client, admin_user)

    response = client.get("/users?q=Quality")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["email"] == "target@example.com"


def test_list_users_filters_by_is_active(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """ユーザー一覧がis_activeで絞り込みできることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    inactive_user = create_test_user(email="inactive@example.com")
    inactive_user.is_active = False
    create_test_user(email="active@example.com")
    db.commit()
    authorize_as(client, admin_user)

    response = client.get("/users?is_active=false")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["email"] == "inactive@example.com"


def test_list_users_uses_lightweight_items(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """ユーザー一覧itemに必要な軽量項目だけ含まれることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.get("/users")

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert "version" not in item
    assert "last_login_at" in item
    assert "user_type" in item
    assert "system_roles" in item
    assert "created_by" not in item
    assert "updated_by" not in item


def test_list_users_returns_presigned_avatar_url(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
    monkeypatch,
) -> None:
    """ユーザー一覧でavatar_keyから署名付きURLを返すことを確認する。"""
    from app.routers import users

    monkeypatch.setattr(users, "storage_service", FakeStorageService())
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="avatar@example.com")
    target_user.avatar_key = "users/2.png"
    db.commit()
    authorize_as(client, admin_user)

    response = client.get("/users")

    assert response.status_code == 200
    assert response.json()["items"][1]["avatar_url"] == (
        "https://example.com/users/2.png?signature=test"
    )


def test_list_users_returns_system_roles(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """ユーザー一覧がシステムロールを返すことを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_user(email="role-user@example.com", system_role="system_admin")
    authorize_as(client, admin_user)

    response = client.get("/users")

    assert response.status_code == 200
    assert response.json()["items"][0]["system_roles"] == [
        {"key": "system_admin", "name": "システム管理者"},
    ]
    assert response.json()["items"][1]["system_roles"] == [
        {"key": "system_admin", "name": "システム管理者"},
    ]


def test_list_users_requires_user_read_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """user:read権限がない場合にユーザー一覧取得を拒否する。"""
    normal_user = create_test_user(email="normal@example.com")
    authorize_as(client, normal_user)

    response = client.get("/users")

    assert response.status_code == 403


def test_read_user_returns_user_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """system_adminがユーザー詳細を取得できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com", name="Target User")
    authorize_as(client, admin_user)

    response = client.get(f"/users/{target_user.id}")

    assert response.status_code == 200
    assert response.json() == {
        "id": target_user.id,
        "email": "target@example.com",
        "name": "Target User",
        "version": 1,
        "department": None,
        "position": None,
        "user_type": "internal",
        "avatar_url": "https://example.com/default-avatar.png?signature=test",
        "is_active": True,
        "last_login_at": None,
        "created_by": None,
        "updated_by": None,
        "system_roles": [],
    }


def test_read_user_returns_system_roles(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """ユーザー詳細がシステムロールを返すことを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(
        email="role-detail@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.get(f"/users/{target_user.id}")

    assert response.status_code == 200
    assert response.json()["system_roles"] == [
        {"key": "system_admin", "name": "システム管理者"},
    ]


def test_update_user_updates_user_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """system_adminがユーザーを更新できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="before@example.com", name="Before")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "email": "after@example.com",
            "name": "After",
            "department": "QA",
            "position": "Lead",
            "is_active": False,
            "version": target_user.version,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": target_user.id,
        "email": "after@example.com",
        "name": "After",
        "version": target_user.version + 1,
        "department": "QA",
        "position": "Lead",
        "user_type": "internal",
        "avatar_url": "https://example.com/default-avatar.png?signature=test",
        "is_active": False,
        "last_login_at": None,
        "created_by": None,
        "updated_by": admin_user.id,
        "system_roles": [],
    }


def test_update_user_records_audit_log(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """ユーザー更新時に監査ログを記録することを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="audit-update@example.com", name="Before")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={"name": "After", "version": target_user.version},
    )

    audit_log = db.query(AuditLog).filter_by(event_type="user.updated").one()
    assert response.status_code == 200
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.target_user_id == target_user.id
    assert audit_log.resource_type == "user"
    assert audit_log.resource_id == target_user.id
    assert audit_log.extra_metadata == {"updated_fields": ["name", "version"]}


def test_update_user_replaces_system_roles(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """更新APIがシステムロールを差し替えることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "system_role_keys": ["system_admin"],
        },
    )

    assert response.status_code == 200
    assert response.json()["system_roles"] == [
        {"key": "system_admin", "name": "システム管理者"},
    ]


def test_update_user_updates_user_type(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """更新APIがユーザー区分を変更できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "user_type": "guest",
        },
    )

    assert response.status_code == 200
    assert response.json()["user_type"] == "guest"
    db.refresh(target_user)
    assert target_user.user_type == "guest"


def test_update_user_rejects_guest_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """system_adminを持つユーザーをguestへ変更する操作を拒否する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(
        email="target@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "user_type": "guest",
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "message": "Guest users cannot have system_admin role",
        "code": "BAD_REQUEST",
    }
    db.refresh(target_user)
    assert target_user.user_type == "internal"


def test_update_user_replaces_system_roles_revokes_target_sessions(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """システムロール変更時に対象ユーザーのセッションを失効する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com")
    _, session_id = create_session_token(target_user)
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "system_role_keys": ["system_admin"],
        },
    )

    user_session = UserSessionRepository().get_by_id(db, session_id)
    assert response.status_code == 200
    assert user_session is not None
    assert user_session.revoked_at is not None
    assert user_session.revoked_reason == "permission_changed"
    event_types = {audit.event_type for audit in db.query(AuditLog).all()}
    assert event_types == {"auth.session.revoked", "user.system_roles.changed"}


def test_update_user_clears_system_roles(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """更新APIが空配列指定でシステムロールを外すことを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(
        email="target@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "system_role_keys": [],
        },
    )

    assert response.status_code == 200
    assert response.json()["system_roles"] == []


def test_update_user_name_only_does_not_revoke_target_sessions(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """システムロール変更なしのユーザー更新ではセッションを失効しない。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com")
    _, session_id = create_session_token(target_user)
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "name": "Updated Name",
        },
    )

    user_session = UserSessionRepository().get_by_id(db, session_id)
    assert response.status_code == 200
    assert user_session is not None
    assert user_session.revoked_at is None
    assert user_session.revoked_reason is None


def _pending_password_reset(
    db: Session, user: User, monkeypatch: pytest.MonkeyPatch
) -> tuple[AccountAction, str]:
    """送信をfakeにして、実際に有効な未使用の再設定リンクを作る。"""
    messages: list[OutgoingEmail] = []

    def send(_self: EmailService, message: OutgoingEmail) -> str:
        """トークンをテストプロセス内だけに保持する。"""
        messages.append(message)
        return "test-mail-id"

    monkeypatch.setattr(EmailService, "ensure_available", lambda _self: None)
    monkeypatch.setattr(EmailService, "send", send)
    service = AccountActionService()
    service.request_password_reset(db, user_id=user.id)
    match = re.search(r"#token=([A-Za-z0-9_-]{32,128})", messages[-1].text)
    assert match is not None
    token = match.group(1)
    assert service.inspect(db, token).purpose == "password_reset"
    db.rollback()  # inspectionのUserロックをHTTP操作前に解放する。
    return db.query(AccountAction).filter_by(user_id=user.id).one(), token


@pytest.mark.parametrize(
    "change",
    [
        {"email": "operator-updated@example.com"},
        {"is_active": False},
    ],
)
def test_operator_credentials_update_revokes_sessions_and_pending_links(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, str | bool],
) -> None:
    """運営者の資格情報変更・停止は全ログインと古い復旧リンクを失効する。"""
    admin = create_test_user(email="operator@example.com", system_role="system_admin")
    target = create_test_user(email="recover-target@example.com")
    action, token = _pending_password_reset(db, target, monkeypatch)
    _, first = create_session_token(target)
    _, second = create_session_token(target)
    authorize_as(client, admin)
    version = target.version

    response = client.patch(f"/users/{target.id}", json={"version": version, **change})

    assert response.status_code == 200
    db.expire_all()
    assert target.version == version + 1
    assert action.revoked_at is not None
    for session_id in (first, second):
        session = UserSessionRepository().get_by_id(db, session_id)
        assert session is not None
        assert session.revoked_at is not None
        assert session.revoked_reason == "credentials_changed"
    if change.get("is_active") is False:
        # 再有効化しても、停止前のリンクが復活しない。
        restored = client.patch(
            f"/users/{target.id}",
            json={"version": target.version, "is_active": True},
        )
        assert restored.status_code == 200
    invalid = client.post("/auth/account-actions/inspect", json={"token": token})
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "ACCOUNT_ACTION_INVALID"


def test_operator_cannot_set_password_directly(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """運営者によるパスワード指定は、他の項目も含めて反映せず拒否する。"""
    admin = create_test_user(email="operator@example.com", system_role="system_admin")
    target = create_test_user(email="direct-target@example.com")
    old_hash, old_name, version = target.hashed_password, target.name, target.version
    _, session_id = create_session_token(target)
    authorize_as(client, admin)
    path = f"/users/{target.id}"

    response = client.patch(
        path,
        json={"version": version, "name": "Changed", "password": "Operator-set-2026!"},
    )

    assert response.status_code == 422
    db.expire_all()
    assert (target.hashed_password, target.name) == (old_hash, old_name)
    session = UserSessionRepository().get_by_id(db, session_id)
    assert session is not None
    assert session.revoked_at is None
    # 更新前の画面が送る「変更なし」のnullでは、通常の編集を止めない。
    response = client.patch(
        path, json={"version": version, "name": "Changed", "password": None}
    )
    assert response.status_code == 200
    db.expire_all()
    assert (target.hashed_password, target.name) == (old_hash, "Changed")


@pytest.mark.parametrize("failure_stage", ["sessions", "links"])
def test_operator_credentials_update_failure_rolls_back_entire_change(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    """失効処理の途中で失敗しても資格情報・セッション・リンクを保持する。"""
    from app.routers import users

    admin = create_test_user(email="operator@example.com", system_role="system_admin")
    target = create_test_user(email="rollback-target@example.com")
    old_email, version = target.email, target.version
    action, token = _pending_password_reset(db, target, monkeypatch)
    _, session_id = create_session_token(target)
    authorize_as(client, admin)
    if failure_stage == "sessions":
        revoke = users.user_service.session_service.revoke_user_sessions

        def revoke_then_fail(*args, **kwargs):
            """セッションを変更した直後の障害を模擬する。"""
            revoke(*args, **kwargs)
            raise RuntimeError("test revocation failure")

        monkeypatch.setattr(
            users.user_service.session_service, "revoke_user_sessions", revoke_then_fail
        )
    else:
        revoke_actions = AccountActionRepository.revoke_actions

        def revoke_links_then_fail(*args, **kwargs):
            """リンクまで変更した後の障害を模擬する。"""
            revoke_actions(*args, **kwargs)
            raise RuntimeError("test revocation failure")

        monkeypatch.setattr(
            AccountActionRepository, "revoke_actions", revoke_links_then_fail
        )

    with pytest.raises(RuntimeError, match="test revocation failure"):
        client.patch(
            f"/users/{target.id}",
            json={"version": version, "email": "rollback-updated@example.com"},
        )

    db.expire_all()
    assert target.email == old_email
    assert target.version == version
    assert action.revoked_at is None
    session = UserSessionRepository().get_by_id(db, session_id)
    assert session is not None
    assert session.revoked_at is None
    usable = client.post("/auth/account-actions/inspect", json={"token": token})
    assert usable.status_code == 200


def test_update_user_rejects_invalid_system_role_key(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """存在しないシステムロールkeyでのユーザー更新を拒否する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={
            "version": target_user.version,
            "system_role_keys": ["unknown_role"],
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "message": "Invalid system role key: unknown_role",
        "code": "BAD_REQUEST",
    }


def test_update_user_rejects_stale_version_with_current_user(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """古いversionでのユーザー更新を409で拒否し、最新情報を返す。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="before@example.com", name="Before")
    target_user.name = "Latest"
    target_user.version = 2
    db.commit()
    db.refresh(target_user)
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={"name": "Stale", "version": 1},
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Resource version conflict",
        "code": "VERSION_CONFLICT",
        "current": {
            "id": target_user.id,
            "email": "before@example.com",
            "name": "Latest",
            "version": 2,
            "department": None,
            "position": None,
            "user_type": "internal",
            "avatar_url": None,
            "is_active": True,
            "last_login_at": None,
            "created_by": None,
            "updated_by": None,
            "system_roles": [],
        },
    }


def test_update_user_requires_version(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """ユーザー更新時にversionが必須であることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="target@example.com")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={"name": "Updated"},
    )

    assert response.status_code == 422


def test_update_user_requires_user_update_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """user:update権限がない場合にユーザー更新を拒否する。"""
    normal_user = create_test_user(email="normal@example.com")
    target_user = create_test_user(email="target@example.com")
    authorize_as(client, normal_user)

    response = client.patch(
        f"/users/{target_user.id}",
        json={"name": "Updated", "version": target_user.version},
    )

    assert response.status_code == 403


def test_delete_user_soft_deletes_user_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """system_adminがユーザーを論理削除できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    target_user = create_test_user(email="delete@example.com")
    authorize_as(client, admin_user)

    response = client.delete(f"/users/{target_user.id}")

    assert response.status_code == 204
    db.refresh(target_user)
    assert target_user.deleted_at is not None
    audit_log = db.query(AuditLog).filter_by(event_type="user.deleted").one()
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.target_user_id == target_user.id
    assert audit_log.resource_type == "user"
    assert audit_log.resource_id == target_user.id
    assert audit_log.extra_metadata == {"email": "delete@example.com"}


def test_delete_user_requires_user_delete_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """user:delete権限がない場合にユーザー削除を拒否する。"""
    normal_user = create_test_user(email="normal@example.com")
    target_user = create_test_user(email="target@example.com")
    authorize_as(client, normal_user)

    response = client.delete(f"/users/{target_user.id}")

    assert response.status_code == 403
