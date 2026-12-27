"""プロジェクトAPIのテスト。"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.repositories.rbac import RbacRepository
from app.repositories.session import UserSessionRepository
from tests.fakes.storage import FakeStorageService
from tests.helpers.auth import authorize_as, create_session_token


def get_project_role_id(db: Session, role_key: str) -> int:
    """プロジェクトロールIDを取得する。"""
    role = RbacRepository().get_role_by_key_scope(
        db,
        key=role_key,
        scope="project",
    )
    assert role is not None
    return role.id


def test_create_project_returns_project_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """system_adminがプロジェクトを作成できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    response = client.post(
        "/projects",
        json={
            "project_code": "PRJ-A",
            "name": "Project A",
            "description": "Description A",
            "status": "active",
        },
    )

    assert response.status_code == 201
    assert response.json()["project_code"] == "PRJ-A"
    assert response.json()["name"] == "Project A"
    assert response.json()["description"] == "Description A"
    assert response.json()["status"] == "active"
    assert response.json()["version"] == 1
    assert response.json()["created_by"] == admin_user.id
    assert response.json()["updated_by"] == admin_user.id
    audit_log = db.query(AuditLog).filter_by(event_type="project.created").one()
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.project_id == response.json()["id"]
    assert audit_log.resource_type == "project"
    assert audit_log.resource_id == response.json()["id"]
    assert audit_log.extra_metadata == {
        "name": "Project A",
        "project_code": "PRJ-A",
    }


def test_create_project_requires_project_create_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """project:create権限なしの作成を拒否する。"""
    normal_user = create_test_user(email="normal@example.com")
    authorize_as(client, normal_user)

    response = client.post("/projects", json={"name": "Project A"})

    assert response.status_code == 403


def test_create_project_rejects_duplicate_project_code(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """重複project_codeでのプロジェクト作成を拒否する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_project(project_code="DUP", name="Existing")
    authorize_as(client, admin_user)

    response = client.post(
        "/projects",
        json={
            "project_code": "DUP",
            "name": "Duplicate",
        },
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Project code already exists",
        "code": "DUPLICATE_RESOURCE",
    }


def test_list_projects_returns_all_projects_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """system_adminが全プロジェクト一覧を取得できることを確認。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_project(project_code="PRJ-A", name="Project A")
    create_test_project(project_code="PRJ-B", name="Project B")
    authorize_as(client, admin_user)

    response = client.get("/projects")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["page"] == 1
    assert response.json()["page_size"] == 20
    assert [project["name"] for project in response.json()["items"]] == [
        "Project A",
        "Project B",
    ]


def test_list_projects_refreshes_cookie_when_session_is_near_expiration(
    client: TestClient,
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """プロジェクト一覧取得でも期限が近いセッションのCookieを再発行する。"""
    admin_user = create_test_user(
        email="refresh-projects@example.com",
        system_role="system_admin",
    )
    session_id = authorize_as(client, admin_user)
    user_session = UserSessionRepository().get_by_id(db, session_id)
    assert user_session is not None
    previous_expires_at = datetime.now(UTC) + timedelta(minutes=5)
    user_session.expires_at = previous_expires_at
    db.commit()
    access_token = create_access_token(
        subject=admin_user.email,
        session_id=session_id,
        expires_at=previous_expires_at,
    )
    client.cookies.set(settings.auth_cookie_name, access_token)

    response = client.get("/projects")

    assert response.status_code == 200
    assert settings.auth_cookie_name in response.headers["set-cookie"]
    db.refresh(user_session)
    assert user_session.expires_at > previous_expires_at


def test_list_projects_returns_joined_projects_for_project_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """所属プロジェクトのみ取得できることを確認する。"""
    user = create_test_user(email="member@example.com")
    joined_project = create_test_project(project_code="JOINED", name="Joined")
    create_test_project(project_code="NOT-JOINED", name="Not Joined")
    assign_project_role(user=user, project=joined_project, role_key="viewer")
    authorize_as(client, user)

    response = client.get("/projects")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["id"] == joined_project.id
    assert response.json()["items"][0]["project_code"] == "JOINED"
    assert response.json()["items"][0]["name"] == "Joined"
    assert "version" not in response.json()["items"][0]


def test_list_projects_paginates_projects_for_system_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """プロジェクト一覧がページングされることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_project(project_code="PRJ-A", name="Project A")
    create_test_project(project_code="PRJ-B", name="Project B")
    authorize_as(client, admin_user)

    response = client.get("/projects?page=2&page_size=1")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["page"] == 2
    assert response.json()["page_size"] == 1
    assert response.json()["items"][0]["project_code"] == "PRJ-B"


def test_list_projects_searches_projects(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """プロジェクト一覧がproject_code/name/descriptionで検索できることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_project(
        project_code="SYNC",
        name="Syncnesto",
        description="Backend project",
    )
    create_test_project(
        project_code="OTHER",
        name="Other",
        description="Other project",
    )
    authorize_as(client, admin_user)

    response = client.get("/projects?q=Backend")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["project_code"] == "SYNC"


def test_list_project_member_users_returns_project_members(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    monkeypatch,
) -> None:
    """プロジェクト所属ユーザー検索が所属メンバーのみ返すことを確認する。"""
    from app.routers import projects

    monkeypatch.setattr(projects, "storage_service", FakeStorageService())
    current_user = create_test_user(email="current@example.com")
    target_user = create_test_user(email="target@example.com", name="Target User")
    non_member = create_test_user(email="non-member@example.com", name="Target User")
    project = create_test_project(project_code="MEMBERS", name="Members")
    assign_project_role(user=current_user, project=project, role_key="viewer")
    assign_project_role(user=target_user, project=project, role_key="member")
    authorize_as(client, current_user)

    response = client.get(f"/projects/{project.id}/member-users?q=target")

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {
                "id": target_user.id,
                "email": "target@example.com",
                "name": "Target User",
                "avatar_url": "https://example.com/default-avatar.png?signature=test",
                "user_type": "internal",
                "is_active": True,
            }
        ]
    }
    assert non_member.id != response.json()["items"][0]["id"]


