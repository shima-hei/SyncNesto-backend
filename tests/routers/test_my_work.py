"""「自分の作業」と相手待ちの対象・権限・件数・並び・ページを検証する。"""

from datetime import UTC, date, datetime, timedelta
from itertools import count

import pytest

from app.models.qa import QaItem
from app.models.task import Task
from app.models.todo import Todo
from app.models.user import UserType
from tests.helpers.auth import authorize_as

TODAY = date(2026, 9, 29)


def day(offset):
    return TODAY + timedelta(days=offset)


@pytest.fixture
def work_context(
    client, db, create_test_user, create_test_project, assign_project_role, monkeypatch
):
    """時計を固定し、所属2案件と未所属案件に作業を追加できるようにする。"""
    monkeypatch.setattr("app.services.my_work.home_today", lambda timezone: TODAY)
    user = create_test_user()
    other = create_test_user(email="other@example.com")
    projects = [create_test_project(name=name) for name in ("案件A", "案件B", "未所属")]
    for project in projects[:2]:
        assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)
    numbers = count(1)

    def add(model, title, *, project=projects[0], **values):
        number = next(numbers)
        defaults = {
            Task: dict(task_code=f"TASK-{number}", status="todo", assignee_id=user.id),
            Todo: dict(assignee_id=user.id),
            QaItem: dict(qa_code=f"QA-{number}", question="", status="awaiting_answer"),
        }[model]
        row = model(project_id=project.id, title=title, **{**defaults, **values})
        db.add(row)
        db.commit()
        return row

    return dict(user=user, other=other, projects=projects, add=add)


def titles(body):
    return [row["title"] for row in body["items"]]


def test_my_work_lists_everything_once_in_due_order(client, db, work_context):
    """期限なしや先の期限も含め、件数・並び・ページが全件で一致する。"""
    user, other = work_context["user"], work_context["other"]
    (_, project_b, outside), add = work_context["projects"], work_context["add"]
    add(Task, "先のタスク", due_date=day(20), start_date=day(10))
    add(Todo, "期限なしToDo", project=project_b)
    add(Task, "今日の低優先", due_date=TODAY, priority="low")
    add(Task, "今日の高優先", due_date=TODAY, priority="high")
    add(QaItem, "回答する", due_date=TODAY, asker_id=other.id, answerer_id=user.id)
    add(QaItem, "確認する", status="awaiting_confirmation", asker_id=user.id)
    add(Todo, "7日後のToDo", due_date=day(7), project=project_b)
    add(Task, "超過", due_date=day(-1), project=project_b)
    add(Task, "完了", status="done")
    add(Task, "中止", status="cancelled")
    add(Task, "他人", assignee_id=other.id)
    add(Todo, "完了ToDo", is_done=True)
    add(Todo, "削除ToDo", deleted_at=datetime.now(UTC))
    add(Task, "未所属", project=outside)
    add(QaItem, "相手の番", asker_id=user.id, answerer_id=other.id)
    ordered = [
        "超過",
        "回答する",
        "今日の高優先",
        "今日の低優先",
        "7日後のToDo",
        "先のタスク",
        "確認する",
        "期限なしToDo",
    ]
    response = client.get("/home/my-work")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert titles(body) == ordered and body["total"] == 8
    assert body["kind_counts"] == dict(task=4, todo=2, qa=2, review=0)
    assert body["group_counts"] == dict(overdue=1, today=3, soon=1, later=1, none=2)
    assert body["due_counts"]["overdue"] == 1
    assert [row["count"] for row in body["due_counts"]["days"]] == [3, *[0] * 6, 1]
    assert body["due_counts"]["later_or_none"] == 3
    assert body["waiting_total"] == 1
    assert [(row["name"], row["count"]) for row in body["projects"]] == [
        ("案件A", 5),
        ("案件B", 3),
    ]
    assert all(row["can_add_todo"] for row in body["projects"])
    assert body["items"][1]["person_name"] == other.name
    assert body["items"][1]["version"] is None
    assert body["items"][2]["can_update"] and body["items"][2]["version"] == 1

    pages = [
        client.get("/home/my-work", params=dict(page=page, page_size=3)).json()
        for page in (1, 2, 3)
    ]
    assert [title for page in pages for title in titles(page)] == ordered

    filtered = client.get(
        "/home/my-work", params=dict(project_id=project_b.id, kind="todo")
    ).json()
    assert titles(filtered) == ["7日後のToDo", "期限なしToDo"]
    assert filtered["total"] == 2
    assert filtered["kind_counts"] == dict(task=1, todo=2, qa=0, review=0)
    undated = client.get("/home/my-work", params=dict(due="none")).json()
    assert titles(undated) == ["確認する", "期限なしToDo"] and undated["total"] == 2
    hidden = client.get("/home/my-work", params=dict(project_id=outside.id)).json()
    assert hidden["total"] == 0 and hidden["items"] == []

    # ゲスト種別にはToDoと社内限定のQ&Aを、件数にも含めない（Q-03）。
    user.user_type = UserType.GUEST
    db.commit()
    guest = client.get("/home/my-work").json()
    assert guest["kind_counts"] == dict(task=4, todo=0, qa=0, review=0)
    assert guest["waiting_total"] == 0
    assert not any(row["can_add_todo"] for row in guest["projects"])


