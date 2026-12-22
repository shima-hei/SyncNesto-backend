"""HOMEの本人・所属・権限・期限・集計・表示上限を検証する。"""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.models.qa import QaItem
from app.models.rbac import Permission, Role, RolePermission
from app.models.task import Task
from app.models.todo import Todo
from app.models.user import UserType
from app.repositories.rbac import RbacRepository
from app.services.home import home_today
from tests.helpers.auth import authorize_as

TODAY = date(2026, 9, 29)


@pytest.fixture
def home_context(
    client, db, create_test_user, create_test_project, assign_project_role, monkeypatch
):
    """時計を固定し、所属2案件と未所属案件を用意する。"""
    monkeypatch.setattr("app.services.home.home_today", lambda timezone: TODAY)
    user = create_test_user()
    other = create_test_user(email="other@example.com")
    projects = [create_test_project(name=name) for name in ("案件A", "案件B", "未所属")]
    members = [
        assign_project_role(user=user, project=project, role_key="member")
        for project in projects[:2]
    ]
    authorize_as(client, user)

    def task(
        *,
        project=None,
        assignee=None,
        due=None,
        status="todo",
        priority="medium",
        deleted=False,
    ):
        row = Task(
            project_id=(project or projects[0]).id,
            assignee_id=(assignee or user).id,
            task_code=f"TASK-{db.query(Task).count() + 1}",
            title="確認作業",
            status=status,
            priority=priority,
            due_date=due,
            deleted_at=datetime.now(UTC) if deleted else None,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    return dict(user=user, other=other, projects=projects, members=members, task=task)


def test_tasks_are_personal_unfinished_and_sorted(client, home_context):
    """期限区分・期限・同一期限の優先度・IDで安定して並ぶ。"""
    ctx = home_context
    task = ctx["task"]
    undated = task()
    later = task(due=TODAY + timedelta(days=14))
    soon = task(due=TODAY + timedelta(days=7))
    today_low = task(due=TODAY, priority="low")
    today_high = task(due=TODAY, priority="high")
    overdue = task(due=TODAY - timedelta(days=1))
    task(assignee=ctx["other"], due=TODAY)
    task(status="done", due=TODAY - timedelta(days=1))
    task(status="cancelled", due=TODAY - timedelta(days=1))
    task(deleted=True, due=TODAY)
    task(project=ctx["projects"][2], due=TODAY)
    response = client.get("/home/tasks?limit=10")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["id"] for row in body["items"]] == [
        row.id for row in (overdue, today_high, today_low, soon, later, undated)
    ]
    assert body["today"] == "2026-09-29"
    assert body["summary"] == dict(total=6, overdue=1, due_today=2, due_soon=1)
    assert body["items"][0]["project_name"] == "案件A"
    due_counts = body["due_counts"]
    assert (due_counts["overdue"], due_counts["later_or_none"]) == (1, 2)
    assert [day["count"] for day in due_counts["days"]] == [2, 0, 0, 0, 0, 0, 0, 1]
    assert due_counts["days"][0]["date"] == "2026-09-29"
    assert due_counts["days"][-1]["date"] == "2026-10-06"
    limited = client.get("/home/tasks?limit=2").json()
    assert len(limited["items"]) == 2
    assert limited["summary"] == body["summary"]
    assert limited["due_counts"] == due_counts


def test_project_statistics_and_future_deadline(client, home_context):
    """完了はdoneのみ。中止・削除を期限対象に含めない。"""
    ctx = home_context
    task = ctx["task"]
    task(due=TODAY - timedelta(days=1))
    task(due=TODAY + timedelta(days=2))
    task(assignee=ctx["other"], due=TODAY)
    task(status="done", due=TODAY - timedelta(days=2))
    task(status="cancelled", due=TODAY)
    task(deleted=True, due=TODAY)
    task(project=ctx["projects"][2], due=TODAY)
    response = client.get("/home/projects")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    assert body["items"][0]["tasks"] == dict(
        my_open_count=2,
        overdue_count=1,
        done_count=1,
        total_count=5,
        next_due_date="2026-09-29",
    )
    assert body["items"][1]["tasks"] == dict(
        my_open_count=0,
        overdue_count=0,
        done_count=0,
        total_count=0,
        next_due_date=None,
    )
    limited = client.get("/home/projects?limit=1").json()
    assert limited["total"] == 2
    assert len(limited["items"]) == 1