def test_list_project_member_users_requires_project_read_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """プロジェクト未参加ユーザーの所属ユーザー検索を拒否する。"""
    user = create_test_user(email="outsider@example.com")
    project = create_test_project(project_code="MEMBERS", name="Members")
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}/member-users")

    assert response.status_code == 403


def test_list_project_member_candidates_returns_non_member_active_users(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    monkeypatch,
    db: Session,
) -> None:
    """project_adminが追加可能な有効ユーザー候補を検索できることを確認する。"""
    from app.routers import projects

    monkeypatch.setattr(projects, "storage_service", FakeStorageService())
    admin_user = create_test_user(email="project-admin@example.com")
    existing_member = create_test_user(
        email="existing-target@example.com",
        name="Target Existing",
    )
    candidate = create_test_user(
        email="candidate-target@example.com",
        name="Target Candidate",
    )
    inactive_candidate = create_test_user(
        email="inactive-target@example.com",
        name="Target Inactive",
    )
    inactive_candidate.is_active = False
    project = create_test_project(project_code="CANDIDATE", name="Candidate")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    assign_project_role(user=existing_member, project=project, role_key="member")
    db.commit()
    authorize_as(client, admin_user)

    response = client.get(f"/projects/{project.id}/member-candidates?q=target")

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {
                "id": candidate.id,
                "email": "candidate-target@example.com",
                "name": "Target Candidate",
                "avatar_url": "https://example.com/default-avatar.png?signature=test",
                "user_type": "internal",
                "is_active": True,
            }
        ]
    }


def test_list_project_member_candidates_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """viewerの追加候補ユーザー検索を拒否する。"""
    viewer = create_test_user(email="viewer@example.com")
    project = create_test_project(project_code="CANDIDATE", name="Candidate")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)

    response = client.get(f"/projects/{project.id}/member-candidates")

    assert response.status_code == 403


def test_list_projects_filters_by_status(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """プロジェクト一覧がstatusで絞り込みできることを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    create_test_project(project_code="ACTIVE", name="Active", status="active")
    create_test_project(project_code="ARCHIVED", name="Archived", status="archived")
    authorize_as(client, admin_user)

    response = client.get("/projects?status=archived")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["project_code"] == "ARCHIVED"


def test_read_project_allows_project_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """viewerが所属プロジェクトを取得できることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(
        project_code="READ",
        name="Readable",
        status="active",
    )
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}")

    assert response.status_code == 200
    assert response.json()["project_code"] == "READ"
    assert response.json()["name"] == "Readable"
    assert response.json()["status"] == "active"
    assert response.json()["version"] == project.version
    assert "created_at" in response.json()
    assert "updated_at" in response.json()


