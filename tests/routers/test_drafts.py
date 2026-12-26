"""下書き保存APIのテスト。"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.draft import Draft
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.draft import DraftService
from tests.helpers.auth import authorize_as


def test_upsert_and_list_drafts(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """下書きを作成・更新・一覧取得できることを確認する。"""
    user = create_test_user(email="draft@example.com")
    authorize_as(client, user)

    create_response = client.put(
        "/drafts/requirements:items:create:1",
        json={
            "resource_type": "requirement",
            "project_id": None,
            "schema_version": 1,
            "content": {"title": "ログイン要件"},
        },
    )

    assert create_response.status_code == 200
    body = create_response.json()
    assert body["owner_user_id"] == user.id
    assert body["scope_key"] == "requirements:items:create:1"
    assert body["content"] == {"title": "ログイン要件"}
    assert body["version"] == 1

    update_response = client.put(
        "/drafts/requirements:items:create:1",
        json={
            "resource_type": "requirement",
            "schema_version": 1,
            "content": {"title": "ログイン要件2"},
            "version": body["version"],
        },
    )

    assert update_response.status_code == 200
    assert update_response.json()["content"] == {"title": "ログイン要件2"}
    assert update_response.json()["version"] == 2

    list_response = client.get("/drafts?resource_type=requirement")

    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert list_response.json()["items"][0]["id"] == body["id"]


def test_upsert_draft_rejects_stale_version(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """古いversionでの下書き更新を409で拒否する。"""
    user = create_test_user(email="draft-conflict@example.com")
    authorize_as(client, user)
    client.put(
        "/drafts/tasks:create:1",
        json={
            "resource_type": "task",
            "schema_version": 1,
            "content": {"title": "Task"},
        },
    )

    response = client.put(
        "/drafts/tasks:create:1",
        json={
            "resource_type": "task",
            "schema_version": 1,
            "content": {"title": "Stale"},
            "version": 999,
        },
    )

    assert response.status_code == 409
    assert response.json()["code"] == "VERSION_CONFLICT"
    assert response.json()["current"]["version"] == 1


def test_read_draft_hides_other_user_draft(
    client: TestClient,
    create_test_user: Callable[..., User],
) -> None:
    """他ユーザーの下書きは取得できないことを確認する。"""
    owner = create_test_user(email="draft-owner@example.com")
    other = create_test_user(email="draft-other@example.com")
    authorize_as(client, owner)
    create_response = client.put(
        "/drafts/requirements:documents:create:1",
        json={
            "resource_type": "requirement_document",
            "schema_version": 1,
            "content": {"title": "Doc"},
        },
    )

    authorize_as(client, other)
    response = client.get(f"/drafts/{create_response.json()['id']}")

    assert response.status_code == 404


def test_upsert_draft_requires_project_read_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """project_id付き下書きはプロジェクト閲覧権限を要求する。"""
    member = create_test_user(email="draft-member@example.com")
    outsider = create_test_user(email="draft-outsider@example.com")
    project = create_test_project(name="Draft Project")
    assign_project_role(user=member, project=project, role_key="viewer")

    authorize_as(client, member)
    allowed_response = client.put(
        "/drafts/requirements:documents:create:1",
        json={
            "resource_type": "requirement_document",
            "project_id": project.id,
            "schema_version": 1,
            "content": {"title": "Doc"},
        },
    )

    assert allowed_response.status_code == 200

    authorize_as(client, outsider)
    denied_response = client.put(
        "/drafts/requirements:documents:create:1",
        json={
            "resource_type": "requirement_document",
            "project_id": project.id,
            "schema_version": 1,
            "content": {"title": "Doc"},
        },
    )

    assert denied_response.status_code == 403


def test_conditional_write_rejects_replacement_and_stale_delete(
    client, create_test_user
):
    """先着した版と、削除後に同じ名前・版で作り直した別IDを保護する。"""
    authorize_as(client, create_test_user())
    url = "/drafts/conditional/requirements:items:create:1"
    new = {
        "resource_type": "requirement",
        "content": {"title": "初版"},
        "draft_id": None,
        "version": None,
    }
    response = client.put(url, json=new)
    assert response.status_code == 200
    first = response.json()
    draft_id = first["id"]
    delete = f"/drafts/conditional/by-id/{draft_id}"
    change = dict(new, draft_id=draft_id, version=1, content={"title": "別端末の変更"})
    for invalid in (
        dict(change, version=None),
        dict(change, draft_id=None),
        dict(change, version=0),
        {"resource_type": "requirement", "content": {}},
    ):
        assert client.put(url, json=invalid).status_code == 422
    assert client.delete(delete).status_code == 422
    assert client.put(url, json=dict(new, content={"title": "遅延"})).status_code == 409
    assert client.get(f"/drafts/{draft_id}").json() == first
    assert client.put(url + "x", json=change).status_code == 409
    assert client.put(url, json=dict(change, resource_id=10)).status_code == 409
    updated = client.put(url, json=change)
    assert updated.status_code == 200
    assert updated.json()["version"] == 2
    assert updated.json()["content"] == change["content"]
    assert client.put(url, json=change).status_code == 409
    assert client.delete(delete + "?version=1").status_code == 409
    assert client.get(f"/drafts/{draft_id}").json() == updated.json()
    assert client.delete(delete + "?version=2").status_code == 204
    assert client.put(url, json=change).status_code == 409
    replacement = client.put(url, json=new).json()
    assert replacement["id"] != draft_id and replacement["version"] == 1
    assert client.put(url, json=change).status_code == 409
    assert client.delete(delete + "?version=1").status_code == 409
    assert client.get("/drafts").json()["items"] == [replacement]


def test_conditional_draft_checks_owner_and_original_project(
    client, db, create_test_user, create_test_project, assign_project_role
):
    """所有者の変更やリクエストの案件省略では元の閲覧権限を代替できない。"""
    owner = create_test_user(email="owner-draft@example.com")
    other = create_test_user(email="other-draft@example.com")
    project = create_test_project()
    link = assign_project_role(user=owner, project=project, role_key="viewer")
    url = "/drafts/conditional/scope"
    new = {
        "resource_type": "requirement",
        "project_id": project.id,
        "content": {"title": "非公開"},
        "draft_id": None,
        "version": None,
    }
    authorize_as(client, owner)
    first = client.put(url, json=new).json()
    remove = f"/drafts/conditional/by-id/{first['id']}?version=1"
    change = dict(new, draft_id=first["id"], version=1, project_id=None, content={})
    assert client.put(url, json=change).status_code == 409
    authorize_as(client, other)
    assert client.put(url, json=new).status_code == 403
    for response in (client.put(url, json=change), client.delete(remove)):
        assert response.status_code == 409
        assert response.json()["current"] == {}
    db.delete(link)
    db.commit()
    authorize_as(client, owner)
    assert client.put(url, json=change).status_code == 403
    assert client.delete(remove).status_code == 403
    db.expire_all()
    stored = db.get(Draft, first["id"])
    assert stored.version == 1 and stored.content == first["content"]


def test_delete_expired_drafts_deletes_only_expired_rows(
    create_test_user: Callable[..., User],
    db: Session,
) -> None:
    """期限切れ下書きだけを削除する。"""
    user = create_test_user(email="draft-expired@example.com")
    now = datetime.now(UTC)
    expired = Draft(
        owner_user_id=user.id,
        scope_key="expired",
        resource_type="requirement",
        schema_version=1,
        content={"title": "expired"},
        expires_at=now - timedelta(seconds=1),
    )
    active = Draft(
        owner_user_id=user.id,
        scope_key="active",
        resource_type="requirement",
        schema_version=1,
        content={"title": "active"},
        expires_at=now + timedelta(days=1),
    )
    db.add_all([expired, active])
    db.commit()

    deleted_count = DraftService().delete_expired_drafts(db, now=now)

    assert deleted_count == 1
    assert db.query(Draft).filter(Draft.scope_key == "expired").first() is None
    assert db.query(Draft).filter(Draft.scope_key == "active").first() is not None


def test_conflict_does_not_return_draft_after_leaving_project(
    client: TestClient,
    db: Session,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """案件を外れた後は、版の競合を使っても保存済みの内容を取り出せない。"""
    user = create_test_user(email="left-project@example.com")
    project = create_test_project()
    member = assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)
    body = {
        "resource_type": "requirement",
        "project_id": project.id,
        "schema_version": 1,
        "content": {"title": "案件の下書き"},
    }
    assert client.put("/drafts/left:1", json=body).status_code == 200
    db.delete(member)
    db.commit()

    response = client.put(
        "/drafts/left:1", json=body | {"project_id": None, "version": 99}
    )

    assert response.status_code == 403
    assert "案件の下書き" not in response.text


def test_draft_size_and_count_are_limited(
    client: TestClient,
    db: Session,
    create_test_user: Callable[..., User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上限を超える新規保存だけを拒否し、期限切れは件数に含めない。"""
    monkeypatch.setattr("app.services.draft.MAX_DRAFTS_PER_USER", 2)
    authorize_as(client, create_test_user(email="many-drafts@example.com"))

    def save(key: str, text: str = "本文") -> int:
        body = {"resource_type": "requirement", "content": {"text": text}}
        return client.put(f"/drafts/{key}", json=body).status_code

    assert [save("a"), save("b"), save("c"), save("a")] == [200, 200, 400, 200]
    assert save("a", "x" * 2_000_000) == 400
    db.query(Draft).filter(Draft.scope_key == "b").update(
        {"expires_at": datetime.now(UTC) - timedelta(days=1)}
    )
    db.commit()
    assert save("c") == 200
