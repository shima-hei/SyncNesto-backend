"""Q&A：採番・状態遷移・権限・ゲスト種別の境界・関連・コメント・タスク化。"""

from datetime import date, timedelta

import pytest
from sqlalchemy import select, update

from app.models.notification import Notification
from app.models.project import ProjectMember
from app.models.qa import QaChangeLog, QaItem, QaItemLink
from app.models.rbac import Role
from app.models.requirement import Requirement, RequirementOpenIssue
from app.models.task import Task
from app.models.user import UserType
from app.services.qa import QaService
from tests.helpers.auth import authorize_as


@pytest.fixture
def qa(client, db, create_test_user, create_test_project, assign_project_role):
    """管理者・質問者・回答者・閲覧者・ゲスト種別を同じ案件に所属させる。"""
    project = create_test_project()
    users = {}
    for key, role in (
        ("admin", "project_admin"),
        ("asker", "member"),
        ("answerer", "member"),
        ("other", "member"),
        ("viewer", "viewer"),
        ("guest", "member"),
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


def create(client, base, **body):
    response = client.post(base + "/qa-items", json={"title": "質問", **body})
    assert response.status_code == 201, response.text
    return response.json()


def test_lifecycle_numbering_history_and_notifications(qa, db):
    """回答だけでは解決にせず、質問者の了承で解決する。番号は削除後も再利用しない。"""
    project, users, base, as_ = qa
    client = as_("asker")
    first = create(client, base, answerer_id=users["answerer"].id)
    assert first["qa_code"] == "QA-1" and first["status"] == "awaiting_answer"
    assert first["asker"]["id"] == users["asker"].id
    second = create(client, base)
    client = as_("admin")
    assert (
        client.delete(
            base + f"/qa-items/{second['id']}", params={"version": 1}
        ).status_code
        == 204
    )
    third = create(client, base)
    assert third["qa_code"] == "QA-3"

    client = as_("answerer")
    answered = client.post(
        base + f"/qa-items/{first['id']}/answer",
        json={"version": first["version"], "answer": "回答です"},
    ).json()
    assert answered["status"] == "awaiting_confirmation"
    assert answered["answered_by"]["id"] == users["answerer"].id
    # 確認待ちの間は回答者が回答を修正できる。
    edited = client.patch(
        base + f"/qa-items/{first['id']}",
        json={"version": answered["version"], "answer": "修正した回答"},
    )
    assert edited.status_code == 200, edited.text
    answered = edited.json()

    client = as_("asker")
    returned = client.post(
        base + f"/qa-items/{first['id']}/return",
        json={"version": answered["version"], "comment": "前提を追加で教えてください"},
    ).json()
    assert returned["status"] == "awaiting_answer"
    comments = client.get(base + f"/qa-items/{first['id']}/comments").json()["items"]
    assert [c["body"] for c in comments] == ["前提を追加で教えてください"]
    assert comments[0]["audience"] == "internal"

    client = as_("answerer")
    answered = client.post(
        base + f"/qa-items/{first['id']}/answer",
        json={"version": returned["version"], "answer": "再回答"},
    ).json()
    client = as_("asker")
    resolved = client.post(
        base + f"/qa-items/{first['id']}/accept",
        json={"version": answered["version"]},
    ).json()
    assert resolved["status"] == "resolved"
    assert resolved["resolved_by"]["id"] == users["asker"].id
    reopened = client.post(
        base + f"/qa-items/{first['id']}/reopen",
        json={"version": resolved["version"]},
    ).json()
    assert reopened["status"] == "awaiting_answer"
    assert reopened["resolved_at"] is None and reopened["answer"] == "再回答"
    withdrawn = client.post(
        base + f"/qa-items/{first['id']}/withdraw",
        json={"version": reopened["version"], "reason": "不要になった"},
    )
    assert withdrawn.json()["status"] == "withdrawn"

    kinds = {
        (n.recipient_user_id, n.type)
        for n in db.scalars(
            select(Notification).where(Notification.target_type == "qa_item")
        )
    }
    assert kinds == {
        (users["answerer"].id, "assigned"),
        (users["asker"].id, "qa_answered"),
        (users["answerer"].id, "qa_returned"),
        (users["answerer"].id, "qa_resolved"),
    }
    actions = client.get(base + f"/qa-items/{first['id']}/change-logs").json()["items"]
    assert [a["action"] for a in actions if a["field_name"] == "status"] == [
        "status_changed",
        "returned",
        "status_changed",
        "accepted",
        "reopened",
        "withdrawn",
    ]


def test_permissions_transitions_and_conflicts(qa):
    """閲覧者は閲覧のみ。関与しない人の操作、表にない遷移、古い版を拒否する。"""
    _, users, base, as_ = qa
    item = create(as_("asker"), base, answerer_id=users["answerer"].id)
    url = base + f"/qa-items/{item['id']}"

    client = as_("viewer")
    assert client.get(url).status_code == 200
    assert client.post(base + "/qa-items", json={"title": "x"}).status_code == 403
    assert (
        client.post(url + "/answer", json={"version": 1, "answer": "x"}).status_code
        == 403
    )

    client = as_("other")
    assert (
        client.post(url + "/answer", json={"version": 1, "answer": "x"}).status_code
        == 403
    )
    assert (
        client.patch(url, json={"version": 1, "title": "乗っ取り"}).status_code == 403
    )
    # 公開範囲は管理者だけが設定できる。
    response = client.post(
        base + "/qa-items", json={"title": "x", "visibility": "customer"}
    )
    assert response.status_code == 403
    assert client.post(url + "/accept", json={"version": 1}).status_code == 409

    client = as_("answerer")
    answered = client.post(url + "/answer", json={"version": 1, "answer": "回答"})
    assert answered.status_code == 200
    stale = client.post(url + "/answer", json={"version": 1, "answer": "再"})
    assert stale.status_code == 409 and stale.json()["code"] == "VERSION_CONFLICT"
    assert stale.json()["current"]["status"] == "awaiting_confirmation"
    assert client.post(url + "/accept", json={"version": 2}).status_code == 403

    client = as_("admin")
    proxy = client.post(url + "/accept", json={"version": 2})
    assert proxy.status_code == 400
    proxy = client.post(url + "/accept", json={"version": 2, "reason": "会議で合意"})
    assert proxy.status_code == 200 and proxy.json()["status"] == "resolved"
    assert (
        client.post(url + "/withdraw", json={"version": 3, "reason": "x"}).status_code
        == 409
    )


def test_unassigned_question_is_answered_by_internal_member(qa):
    """未割当なら回答した社内メンバーを回答者として記録する。"""
    _, users, base, as_ = qa
    item = create(as_("asker"), base)
    response = as_("other").post(
        base + f"/qa-items/{item['id']}/answer", json={"version": 1, "answer": "回答"}
    )
    assert response.status_code == 200
    assert response.json()["answerer"]["id"] == users["other"].id


def test_guest_type_member_sees_only_customer_content(qa):
    """ゲスト種別は社内限定の質問・社内向けコメント・関連・社内履歴を受け取らない（Q-03）。"""
    project, users, base, as_ = qa
    client = as_("admin")
    internal = create(client, base, title="社内限定の質問")
    public = create(
        client,
        base,
        title="顧客公開の質問",
        visibility="customer",
        answerer_id=users["guest"].id,
    )
    # 社内限定の質問にゲスト種別を回答者として割り当てない。
    response = client.patch(
        base + f"/qa-items/{internal['id']}",
        json={"version": 1, "answerer_id": users["guest"].id},
    )
    assert response.status_code == 400
    url = base + f"/qa-items/{public['id']}"
    for audience in ("internal", "customer"):
        assert (
            client.post(
                url + "/comments", json={"body": audience, "audience": audience}
            ).status_code
            == 201
        )
    assert (
        client.post(
            base + f"/qa-items/{internal['id']}/comments",
            json={"body": "x", "audience": "customer"},
        ).status_code
        == 400
    )

    client = as_("guest")
    listed = client.get(base + "/qa-items").json()
    assert [row["id"] for row in listed["items"]] == [public["id"]]
    assert client.get(base + "/qa-items/summary").json()["total"] == 1
    assert client.get(base + f"/qa-items/{internal['id']}").status_code == 404
    assert client.get(base + f"/qa-items/{internal['id']}/comments").status_code == 404
    bodies = [c["body"] for c in client.get(url + "/comments").json()["items"]]
    assert bodies == ["customer"]
    assert client.get(url + "/links").json()["items"] == []
    logs = client.get(url + "/change-logs").json()["items"]
    assert {log["action"] for log in logs} == {"created"}
    assert client.get(base + "/todos").status_code == 403
    # ゲスト種別の起票は顧客公開に固定し、自分が回答者の質問に回答できる。
    own = create(client, base, title="ゲストの質問", visibility="internal")
    assert own["visibility"] == "customer"
    answered = client.post(
        url + "/answer", json={"version": public["version"], "answer": "回答"}
    )
    assert answered.status_code == 200


def test_links_reverse_lookup_and_cross_project_ids(
    qa, db, create_test_project, create_test_task
):
    """閲覧できる同じ案件の対象だけ関連付け、別案件のIDを推測しても扱えない。"""
    project, users, base, as_ = qa
    task = create_test_task(project=project, title="関連タスク")
    other_project = create_test_project(project_code="OTHER", name="別案件")
    foreign_task = create_test_task(project=other_project, title="別案件のタスク")
    client = as_("asker")
    item = create(client, base)
    url = base + f"/qa-items/{item['id']}/links"
    added = client.post(url, json={"kind": "task", "id": str(task.id)})
    assert added.status_code == 201, added.text
    assert added.json()["items"][0]["target"]["title"] == "関連タスク"
    assert (
        client.post(url, json={"kind": "task", "id": str(task.id)}).status_code == 409
    )
    assert (
        client.post(url, json={"kind": "task", "id": str(foreign_task.id)}).status_code
        == 400
    )
    assert as_("other").post(url, json={"kind": "task", "id": "1"}).status_code == 403
    reverse = (
        as_("viewer")
        .get(
            base + "/qa-links",
            params={"target_kind": "task", "target_id": str(task.id)},
        )
        .json()
    )
    assert [row["id"] for row in reverse["items"]] == [item["id"]]
    assert reverse["unresolved_count"] == 1

    # 「質問する」：関連付けた状態で登録し、別案件の対象なら何も登録しない。
    client = as_("asker")
    asked = create(
        client, base, title="設計からの質問", link={"kind": "task", "id": str(task.id)}
    )
    links = client.get(base + f"/qa-items/{asked['id']}/links").json()["items"]
    assert [link["target"]["id"] for link in links] == [str(task.id)]
    before = db.scalar(select(QaItem.id).order_by(QaItem.id.desc()).limit(1))
    response = client.post(
        base + "/qa-items",
        json={"title": "x", "link": {"kind": "task", "id": str(foreign_task.id)}},
    )
    assert response.status_code == 400
    assert db.scalar(select(QaItem.id).order_by(QaItem.id.desc()).limit(1)) == before
    reverse = client.get(
        base + "/qa-links", params={"target_kind": "task", "target_id": str(task.id)}
    ).json()
    assert reverse["unresolved_count"] == 2
    withdrawn = client.post(
        base + f"/qa-items/{asked['id']}/withdraw",
        json={"version": asked["version"], "reason": "重複"},
    )
    assert withdrawn.status_code == 200, withdrawn.text
    reverse = client.get(
        base + "/qa-links", params={"target_kind": "task", "target_id": str(task.id)}
    ).json()
    assert reverse["unresolved_count"] == 1

    foreign_item = QaItem(
        project_id=other_project.id, qa_code="QA-1", title="別案件の質問"
    )
    db.add(foreign_item)
    db.commit()
    client = as_("admin")
    assert client.get(base + f"/qa-items/{foreign_item.id}").status_code == 404
    response = client.patch(
        base + f"/qa-items/{foreign_item.id}", json={"version": 1, "title": "x"}
    )
    assert response.status_code == 404
    assert client.get(f"/projects/{other_project.id}/qa-items").status_code == 403


def test_comments_mentions_and_audience(qa, db):
    """メンションを通知し、社内向けではゲスト種別をメンションできない。"""
    _, users, base, as_ = qa
    # メンション候補はQ&Aを閲覧できるメンバーから選ぶ。
    candidates = as_("admin").get(
        base + "/member-users", params={"mention_permission": "qa:read", "limit": 30}
    )
    assert candidates.status_code == 200, candidates.text
    assert users["viewer"].id in {row["id"] for row in candidates.json()["items"]}
    client = as_("asker")
    item = create(client, base)
    url = base + f"/qa-items/{item['id']}/comments"
    body = "@answerer 確認お願いします"
    mention = {
        "user_id": users["answerer"].id,
        "start": 0,
        "end": 9,
        "display_name": "answerer",
    }
    created = client.post(url, json={"body": body, "mentions": [mention]})
    assert created.status_code == 201, created.text
    comment = created.json()
    assert comment["mentions"][0]["user_id"] == users["answerer"].id
    notification = db.scalar(
        select(Notification).where(Notification.target_type == "qa_comment")
    )
    assert notification is not None
    assert notification.recipient_user_id == users["answerer"].id
    guest_body = "@guest 見て"
    guest = {
        "user_id": users["guest"].id,
        "start": 0,
        "end": 6,
        "display_name": "guest",
    }
    assert (
        client.post(url, json={"body": guest_body, "mentions": [guest]}).status_code
        == 400
    )
    assert (
        as_("other")
        .patch(url + f"/{comment['id']}", json={"version": 1, "body": "改ざん"})
        .status_code
        == 403
    )
    assert as_("viewer").post(url, json={"body": "x"}).status_code == 403
    client = as_("admin")
    assert (
        client.delete(url + f"/{comment['id']}", params={"version": 1}).status_code
        == 204
    )
    assert client.get(url).json()["items"] == []


def test_task_creation_is_atomic(qa, db, client, monkeypatch):
    """タスク化は起票と関連付けを同時に確定し、失敗時はどちらも残さない。"""
    project, users, base, as_ = qa
    # メンション候補はQ&Aを閲覧できるメンバーから選ぶ。
    candidates = as_("admin").get(
        base + "/member-users", params={"mention_permission": "qa:read", "limit": 30}
    )
    assert candidates.status_code == 200, candidates.text
    assert users["viewer"].id in {row["id"] for row in candidates.json()["items"]}
    item = create(as_("asker"), base, answerer_id=users["answerer"].id)
    client = as_("asker")
    created = client.post(
        base + f"/qa-items/{item['id']}/tasks", json={"version": item["version"]}
    )
    assert created.status_code == 201, created.text
    task = db.get(Task, created.json()["task_id"])
    assert task.title == "質問" and task.assignee_id == users["answerer"].id
    assert "■ 質問" in (task.description or "")
    link = db.scalar(select(QaItemLink).where(QaItemLink.qa_item_id == item["id"]))
    assert (link.target_kind, link.target_id, link.relation_type) == (
        "task",
        str(task.id),
        "task_created",
    )

    original = QaService._log

    def fail(self, db, item, user, action, **kwargs):
        if action == "task_created":
            raise RuntimeError("injected")
        return original(self, db, item, user, action, **kwargs)

    monkeypatch.setattr(QaService, "_log", fail)
    before = db.scalar(select(Task.id).order_by(Task.id.desc()).limit(1))
    with pytest.raises(RuntimeError):
        client.post(
            base + f"/qa-items/{item['id']}/tasks",
            json={"version": item["version"], "title": "失敗するタスク"},
        )
    db.rollback()
    assert db.scalar(select(Task.id).order_by(Task.id.desc()).limit(1)) == before
    logs = db.scalars(
        select(QaChangeLog.id).where(QaChangeLog.action == "task_created")
    ).all()
    assert len(logs) == 1


def test_requirement_and_todo_from_qa_are_linked_both_ways(
    qa, db, monkeypatch, create_test_requirement_document
):
    """要件への反映とToDo化（AC-15）：双方から辿れ、要件への反映は失敗時に残らない。"""
    project, users, base, as_ = qa
    document = create_test_requirement_document(project=project)
    client = as_("asker")
    plain = create(client, base, title="紐付けなし")
    response = client.post(
        base + f"/qa-items/{plain['id']}/promote-to-requirement",
        json={"version": plain["version"]},
    )
    assert response.status_code == 400
    item = create(
        client,
        base,
        title="帳票の出力形式",
        question="PDFとExcelのどちらか",
        requirement_document_id=document.id,
    )
    url = base + f"/qa-items/{item['id']}/promote-to-requirement"
    assert as_("viewer").post(url, json={"version": item["version"]}).status_code == 403
    # 関係者でないメンバーは反映できない。
    assert as_("other").post(url, json={"version": item["version"]}).status_code == 403

    client = as_("asker")
    response = client.post(url, json={"version": item["version"]})
    assert response.status_code == 201, response.text
    body = response.json()
    requirement = db.get(Requirement, body["requirement_id"])
    assert requirement.document_id == document.id
    assert requirement.title == "帳票の出力形式"
    assert requirement.source == item["qa_code"]
    assert "PDFとExcelのどちらか" in (requirement.description or "")
    links = client.get(base + f"/qa-items/{item['id']}/links").json()["items"]
    assert [(link["relation_type"], link["target"]["kind"]) for link in links] == [
        ("requirement_created", "requirement")
    ]
    reverse = client.get(
        base + "/qa-links",
        params={"target_kind": "requirement", "target_id": str(requirement.id)},
    ).json()
    assert [row["id"] for row in reverse["items"]] == [item["id"]]
    # 版が古ければ競合する。
    assert client.post(url, json={"version": item["version"] - 1}).status_code == 409

    # 承認済みの要件は、承認権限がある人だけが作れる。
    approved = {"version": item["version"], "title": "承認済み", "status": "approved"}
    assert client.post(url, json=approved).status_code == 403
    assert as_("admin").post(url, json=approved).status_code == 201
    client = as_("asker")

    original = QaService._log

    def fail(self, db, item, user, action, **kwargs):
        if action == "requirement_created":
            raise RuntimeError("injected")
        return original(self, db, item, user, action, **kwargs)

    monkeypatch.setattr(QaService, "_log", fail)
    before = db.scalar(select(Requirement.id).order_by(Requirement.id.desc()).limit(1))
    with pytest.raises(RuntimeError):
        client.post(url, json={"version": item["version"], "title": "失敗する要件"})
    db.rollback()
    after = db.scalar(select(Requirement.id).order_by(Requirement.id.desc()).limit(1))
    assert after == before
    monkeypatch.setattr(QaService, "_log", original)

    # ToDo化したToDoは、Q&A側から関連先で絞り込んで辿れる。
    todo = client.post(base + f"/qa-items/{item['id']}/todos", json={})
    assert todo.status_code == 201, todo.text
    todos = client.get(
        base + "/todos",
        params={"target_kind": "qa_item", "target_id": str(item["id"])},
    ).json()["items"]
    assert [row["id"] for row in todos] == [todo.json()["id"]]
    assert todos[0]["links"][0]["relation_type"] == "from_qa"


def test_categories_summary_and_filters(qa):
    """分類は管理者が管理し、削除後のQ&Aは分類なしで残る。件数と絞り込み。"""
    _, users, base, as_ = qa
    assert (
        as_("asker").post(base + "/qa-categories", json={"name": "仕様"}).status_code
        == 403
    )
    client = as_("admin")
    category = client.post(base + "/qa-categories", json={"name": "仕様"}).json()
    assert (
        client.post(base + "/qa-categories", json={"name": " 仕様 "}).status_code == 409
    )
    overdue = create(
        client,
        base,
        category_id=category["id"],
        answerer_id=users["answerer"].id,
        due_date=(date.today() - timedelta(days=1)).isoformat(),
    )
    assert overdue["is_overdue"] is True and overdue["category"]["name"] == "仕様"
    create(client, base, title="検索できる件名")
    summary = client.get(base + "/qa-items/summary").json()
    assert (summary["total"], summary["awaiting_answer"], summary["overdue"]) == (
        2,
        2,
        1,
    )
    assert client.get(base + "/qa-items", params={"q": "検索"}).json()["total"] == 1
    assert (
        client.get(base + "/qa-items", params={"overdue": "true"}).json()["total"] == 1
    )
    mine = as_("answerer").get(base + "/qa-items", params={"scope": "assigned_to_me"})
    assert [row["id"] for row in mine.json()["items"]] == [overdue["id"]]
    client = as_("admin")
    assert (
        client.delete(
            base + f"/qa-categories/{category['id']}", params={"version": 1}
        ).status_code
        == 204
    )
    assert client.get(base + f"/qa-items/{overdue['id']}").json()["category"] is None
    assert client.get(base + "/qa-categories").json()["items"] == []


def test_requirement_role_blocks_formal_approval(
    qa, db, create_test_user, assign_project_role, create_test_requirement_document
):
    """未決事項の役割（OI-001）：承認判定・件数・権限・ゲストへの非表示。"""
    project, users, base, as_ = qa
    document = create_test_requirement_document(project=project)
    approver = create_test_user(email="approver@example.com", name="approver")
    assign_project_role(user=approver, project=project, role_key="project_admin")
    client = as_("admin")
    # 要件定義書なしでは承認前解決を設定できない。
    response = client.post(
        base + "/qa-items", json={"title": "x", "blocks_approval": True}
    )
    assert response.status_code == 400
    blocking = create(
        client,
        base,
        title="移行方針",
        requirement_document_id=document.id,
        blocks_approval=True,
        impact_scope="画面A",
    )
    assert blocking["requirement_document"] == {
        "id": document.id,
        "title": document.title,
    }
    plain = create(client, base, title="補足", requirement_document_id=document.id)
    public = create(
        client,
        base,
        title="顧客向け",
        visibility="customer",
        requirement_document_id=document.id,
    )
    issue = RequirementOpenIssue(
        document_id=document.id, issue_code="ISSUE-1", title="既存の未決事項"
    )
    db.add(issue)
    db.commit()

    doc_url = base + f"/requirement-documents/{document.id}"
    preview_url = doc_url + "/formal-approval-requests/preview"
    payload = {"document_version": document.version, "participant_ids": [approver.id]}

    def blockers():
        response = client.post(preview_url, json=payload)
        assert response.status_code == 200, response.text
        return response.json()["blockers"]

    assert blockers() == [
        {"kind": "open_issue", "id": str(issue.id), "title": "既存の未決事項"},
        {"kind": "qa_item", "id": str(blocking["id"]), "title": "QA-1 移行方針"},
    ]
    management = client.get(doc_url + "/review-management").json()
    assert (management["open_qa_count"], management["blocking_qa_count"]) == (3, 1)
    assert management["open_issue_count"] == 1
    listed = client.get(
        base + "/qa-items", params={"requirement_document_id": document.id}
    ).json()
    assert {row["id"] for row in listed["items"]} == {
        blocking["id"],
        plain["id"],
        public["id"],
    }

    # ゲスト種別には要件定義書との紐付けを返さず、設定もさせない。
    guest = as_("guest")
    read = guest.get(base + f"/qa-items/{public['id']}").json()
    assert read["requirement_document_id"] is None
    assert read["requirement_document"] is None
    response = guest.patch(
        base + f"/qa-items/{public['id']}",
        json={"version": public["version"], "impact_scope": "x"},
    )
    assert response.status_code == 403

    # 承認を止める質問には社内限定も含むため、ゲスト種別は管理者でも確認画面を開けない。
    manager = create_test_user(email="guest-manager@example.com", name="社外管理者")
    assign_project_role(user=manager, project=project, role_key="project_admin")
    manager.user_type = UserType.GUEST
    db.commit()
    authorize_as(client, manager)
    assert client.post(preview_url, json=payload).status_code == 403

    # 要件定義書を外すと承認前解決も外れる。
    client = as_("admin")
    url = base + f"/qa-items/{plain['id']}"
    plain = client.patch(
        url, json={"version": plain["version"], "blocks_approval": True}
    )
    assert plain.status_code == 200, plain.text
    cleared = client.patch(
        url,
        json={"version": plain.json()["version"], "requirement_document_id": None},
    ).json()
    assert cleared["requirement_document_id"] is None
    assert cleared["blocks_approval"] is False

    # 取り下げたQ&Aは承認を止めない。既存の未決事項の判定は変わらない。
    withdrawn = client.post(
        base + f"/qa-items/{blocking['id']}/withdraw",
        json={"version": blocking["version"], "reason": "不要になった"},
    )
    assert withdrawn.status_code == 200, withdrawn.text
    assert [row["kind"] for row in blockers()] == ["open_issue"]


def test_trash_applies_qa_visibility_to_guest_type(qa, db):
    """ごみ箱でも、ゲスト種別には社内のToDoと社内限定の質問を見せず、復元もさせない。"""
    _, users, base, as_ = qa
    client = as_("admin")
    internal = create(client, base, title="社内限定の質問")
    public = create(client, base, title="顧客公開の質問", visibility="customer")
    todo = client.post(base + "/todos", json={"title": "社内のToDo"})
    assert todo.status_code == 201, todo.text
    for kind, row in (
        ("qa-items", internal),
        ("qa-items", public),
        ("todos", todo.json()),
    ):
        deleted = client.delete(
            base + f"/{kind}/{row['id']}", params={"version": row["version"]}
        )
        assert deleted.status_code == 204, deleted.text
    rows = {
        (row["kind"], row["title"]): row
        for row in client.get(base + "/trash").json()["items"]
    }
    assert len(rows) == 3

    def restore(row):
        return client.post(
            base + f"/trash/{row['kind']}/{row['id']}/restore",
            json={"deleted_at": row["deleted_at"], "version": row["version"]},
        )

    # 復元に必要な権限を持つゲスト種別でも、公開範囲で止まることを確かめる。
    role_id = db.scalar(select(Role.id).where(Role.key == "project_admin"))
    db.execute(
        update(ProjectMember)
        .where(ProjectMember.user_id == users["guest"].id)
        .values(role_id=role_id)
    )
    db.commit()
    client = as_("guest")
    listed = client.get(base + "/trash").json()
    assert [row["title"] for row in listed["items"]] == ["顧客公開の質問"]
    assert listed["total"] == 1
    todos = client.get(base + "/trash", params={"kind": "todo"}).json()
    assert todos["items"] == [] and todos["total"] == 0
    assert restore(rows["todo", "社内のToDo"]).status_code == 403
    assert restore(rows["qa_item", "社内限定の質問"]).status_code == 404
    assert restore(rows["qa_item", "顧客公開の質問"]).status_code == 204


def test_notifications_are_masked_when_qa_becomes_internal(qa):
    """顧客公開の間に届いた通知も、社内限定にした後はゲスト種別に内容を見せない。"""
    _, users, base, as_ = qa
    client = as_("admin")
    item = create(
        client,
        base,
        title="後で社内限定にする質問",
        visibility="customer",
        answerer_id=users["guest"].id,
    )
    body = "@guest 見積の内訳です"
    mention = {
        "user_id": users["guest"].id,
        "start": 0,
        "end": 6,
        "display_name": "guest",
    }
    comment = client.post(
        base + f"/qa-items/{item['id']}/comments",
        json={"body": body, "audience": "customer", "mentions": [mention]},
    )
    assert comment.status_code == 201, comment.text

    def received():
        rows = as_("guest").get("/notifications").json()["items"]
        return [row for row in rows if row["target_type"].startswith("qa_")]

    before = received()
    assert {row["target_type"] for row in before} == {"qa_item", "qa_comment"}
    assert {row["target_status"] for row in before} == {"available"}
    changed = as_("admin").patch(
        base + f"/qa-items/{item['id']}",
        json={
            "version": item["version"],
            "visibility": "internal",
            "answerer_id": None,
        },
    )
    assert changed.status_code == 200, changed.text
    after = received()
    assert len(after) == len(before)
    assert {row["target_status"] for row in after} == {"forbidden"}
    assert "後で社内限定" not in str(after) and "見積の内訳" not in str(after)


def test_reply_audience_must_match_parent(qa):
    """返信は返信先と同じ公開先に限り、社内向けの指定を顧客向けとして保存しない。"""
    _, _, base, as_ = qa
    client = as_("admin")
    item = create(client, base, visibility="customer")
    url = base + f"/qa-items/{item['id']}/comments"
    parent = client.post(url, json={"body": "親", "audience": "customer"}).json()
    reply = {"body": "返信", "parent_comment_id": parent["id"]}
    refused = client.post(url, json={**reply, "audience": "internal"})
    assert refused.status_code == 400
    # 画面と同じく公開先を省略した返信は、返信先に合わせる。
    saved = client.post(url, json=reply)
    assert saved.status_code == 201 and saved.json()["audience"] == "customer"
    current = client.get(base + f"/qa-items/{item['id']}").json()
    client.patch(
        base + f"/qa-items/{item['id']}",
        json={"version": current["version"], "visibility": "internal"},
    )
    # 社内限定にした後は、顧客向けの会話に続けられない。
    assert client.post(url, json=reply).status_code == 400
    assert len(client.get(url).json()["items"]) == 2


def test_edited_answer_is_attributed_to_the_editor(qa):
    """回答を書き換えた人と日時が、回答者として残る。"""
    _, users, base, as_ = qa
    item = create(as_("asker"), base, answerer_id=users["answerer"].id)
    url = base + f"/qa-items/{item['id']}"
    answered = (
        as_("answerer")
        .post(url + "/answer", json={"version": item["version"], "answer": "元の回答"})
        .json()
    )
    edited = as_("admin").patch(
        url, json={"version": answered["version"], "answer": "管理者が直した回答"}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["answered_by"]["id"] == users["admin"].id
    assert edited.json()["answered_at"] > answered["answered_at"]


def test_guest_type_cannot_probe_requirement_settings(qa):
    """値が現在と同じでも違っても同じ応答にし、社内の設定を推測させない。"""
    _, _, base, as_ = qa
    item = create(as_("guest"), base)
    for value in (
        {"blocks_approval": False},
        {"blocks_approval": True},
        {"requirement_document_id": None},
        {"requirement_document_id": 999999},
        {"impact_scope": None},
    ):
        response = as_("guest").patch(
            base + f"/qa-items/{item['id']}",
            json={"version": item["version"], **value},
        )
        assert response.status_code == 403, (value, response.text)


def test_guest_type_member_cannot_grow_content_by_editing(qa, monkeypatch):
    """案件メンバーのゲスト種別が、編集で文字数の上限を超えることはできない。"""
    from app.services import qa as qa_service
    from app.services import qa_comment

    monkeypatch.setattr(qa_service, "GUEST_QUESTION_CHARS_LIMIT", 10)
    monkeypatch.setattr(qa_comment, "GUEST_COMMENT_CHARS_LIMIT", 10)
    _, _, base, as_ = qa
    client = as_("guest")
    item = create(client, base, question="あ" * 6)
    url = base + f"/qa-items/{item['id']}"
    comment = client.post(url + "/comments", json={"body": "い" * 6}).json()
    for target, field, version in (
        (url, "question", item["version"]),
        (f"{url}/comments/{comment['id']}", "body", comment["version"]),
    ):
        for size, code in ((11, 409), (10, 200)):
            response = client.patch(
                target, json={"version": version, field: "う" * size}
            )
            assert response.status_code == code, response.text