def test_read_project_rejects_non_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """未所属ユーザーのプロジェクト取得を拒否する。"""
    user = create_test_user(email="outsider@example.com")
    project = create_test_project(name="Secret")
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}")

    assert response.status_code == 403


def test_read_current_project_role_returns_project_role_for_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """プロジェクトメンバーの対象プロジェクト内ロールを返すことを確認する。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}/me")

    assert response.status_code == 200
    assert response.json() == {
        "project_id": project.id,
        "role": {"key": "manager", "name": "マネージャー"},
        "is_system_admin": False,
    }


def test_read_current_project_role_rejects_operator_without_project_role(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """運営者でもProject所属がなければ拒否する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    project = create_test_project(name="Project")
    authorize_as(client, admin_user)

    response = client.get(f"/projects/{project.id}/me")

    assert response.status_code == 403


def test_read_current_project_role_returns_both_for_system_admin_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """system_adminがプロジェクトロールも持つ場合は両方返すことを確認する。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    authorize_as(client, admin_user)

    response = client.get(f"/projects/{project.id}/me")

    assert response.status_code == 200
    assert response.json() == {
        "project_id": project.id,
        "role": {"key": "project_admin", "name": "プロジェクト管理者"},
        "is_system_admin": False,
    }


def test_read_current_project_role_rejects_non_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """未参加かつsystem_adminでないユーザーの対象プロジェクト内ロール取得を拒否する。"""
    user = create_test_user(email="outsider@example.com")
    project = create_test_project(name="Project")
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}/me")

    assert response.status_code == 403


def test_read_current_project_role_does_not_reveal_project_existence(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """存在しない案件と参加していない案件に、同じ応答を返す。"""
    admin_user = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    authorize_as(client, admin_user)

    project = create_test_project(name="Hidden")

    responses = [client.get(f"/projects/{value}/me") for value in (999, project.id)]

    assert [response.status_code for response in responses] == [403, 403]
    assert responses[0].json() == responses[1].json()


def test_read_current_project_role_requires_authentication(
    client: TestClient,
    create_test_project: Callable[..., Project],
) -> None:
    """未認証の対象プロジェクト内ロール取得を拒否する。"""
    project = create_test_project(name="Project")

    response = client.get(f"/projects/{project.id}/me")

    assert response.status_code == 401


def test_update_project_allows_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """project_adminがプロジェクトを更新できることを確認する。"""
    user = create_test_user(email="admin@example.com")
    project = create_test_project(name="Before")
    assign_project_role(user=user, project=project, role_key="project_admin")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}",
        json={
            "project_code": "AFTER",
            "name": "After",
            "description": None,
            "status": "archived",
            "start_date": "2026-05-01",
            "end_date": "2026-05-31",
            "version": project.version,
        },
    )

    assert response.status_code == 200
    assert response.json()["project_code"] == "AFTER"
    assert response.json()["name"] == "After"
    assert response.json()["description"] is None
    assert response.json()["status"] == "archived"
    assert response.json()["start_date"] == "2026-05-01"
    assert response.json()["end_date"] == "2026-05-31"
    assert response.json()["version"] == project.version + 1
    assert response.json()["updated_by"] == user.id
    audit_log = db.query(AuditLog).filter_by(event_type="project.updated").one()
    assert audit_log.actor_user_id == user.id
    assert audit_log.project_id == project.id
    assert audit_log.resource_type == "project"
    assert audit_log.resource_id == project.id
    assert audit_log.extra_metadata["updated_fields"] == [
        "description",
        "end_date",
        "name",
        "project_code",
        "start_date",
        "status",
        "version",
    ]


def test_update_project_rejects_stale_version_with_current_project(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """古いversionでのプロジェクト更新を409で拒否し、最新情報を返す。"""
    user = create_test_user(email="admin@example.com")
    project = create_test_project(name="Current")
    assign_project_role(user=user, project=project, role_key="project_admin")
    project.name = "Latest"
    project.version = 2
    db.commit()
    db.refresh(project)
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}",
        json={"name": "Stale Update", "version": 1},
    )

    assert response.status_code == 409
    assert response.json()["message"] == "Resource version conflict"
    assert response.json()["code"] == "VERSION_CONFLICT"
    assert response.json()["current"]["id"] == project.id
    assert response.json()["current"]["project_code"] == project.project_code
    assert response.json()["current"]["name"] == "Latest"
    assert response.json()["current"]["description"] == "Project Description"
    assert response.json()["current"]["version"] == 2


def test_update_project_requires_version(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """プロジェクト更新時にversionが必須であることを確認する。"""
    user = create_test_user(email="admin@example.com")
    project = create_test_project(name="Before")
    assign_project_role(user=user, project=project, role_key="project_admin")
    authorize_as(client, user)

    response = client.patch(f"/projects/{project.id}", json={"name": "After"})

    assert response.status_code == 422


def test_update_project_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """viewerのプロジェクト更新を拒否する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}",
        json={"name": "After", "version": project.version},
    )

    assert response.status_code == 403