def test_my_work_range_returns_overlapping_plans(client, work_context):
    """期間をまたぐ帯を含め、期間外と期限なしは含めない。"""
    add = work_context["add"]
    add(Task, "またぐ", start_date=day(-5), due_date=day(30))
    add(Task, "手前", start_date=day(-5), due_date=day(-1))
    add(Task, "後ろ", start_date=day(14), due_date=day(15))
    add(Task, "開始が最終日", start_date=day(13), due_date=day(20))
    add(Task, "期限なし", start_date=TODAY)
    add(Todo, "期間内のToDo", due_date=day(3))
    add(Todo, "期間外のToDo", due_date=day(14))
    body = client.get(
        "/home/my-work",
        params=dict(range_start=TODAY.isoformat(), range_end=day(13).isoformat()),
    ).json()
    assert titles(body) == ["期間内のToDo", "開始が最終日", "またぐ"]
    assert body["total"] == 3
    assert sum(body["kind_counts"].values()) == 7


def test_waiting_shows_only_the_other_persons_turn(client, work_context):
    """自分の番と、自分が質問者と回答者を兼ねるものは相手待ちに含めない。"""
    user, other, add = (work_context[key] for key in ("user", "other", "add"))
    asked = datetime(2026, 9, 23, 12, tzinfo=UTC)
    add(
        QaItem,
        "回答待ち",
        asker_id=user.id,
        answerer_id=other.id,
        due_date=day(-1),
        created_at=asked,
    )
    add(QaItem, "回答者が未定", asker_id=user.id)
    add(
        QaItem,
        "確認待ち",
        status="awaiting_confirmation",
        asker_id=other.id,
        answerer_id=user.id,
        answered_at=asked + timedelta(days=5),
        created_at=asked,
    )
    add(QaItem, "自問自答", asker_id=user.id, answerer_id=user.id)
    add(QaItem, "自分の番", asker_id=other.id, answerer_id=user.id)
    add(QaItem, "解決済み", status="resolved", asker_id=user.id, answerer_id=other.id)
    response = client.get("/home/waiting")
    assert response.status_code == 200, response.text
    body = response.json()
    rows = {row["title"]: row for row in body["items"]}
    assert set(rows) == {"回答待ち", "回答者が未定", "確認待ち"} and body["total"] == 3
    assert titles(body)[0] == "回答待ち"
    assert rows["回答待ち"]["person_name"] == other.name
    assert rows["回答待ち"]["waiting_days"] == 6
    assert rows["回答者が未定"]["person_name"] is None
    assert rows["確認待ち"]["waiting_days"] == 1
    assert titles(client.get("/home/my-work").json()) == ["自問自答", "自分の番"]
    assert client.get("/home/waiting", params={"kind": "review"}).json()["total"] == 0


@pytest.mark.parametrize(
    "path", ["/home/my-work?page_size=101", "/home/my-work?kind=x", "/home/waiting"]
)
def test_my_work_requires_authentication_and_valid_input(
    client, create_test_user, path
):
    if path == "/home/waiting":
        assert client.get(path).status_code in (401, 403)
        return
    authorize_as(client, create_test_user())
    assert client.get(path).status_code == 422