def test_removed_membership_and_deleted_projects_are_excluded(client, db, home_context):
    """所属解除や案件削除でタスク・件数の両方から消える。"""
    ctx = home_context
    for project in ctx["projects"]:
        ctx["task"](project=project, due=TODAY)
    ctx["members"][0].deleted_at = datetime.now(UTC)
    ctx["projects"][1].deleted_at = datetime.now(UTC)
    db.commit()
    assert client.get("/home/tasks").json()["summary"]["total"] == 0
    assert client.get("/home/projects").json()["total"] == 0


def test_project_read_does_not_grant_task_statistics(client, db, home_context):
    """project:readだけの所属にはタスク情報を返さない。"""
    ctx = home_context
    role = Role(key="home_project_only", name="案件閲覧", scope="project")
    db.add(role)
    db.flush()
    permission = db.query(Permission).filter(Permission.code == "project:read").one()
    db.add(RolePermission(role_id=role.id, permission_id=permission.id))
    for member in ctx["members"]:
        member.role_id = role.id
    db.commit()
    ctx["task"](due=TODAY)
    assert client.get("/home/tasks").json()["summary"]["total"] == 0
    body = client.get("/home/projects").json()
    assert body["total"] == 2
    assert all(project["tasks"] is None for project in body["items"])


def test_system_admin_still_needs_membership_in_home(client, db, home_context):
    """管理一覧と参加案件を区別し、既存APIの既定動作を維持する。"""
    ctx = home_context
    repository = RbacRepository()
    role = repository.get_role_by_key_scope(db, key="system_admin", scope="system")
    assert role is not None
    repository.assign_role_to_user(db, user=ctx["user"], role=role)
    db.commit()
    ctx["task"](project=ctx["projects"][2], due=TODAY)
    assert client.get("/home/projects").json()["total"] == 2
    assert client.get("/home/tasks").json()["summary"]["total"] == 0
    assert client.get("/projects").json()["total"] == 2
    assert client.get("/projects?member_only=true").json()["total"] == 2


@pytest.mark.parametrize("path", ["/home/tasks", "/home/projects"])
def test_requires_authentication_and_valid_limits(client, create_test_user, path):
    """未認証や過大な取得要求を拒否する。"""
    assert client.get(path).status_code == 401
    authorize_as(client, create_test_user())
    for query in (
        "limit=0",
        "limit=11",
        "timezone=Invalid/Timezone",
        "timezone=/etc/passwd",
    ):
        assert client.get(f"{path}?{query}").status_code == 422
    assert client.get(path).json()["items"] == []


def test_calendar_day_uses_requested_timezone_at_utc_boundary():
    """UTCの日付跨ぎ、負のoffsetとDSTでも暦日を揃える。"""
    now = datetime(2026, 9, 28, 16, 30, tzinfo=UTC)
    assert home_today("Asia/Tokyo", now) == date(2026, 9, 29)
    assert home_today("America/Los_Angeles", now) == date(2026, 9, 28)
    assert home_today(
        "America/New_York", datetime(2026, 11, 1, 4, 30, tzinfo=UTC)
    ) == date(2026, 11, 1)


def test_membership_without_project_read_is_not_a_visible_project(
    client, db, home_context
):
    """所属だけではHOMEや日常用の案件一覧を閲覧できない。"""
    role = Role(key="home_without_read", name="閲覧なし", scope="project")
    db.add(role)
    db.flush()
    for member in home_context["members"]:
        member.role_id = role.id
    db.commit()
    assert client.get("/home/projects").json()["total"] == 0
    assert client.get("/projects?member_only=true").json()["total"] == 0


def test_many_tasks_and_projects_are_bounded_without_per_project_queries(
    client, db, home_context, create_test_project, assign_project_role
):
    """大量データでも返却行数を制限し、案件数によるN+1を防ぐ。"""
    from sqlalchemy import event

    from app.services.home import HomeService

    ctx = home_context
    for index in range(20):
        project = create_test_project(name=f"追加案件{index}")
        assign_project_role(user=ctx["user"], project=project, role_key="member")
    db.add_all(
        [
            Task(
                project_id=ctx["projects"][0].id,
                assignee_id=ctx["user"].id,
                task_code=f"MANY-{index}",
                title="大量タスク",
                status="todo",
                due_date=TODAY,
            )
            for index in range(350)
        ]
    )
    db.commit()
    response = client.get("/home/tasks").json()
    assert response["summary"]["total"] == 350
    assert len(response["items"]) == 8

    def measure(limit):
        statements = []

        def record(*args):
            statements.append(args[2])

        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            result = HomeService().projects(db, ctx["user"], "Asia/Tokyo", limit)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert result.total == 22
        assert len(result.items) == limit
        return len(statements)

    db.refresh(ctx["user"])
    small_count, large_count = measure(1), measure(10)
    assert small_count == large_count
    assert large_count <= 6