def test_delete_project_allows_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """project_adminがプロジェクトを論理削除できることを確認。"""
    user = create_test_user(email="admin@example.com")
    project = create_test_project(name="Delete")
    assign_project_role(user=user, project=project, role_key="project_admin")
    authorize_as(client, user)

    response = client.delete(f"/projects/{project.id}")

    assert response.status_code == 204
    db.refresh(project)
    assert project.deleted_at is not None
    assert project.updated_by == user.id
    audit_log = db.query(AuditLog).filter_by(event_type="project.deleted").one()
    assert audit_log.actor_user_id == user.id
    assert audit_log.project_id == project.id
    assert audit_log.resource_type == "project"
    assert audit_log.resource_id == project.id
    assert audit_log.extra_metadata == {
        "name": "Delete",
        "project_code": project.project_code,
    }


def test_add_project_member_allows_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """project_adminがメンバーを追加できることを確認する。"""
    admin_user = create_test_user(email="project-admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    authorize_as(client, admin_user)

    response = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": target_user.id, "role_key": "member"},
    )

    assert response.status_code == 201
    assert response.json()["user_id"] == target_user.id
    assert response.json()["role"] == {"key": "member", "name": "メンバー"}
    audit_log = db.query(AuditLog).filter_by(event_type="project_member.added").one()
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.target_user_id == target_user.id
    assert audit_log.project_id == project.id
    assert audit_log.resource_type == "project_member"
    assert audit_log.resource_id == response.json()["id"]
    assert audit_log.extra_metadata == {"role_key": "member"}


