"""ToDo：既定値・並び順・完了・担当の制約・関連・タスク昇格・ゲスト非公開。"""

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.models.task import Task
from app.models.todo import TodoLink
from app.models.user import UserType
from tests.helpers.auth import authorize_as


@pytest.fixture
def todo(client, db, create_test_user, create_test_project, assign_project_role):
    project = create_test_project()
    users = {}
    for key, role in (
        ("member", "member"),
        ("mate", "member"),
        ("viewer", "viewer"),
        ("guest", "viewer"),
    ):
        user = create_test_user(email=f"{key}@example.com", name=key)
        assign_project_role(user=user, project=project, role_key=role)
        users[key] = user
    users["guest"].user_type = UserType.GUEST
    db.commit()
    base = f"/projects/{project.id}"

    def as_(key: str):
        authorize_as(client, users[key])
        return client

    return project, users, base, as_


def test_quick_add_order_counts_and_completion(todo):
    """担当は自分、期限なしで登録。未完了を先に期限の近い順。完了は2値で切り替える。"""
    _, users, base, as_ = todo
    client = as_("member")
    later = client.post(base + "/todos", json={"title": "後で"}).json()
    assert later["assignee"]["id"] == users["member"].id and later["due_date"] is None
    soon = client.post(
        base + "/todos",
        json={
            "title": "期限切れ",
            "due_date": (date.today() - timedelta(days=1)).isoformat(),
        },
    ).json()
    assert soon["is_overdue"] is True
    done = client.patch(
        base + f"/todos/{later['id']}", json={"version": 1, "is_done": True}
    ).json()
    assert done["is_done"] is True and done["completed_by"]["id"] == users["member"].id
    listed = client.get(base + "/todos").json()
    assert [row["id"] for row in listed["items"]] == [soon["id"], later["id"]]
    assert (listed["open_count"], listed["done_count"], listed["total"]) == (1, 1, 2)
    assert client.get(base + "/todos", params={"state": "open"}).json()["total"] == 1
    reopened = client.patch(
        base + f"/todos/{later['id']}", json={"version": 2, "is_done": False}
    ).json()
    assert reopened["completed_at"] is None and reopened["completed_by"] is None
    stale = client.patch(
        base + f"/todos/{later['id']}", json={"version": 2, "note": "x"}
    )
    assert stale.status_code == 409
    assert client.get(base + "/todos", params={"assignee": "me"}).json()["total"] == 2
    assert (
        as_("mate").get(base + "/todos", params={"assignee": "me"}).json()["total"] == 0
    )


def test_assignee_permissions_and_guest_exclusion(
    todo, create_test_user, create_test_project
):
    """担当は案件の社内メンバーだけ。閲覧者は閲覧のみ、ゲスト種別には公開しない。"""
    _, users, base, as_ = todo
    outsider = create_test_user(email="outsider@example.com")
    client = as_("member")
    for assignee in (outsider.id, users["guest"].id):
        response = client.post(
            base + "/todos", json={"title": "x", "assignee_id": assignee}
        )
        assert response.status_code == 400
    item = client.post(
        base + "/todos", json={"title": "x", "assignee_id": users["mate"].id}
    ).json()
    viewer = as_("viewer")
    assert viewer.get(base + "/todos").json()["total"] == 1
    assert viewer.post(base + "/todos", json={"title": "x"}).status_code == 403
    assert (
        viewer.patch(
            base + f"/todos/{item['id']}", json={"version": 1, "is_done": True}
        ).status_code
        == 403
    )
    assert as_("guest").get(base + "/todos").status_code == 403
    other = create_test_project(project_code="OTHER", name="別案件")
    client = as_("member")
    assert client.get(f"/projects/{other.id}/todos").status_code == 403
    assert (
        client.patch(
            f"/projects/{other.id}/todos/{item['id']}",
            json={"version": 1, "title": "x"},
        ).status_code
        == 403
    )


def test_links_and_promotion_to_task(todo, db, create_test_task):
    """タスク詳細のToDoを関連で絞り込み、昇格は起票・関連・完了を同時に確定する。"""
    project, users, base, as_ = todo
    task = create_test_task(project=project, title="親タスク")
    client = as_("member")
    linked = client.post(
        base + "/todos",
        json={"title": "作業前の確認", "link": {"kind": "task", "id": str(task.id)}},
    )
    assert linked.status_code == 201, linked.text
    assert (
        client.post(
            base + "/todos",
            json={"title": "x", "link": {"kind": "task", "id": "999999"}},
        ).status_code
        == 400
    )
    client.post(base + "/todos", json={"title": "無関係"})
    filtered = client.get(
        base + "/todos", params={"target_kind": "task", "target_id": str(task.id)}
    ).json()
    assert [row["title"] for row in filtered["items"]] == ["作業前の確認"]

    item = client.post(
        base + "/todos",
        json={
            "title": "仕様を確認する",
            "note": "補足",
            "due_date": date.today().isoformat(),
        },
    ).json()
    promoted = client.post(
        base + f"/todos/{item['id']}/promote-to-task", json={"version": 1}
    )
    assert promoted.status_code == 201, promoted.text
    body = promoted.json()
    created = db.get(Task, body["task_id"])
    assert (created.title, created.description, created.assignee_id) == (
        "仕様を確認する",
        "補足",
        users["member"].id,
    )
    assert body["todo"]["is_done"] is True
    assert {
        (link["kind"], link["relation_type"]) for link in body["todo"]["links"]
    } == {("task", "promoted_task")}
    again = client.post(
        base + f"/todos/{item['id']}/promote-to-task",
        json={"version": body["todo"]["version"]},
    )
    assert again.status_code == 409


def test_todo_from_qa_and_trash_restore(todo, db):
    """Q&AからToDoを作ると関連を残す。削除したToDoはごみ箱から復元できる。"""
    _, users, base, as_ = todo
    client = as_("member")
    qa_item = client.post(base + "/qa-items", json={"title": "回答催促"}).json()
    response = client.post(base + f"/qa-items/{qa_item['id']}/todos", json={})
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["title"] == "QA-1 回答催促"
    assert created["links"] == [
        {
            "kind": "qa_item",
            "id": str(qa_item["id"]),
            "container_id": None,
            "relation_type": "from_qa",
        }
    ]
    assert (
        as_("viewer")
        .post(base + f"/qa-items/{qa_item['id']}/todos", json={})
        .status_code
        == 403
    )

    client = as_("member")
    assert (
        client.delete(
            base + f"/todos/{created['id']}", params={"version": 1}
        ).status_code
        == 204
    )
    assert client.get(base + "/todos").json()["total"] == 0
    trash = client.get(base + "/trash", params={"kind": "todo"}).json()["items"]
    assert [row["id"] for row in trash] == [str(created["id"])]
    restored = client.post(
        base + f"/trash/todo/{created['id']}/restore",
        json={"deleted_at": trash[0]["deleted_at"], "version": trash[0]["version"]},
    )
    assert restored.status_code == 204
    assert client.get(base + "/todos").json()["total"] == 1
    assert (
        db.scalar(select(TodoLink.id).where(TodoLink.todo_id == created["id"]))
        is not None
    )