def test_qa_todo_section_follows_today_rules(client, db, home_context):
    """ToDoは担当・未完了・今日以前、Q&Aは回答待ちの回答者か確認待ちの質問者（Q-07）。"""
    ctx = home_context
    user, other = ctx["user"], ctx["other"]
    project_a, project_b, outside = ctx["projects"]
    yesterday, tomorrow = TODAY - timedelta(days=1), TODAY + timedelta(days=1)

    def todo(title, *, project=project_a, assignee=user, due=None, **extra):
        row = Todo(
            project_id=project.id, title=title, assignee_id=assignee.id, due_date=due
        )
        for key, value in extra.items():
            setattr(row, key, value)
        db.add(row)
        return row

    todo("期限超過", due=yesterday)
    todo("今日", project=project_b, due=TODAY)
    todo("期限なし")
    todo("明日", due=tomorrow)
    todo("完了済み", due=yesterday, is_done=True)
    todo("他人の担当", assignee=other, due=yesterday)
    todo("削除済み", due=yesterday, deleted_at=datetime.now(UTC))
    todo("未所属案件", project=outside, due=yesterday)
    codes = iter(range(1, 100))

    def qa(title, status, *, project=project_a, asker=None, answerer=None, **extra):
        row = QaItem(
            project_id=project.id,
            qa_code=f"QA-{next(codes)}",
            title=title,
            question="",
            status=status,
            visibility=extra.pop("visibility", "internal"),
            asker_id=(asker or other).id,
            answerer_id=answerer.id if answerer else None,
            **extra,
        )
        db.add(row)
        return row

    qa("回答する", "awaiting_answer", answerer=user, due_date=TODAY)
    qa("確認する", "awaiting_confirmation", asker=user)
    qa("回答済みで相手の確認待ち", "awaiting_confirmation", answerer=user)
    qa("解決済み", "resolved", answerer=user)
    qa("未所属案件", "awaiting_answer", project=outside, answerer=user)
    db.commit()

    response = client.get("/home/qa-todo")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["today"] == TODAY.isoformat()
    assert body["summary"] == {
        "todo_open": 4,
        "todo_due": 2,
        "qa_awaiting_answer": 1,
        "qa_awaiting_confirmation": 1,
    }
    assert [
        (row["kind"], row["title"], row["is_overdue"]) for row in body["items"]
    ] == [
        ("todo", "期限超過", True),
        ("todo", "今日", False),
        ("qa", "回答する", False),
        ("qa", "確認する", False),
    ]
    assert body["items"][1]["project_name"] == "案件B"
    assert body["items"][2]["code"] == "QA-1"
    assert len(client.get("/home/qa-todo", params={"limit": 1}).json()["items"]) == 1

    # ゲスト種別のユーザーにはToDoと社内限定のQ&Aを返さない（Q-03）。
    qa("顧客公開", "awaiting_answer", answerer=user, visibility="customer")
    user.user_type = UserType.GUEST
    db.commit()
    body = client.get("/home/qa-todo").json()
    assert body["summary"]["todo_open"] == 0 and body["summary"]["todo_due"] == 0
    counts = body["due_counts"]
    assert counts["overdue"] == 0 and counts["later_or_none"] == 1
    assert sum(day["count"] for day in counts["days"]) == 0
    assert body["summary"]["qa_awaiting_answer"] == 1
    assert [row["title"] for row in body["items"]] == ["顧客公開"]


def test_qa_todo_section_needs_feature_read_permission(client, db, home_context):
    """ToDo・Q&Aの閲覧権限がないロールの案件は件数にも含めない。"""
    ctx = home_context
    db.add(
        Todo(
            project_id=ctx["projects"][0].id,
            title="権限確認",
            assignee_id=ctx["user"].id,
            due_date=TODAY,
        )
    )
    db.commit()
    assert client.get("/home/qa-todo").json()["summary"]["todo_open"] == 1
    role = Role(key="home_without_todo", name="ToDoなし", scope="project")
    db.add(role)
    db.flush()
    permission = db.query(Permission).filter(Permission.code == "project:read").one()
    db.add(RolePermission(role_id=role.id, permission_id=permission.id))
    for member in ctx["members"]:
        member.role_id = role.id
    db.commit()
    body = client.get("/home/qa-todo").json()
    assert body["summary"]["todo_open"] == 0 and body["items"] == []