def test_add_project_member_preserves_identity_sessions(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """案件所属の追加で、他組織でも共用するIdentityセッションを保持する。"""
    admin_user = create_test_user(email="project-admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    _, session_id = create_session_token(target_user)
    authorize_as(client, admin_user)

    response = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": target_user.id, "role_key": "member"},
    )

    user_session = UserSessionRepository().get_by_id(db, session_id)
    assert response.status_code == 201
    assert user_session is not None
    assert user_session.revoked_at is None
    event_types = {audit.event_type for audit in db.query(AuditLog).all()}
    assert event_types == {"project_member.added"}


def test_add_project_member_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """viewerのメンバー追加を拒否する。"""
    viewer = create_test_user(email="viewer@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)

    response = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": target_user.id, "role_key": "member"},
    )

    assert response.status_code == 403


def test_add_project_member_rejects_invalid_role_key(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """存在しないrole_keyでのメンバー追加を拒否する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    authorize_as(client, admin_user)

    response = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": target_user.id, "role_key": "unknown_role"},
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Project role not found",
        "code": "NOT_FOUND",
    }


def test_list_project_members_allows_project_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """viewerがメンバー一覧を取得できることを確認する。"""
    viewer = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    member = assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)

    response = client.get(f"/projects/{project.id}/members")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": member.id,
            "project_id": project.id,
            "user_id": viewer.id,
            "role": {"key": "viewer", "name": "閲覧者"},
            "version": 1,
        }
    ]


def test_update_project_member_allows_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """project_adminがメンバーロールを変更できることを確認。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    member = assign_project_role(user=target_user, project=project, role_key="viewer")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/projects/{project.id}/members/{target_user.id}",
        json={"role_key": "member", "version": member.version},
    )

    assert response.status_code == 200
    assert response.json()["id"] == member.id
    assert response.json()["role"] == {"key": "member", "name": "メンバー"}
    assert response.json()["version"] == member.version + 1


def test_update_project_member_preserves_identity_sessions(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """案件Role変更は認可で即時反映し、共有Identityセッションを保持する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    member = assign_project_role(user=target_user, project=project, role_key="viewer")
    _, session_id = create_session_token(target_user)
    authorize_as(client, admin_user)

    response = client.patch(
        f"/projects/{project.id}/members/{target_user.id}",
        json={"role_key": "member", "version": member.version},
    )

    user_session = UserSessionRepository().get_by_id(db, session_id)
    assert response.status_code == 200
    assert user_session is not None
    assert user_session.revoked_at is None
    audit_log = (
        db.query(AuditLog).filter_by(event_type="project_member.role_changed").one()
    )
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.target_user_id == target_user.id
    assert audit_log.project_id == project.id
    assert audit_log.resource_type == "project_member"
    assert audit_log.resource_id == member.id
    assert audit_log.extra_metadata == {
        "before_role_key": "viewer",
        "after_role_key": "member",
    }
    assert db.query(AuditLog).filter_by(event_type="auth.session.revoked").count() == 0


def test_update_project_member_rejects_stale_version_with_current_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """古いversionでのメンバー更新を409で拒否し、最新情報を返す。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    member = assign_project_role(user=target_user, project=project, role_key="viewer")
    manager_role_id = get_project_role_id(db, "manager")
    member.role_id = manager_role_id
    member.version = 2
    db.commit()
    db.refresh(member)
    authorize_as(client, admin_user)

    response = client.patch(
        f"/projects/{project.id}/members/{target_user.id}",
        json={"role_key": "member", "version": 1},
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Resource version conflict",
        "code": "VERSION_CONFLICT",
        "current": {
            "id": member.id,
            "project_id": project.id,
            "user_id": target_user.id,
            "role": {
                "key": "manager",
                "name": "マネージャー",
            },
            "version": 2,
        },
    }


def test_update_project_member_requires_version(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """メンバー更新時にversionが必須であることを確認する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    assign_project_role(user=target_user, project=project, role_key="viewer")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/projects/{project.id}/members/{target_user.id}",
        json={"role_key": "member"},
    )

    assert response.status_code == 422


def test_update_project_member_rejects_invalid_role_key(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """存在しないrole_keyでのメンバー更新を拒否する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    member = assign_project_role(user=target_user, project=project, role_key="viewer")
    authorize_as(client, admin_user)

    response = client.patch(
        f"/projects/{project.id}/members/{target_user.id}",
        json={"role_key": "unknown_role", "version": member.version},
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Project role not found",
        "code": "NOT_FOUND",
    }


def test_update_project_member_rejects_demoting_last_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """最後のproject_adminを降格する操作を拒否する。"""
    admin_user = create_test_user(email="admin@example.com")
    project = create_test_project(name="Project")
    member = assign_project_role(
        user=admin_user,
        project=project,
        role_key="project_admin",
    )
    authorize_as(client, admin_user)

    response = client.patch(
        f"/projects/{project.id}/members/{admin_user.id}",
        json={"role_key": "member", "version": member.version},
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "At least one project admin is required",
        "code": "LAST_PROJECT_ADMIN_REQUIRED",
    }


def test_remove_project_member_allows_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """project_adminがメンバーを削除できることを確認する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    member = assign_project_role(user=target_user, project=project, role_key="viewer")
    member_id = member.id
    authorize_as(client, admin_user)

    response = client.delete(f"/projects/{project.id}/members/{target_user.id}")

    assert response.status_code == 204
    db.expire_all()
    assert db.get(ProjectMember, member_id) is None
    audit_log = db.query(AuditLog).filter_by(event_type="project_member.removed").one()
    assert audit_log.actor_user_id == admin_user.id
    assert audit_log.target_user_id == target_user.id
    assert audit_log.project_id == project.id
    assert audit_log.resource_type == "project_member"
    assert audit_log.resource_id == member_id
    assert audit_log.extra_metadata == {"role_key": "viewer"}


def test_remove_project_member_rejects_removing_last_project_admin(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """最後のproject_adminを削除する操作を拒否する。"""
    admin_user = create_test_user(email="admin@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    authorize_as(client, admin_user)

    response = client.delete(f"/projects/{project.id}/members/{admin_user.id}")

    assert response.status_code == 409
    assert response.json() == {
        "message": "At least one project admin is required",
        "code": "LAST_PROJECT_ADMIN_REQUIRED",
    }


def test_remove_project_member_preserves_identity_sessions(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """案件所属の削除で、他組織でも共用するIdentityセッションを保持する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    assign_project_role(user=target_user, project=project, role_key="viewer")
    _, session_id = create_session_token(target_user)
    authorize_as(client, admin_user)

    response = client.delete(f"/projects/{project.id}/members/{target_user.id}")

    user_session = UserSessionRepository().get_by_id(db, session_id)
    assert response.status_code == 204
    assert user_session is not None
    assert user_session.revoked_at is None


def test_remove_project_member_allows_readding_same_user(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """物理削除後に同じユーザーを再追加できることを確認する。"""
    admin_user = create_test_user(email="admin@example.com")
    target_user = create_test_user(email="target@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=admin_user, project=project, role_key="project_admin")
    assign_project_role(user=target_user, project=project, role_key="viewer")
    authorize_as(client, admin_user)

    delete_response = client.delete(f"/projects/{project.id}/members/{target_user.id}")
    create_response = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": target_user.id, "role_key": "member"},
    )

    assert delete_response.status_code == 204
    assert create_response.status_code == 201
    assert create_response.json()["role"] == {"key": "member", "name": "メンバー"}


def test_project_navigation_settings_are_scoped_and_versioned(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    db: Session,
) -> None:
    """案件設定だけを変更し、閲覧・別テナント・競合・不正メニューを区別する。"""
    from app.models.tenant import Tenant

    admin = create_test_user(email="navigation-admin@example.com")
    viewer = create_test_user(email="navigation-viewer@example.com")
    project = create_test_project()
    foreign = create_test_project()
    tenant = Tenant(name="Other navigation tenant", slug="other-navigation-tenant")
    db.add(tenant)
    db.flush()
    foreign.tenant_id = tenant.id
    db.commit()

    assign_project_role(user=admin, project=project, role_key="project_admin")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, admin)
    path = f"/projects/{project.id}"
    start = client.get(path).json()
    assert start["navigation"] is None
    keys = [
        "overview",
        "requirements",
        "design",
        "planning",
        "tasks",
        "tests",
        "documents",
    ]
    items = [
        {
            "key": key,
            "placement": {"tasks": "hidden", "tests": "overflow"}.get(key, "primary"),
        }
        for key in keys
    ]
    settings = {
        "items": items,
        "requirements_view": "fixed-approvals",
        "tests_view": "test-cases",
    }
    saved = client.patch(
        path, json={"version": start["version"], "navigation": settings}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["navigation"] == settings
    assert client.get(path).json()["navigation"] == settings
    assert (
        client.patch(
            path, json={"version": start["version"], "navigation": None}
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/projects/{foreign.id}",
            json={"version": foreign.version, "navigation": settings},
        ).status_code
        == 403
    )

    version = saved.json()["version"]
    for invalid_items in (
        [{**items[0], "placement": "hidden"}, *items[1:]],
        [items[1], items[0], *items[2:]],
        [*items[:-1], items[-2]],
        [*items[:-1], {"key": "unknown", "placement": "primary"}],
    ):
        result = client.patch(
            path,
            json={
                "version": version,
                "navigation": {**settings, "items": invalid_items},
            },
        )
        assert result.status_code == 422, result.text

    authorize_as(client, viewer)
    assert client.get(path).json()["navigation"] == settings
    assert client.get(f"{path}/tasks").status_code == 200
    assert (
        client.patch(path, json={"version": version, "navigation": None}).status_code
        == 403
    )
    authorize_as(client, admin)
    reset = client.patch(path, json={"version": version, "navigation": None})
    assert reset.status_code == 200 and reset.json()["navigation"] is None
