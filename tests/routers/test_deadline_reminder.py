"""期限のお知らせ：認可、対象の範囲、重複の防止、ゲストへの共有通知。"""

from datetime import timedelta

import pytest
from sqlalchemy import select, text

from app.core.config import settings
from app.db.session import session_local
from app.models.notification import Notification
from app.services.deadline_reminder import REMINDER_LOCK, DeadlineReminderService
from app.services.home import home_today
from tests.routers.test_guest_qa import activity, ok
from tests.routers.test_guest_qa import guest_qa as guest_qa  # noqa: F401

PATH = "/internal/deadline-reminders/deliver"
SECRET = "reminder-test-secret-" * 2
HEADERS = {"Authorization": f"Bearer {SECRET}"}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "deadline_reminder_enabled", True)
    monkeypatch.setattr(settings, "demo_cron_secret", SECRET)


@pytest.mark.no_db
def test_disabled_or_unauthorized_requests_do_nothing(client, monkeypatch, enabled):
    """有効化していない環境と、秘密の合わない要求では処理しない。"""
    calls = []
    monkeypatch.setattr(DeadlineReminderService, "run", lambda self: calls.append(1))
    client.cookies.set(settings.auth_cookie_name, "user-cookie")
    assert client.get(PATH).status_code == 403
    assert client.get(PATH, headers={"Authorization": "Bearer x"}).status_code == 403
    monkeypatch.setattr(settings, "deadline_reminder_enabled", False)
    assert client.get(PATH, headers=HEADERS).status_code == 404
    assert not calls


def reminders(db):
    db.expire_all()
    return [
        (row.type, row.recipient_user_id, row.snapshot.get("target_title"))
        for row in db.scalars(
            select(Notification)
            .where(Notification.type.in_(("qa_due", "todo_due")))
            .order_by(Notification.type, Notification.id)
        )
    ]


def test_due_items_are_announced_once_per_deadline(
    guest_qa,  # noqa: F811
    db,
    enabled,
):
    """今日と明日が期限の未完了だけを知らせ、再実行で増やさない。"""
    project, users, _, as_ = guest_qa
    base = f"/projects/{project.id}"
    today = home_today("Asia/Tokyo")
    tomorrow = today + timedelta(days=1)
    client = as_("admin")

    def question(title, due, who: str | None = "member", **data):
        return ok(
            client.post(
                f"{base}/qa-items",
                json={
                    "title": title,
                    "due_date": str(due),
                    "answerer_id": users[who].id if who else None,
                    **data,
                },
            ),
            201,
        )

    def todo(title, due):
        return ok(
            client.post(
                f"{base}/todos",
                json={
                    "title": title,
                    "due_date": str(due),
                    "assignee_id": users["member"].id,
                },
            ),
            201,
        )

    soon = question("明日", tomorrow)
    question("明後日", tomorrow + timedelta(days=1))
    question("超過", today - timedelta(days=1))
    question("未割当", today, who=None)
    answered = question("回答済み", today)
    ok(
        client.post(
            f"{base}/qa-items/{answered['id']}/answer",
            json={"version": answered["version"], "answer": "済み"},
        )
    )
    customer = question("顧客へ", today, who="guest", visibility="customer")
    task = todo("今日のToDo", today)
    done = todo("完了", today)
    ok(
        client.patch(
            f"{base}/todos/{done['id']}",
            json={"version": done["version"], "is_done": True},
        )
    )

    response = client.get(PATH, headers=HEADERS)
    assert ok(response)["checked_count"] == 3
    assert response.headers["cache-control"] == "private, no-store"
    member = users["member"].id
    expected = [
        ("qa_due", member, f"{soon['qa_code']} 明日"),
        ("todo_due", member, "今日のToDo"),
    ]
    assert [row for row in reminders(db) if row[1] == member] == expected
    ok(client.get(PATH, headers=HEADERS))
    assert len(reminders(db)) == 3

    # 期限を変えたら、新しい期限で改めて知らせる。
    item = ok(client.get(f"{base}/qa-items/{soon['id']}"))
    ok(
        client.patch(
            f"{base}/qa-items/{soon['id']}",
            json={"version": item["version"], "due_date": str(today)},
        )
    )
    ok(client.get(PATH, headers=HEADERS))
    assert len(reminders(db)) == 4

    notices = ok(as_("member").get("/notifications"))["items"]
    notice = next(row for row in notices if row["type"] == "todo_due")
    assert notice["target_type"] == "todo" and notice["target_status"] == "available"
    assert notice["snapshot"]["excerpt"] == f"期限：{today:%Y/%m/%d}"
    assert notice["target_id"] == str(task["id"])

    # 招待ゲストには共有画面の通知だけで知らせ、社内限定に戻したら見せない。
    client = as_("guest")
    row = next(row for row in activity(client) if row["kind"] == "qa_due")
    assert row["qa_item_id"] == customer["id"] and "顧客へ" in row["title"]
    client = as_("admin")
    ok(
        client.patch(
            f"{base}/qa-items/{customer['id']}",
            json={
                "version": customer["version"],
                "visibility": "internal",
                "answerer_id": None,
            },
        )
    )
    assert not [row for row in activity(as_("guest")) if row["kind"] == "qa_due"]


def test_concurrent_run_is_skipped(client, db, enabled):
    """前の実行が続いている間は、重ねて処理しない。"""
    with session_local() as other:
        other.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": REMINDER_LOCK}
        )
        assert ok(client.get(PATH, headers=HEADERS))["status"] == "busy"