def test_qa_todo_kind_and_seven_day_range(client, db, home_context):
    """種類別に10件ずつ取れ、件数は絞り込みに影響されない（AC-05・AC-06）。"""
    ctx = home_context
    user, other = ctx["user"], ctx["other"]
    project = ctx["projects"][0]
    db.add_all(
        Todo(
            project_id=project.id,
            title=f"ToDo{offset}",
            assignee_id=user.id,
            due_date=None if offset is None else TODAY + timedelta(days=offset),
        )
        for offset in (*[-1] * 9, 0, 1, 7, 8, None)
    )
    db.add_all(
        QaItem(
            project_id=project.id,
            qa_code=f"QA-{index}",
            title=f"質問{index}",
            question="",
            status="awaiting_answer",
            visibility="internal",
            asker_id=other.id,
            answerer_id=user.id,
            due_date=TODAY + timedelta(days=30),
        )
        for index in range(12)
    )
    db.commit()

    def read(**params):
        response = client.get("/home/qa-todo", params={"limit": 10, **params})
        assert response.status_code == 200, response.text
        return response.json()

    todos = read(kind="todo", todo_within_days=7)
    questions = read(kind="qa", todo_within_days=7)
    assert [row["kind"] for row in todos["items"]] == ["todo"] * 10
    assert [row["kind"] for row in questions["items"]] == ["qa"] * 10
    assert todos["summary"] == questions["summary"]
    assert todos["summary"]["todo_due"] == 12
    assert todos["summary"]["qa_awaiting_answer"] == 12
    assert todos["due_counts"] == questions["due_counts"]
    assert todos["due_counts"]["overdue"] == 9
    assert [day["count"] for day in todos["due_counts"]["days"]] == [1, 1, *[0] * 5, 1]
    assert todos["due_counts"]["later_or_none"] == 12
    # 引数なしは今までどおり今日まで。
    assert read()["summary"]["todo_due"] == 10
    assert client.get("/home/qa-todo?todo_within_days=8").status_code == 422
    assert client.get("/home/qa-todo?kind=task").status_code == 422


def test_qa_todo_rows_carry_action_fields(client, db, home_context):
    """待っている相手と、ToDoを完了にするための版・更新可否を返す。"""
    ctx = home_context
    user, other = ctx["user"], ctx["other"]
    project, viewed = ctx["projects"][:2]
    other.name = "鈴木"
    viewer = db.query(Role).filter(Role.key == "viewer").one()
    ctx["members"][1].role_id = viewer.id
    db.add_all(
        Todo(project_id=row.id, title=row.name, assignee_id=user.id, due_date=TODAY)
        for row in (project, viewed)
    )
    for code, status, asker, answerer in (
        ("QA-1", "awaiting_answer", other, user),
        ("QA-2", "awaiting_confirmation", user, other),
    ):
        db.add(
            QaItem(
                project_id=project.id,
                qa_code=code,
                title=code,
                question="",
                status=status,
                visibility="internal",
                asker_id=asker.id,
                answerer_id=answerer.id,
            )
        )
    db.commit()
    rows = {row["title"]: row for row in client.get("/home/qa-todo").json()["items"]}
    assert rows["案件A"]["can_update"] is True and rows["案件A"]["version"] == 1
    assert rows["案件B"]["can_update"] is False
    assert rows["案件A"]["waiting_user_name"] is None
    for code in ("QA-1", "QA-2"):
        assert rows[code]["waiting_user_name"] == "鈴木"
        assert rows[code]["version"] is None and rows[code]["can_update"] is False
    # 画面で完了の操作を出さないだけでなく、サーバーでも拒否する（AC-08）。
    done = {"version": 1, "is_done": True}
    url = "/projects/{}/todos/{}"
    denied = client.patch(url.format(viewed.id, rows["案件B"]["id"]), json=done)
    assert denied.status_code == 403
    allowed = client.patch(url.format(project.id, rows["案件A"]["id"]), json=done)
    assert allowed.status_code == 200, allowed.text
