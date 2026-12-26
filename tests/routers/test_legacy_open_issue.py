"""未決事項テーブル廃止後の過去の記録（OI-003、AC-34）を実PostgreSQLで検証する。

段階2で移したQ&A（旧ID・元のコード・元の要件定義書を持つ）と、旧IDを指したままの
承認・レビューコメント・関連付け・通知を用意し、表示が変わらないこと、旧IDへの
新しい記録は受け付けないこと、MCPのopen_issueが同じ引数で動くことを確かめる。
"""

from datetime import date

import pytest
from sqlalchemy import inspect, select

from app.models.notification import Notification
from app.models.qa import QaComment, QaItem, QaItemLink
from app.models.requirement import (
    RequirementApproval,
    RequirementChangeLog,
    RequirementRelation,
)
from app.models.user import UserType
from app.repositories.notification import NotificationRepository
from tests.helpers.auth import authorize_as
from tests.routers.test_mcp import api_headers, connect, operate

LEGACY_ID = 901


@pytest.fixture
def setup(
    client,
    db,
    monkeypatch,
    create_test_user,
    create_test_project,
    assign_project_role,
    create_test_requirement_document,
    create_test_requirement,
    create_test_requirement_target_comment,
):
    """移行後のQ&Aと、旧IDを指したままの過去の記録を用意する。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "mcp_enabled", True)
    monkeypatch.setattr(settings, "mcp_issuer_url", "http://127.0.0.1:8000")
    monkeypatch.setattr(settings, "mcp_resource_url", "http://127.0.0.1:8765/mcp")
    project = create_test_project()
    admin = create_test_user(email="admin@example.com", name="管理 花子")
    guest = create_test_user(email="guest@example.com", name="顧客 一郎")
    assign_project_role(user=admin, project=project, role_key="project_admin")
    assign_project_role(user=guest, project=project, role_key="member")
    guest.user_type = UserType.GUEST
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document, title="ログイン")
    item = QaItem(
        project_id=project.id,
        qa_code="QA-1",
        title="SSO範囲",
        question="対象の範囲を決める",
        status="awaiting_confirmation",
        visibility="customer",
        requirement_document_id=document.id,
        blocks_approval=True,
        due_date=date(2027, 1, 2),
        legacy_open_issue_id=LEGACY_ID,
        legacy_open_issue_code="ISSUE-1",
        legacy_document_id=document.id,
    )
    db.add(item)
    db.flush()
    db.add_all(
        [
            QaItemLink(
                project_id=project.id,
                qa_item_id=item.id,
                target_kind="requirement",
                target_id=str(requirement.id),
                container_id=document.id,
            ),
            RequirementApproval(
                document_id=document.id,
                target_type="open_issue",
                target_id=LEGACY_ID,
                status="approved",
                approver_id=admin.id,
                requested_by=admin.id,
            ),
            RequirementRelation(
                document_id=document.id,
                source_requirement_id=requirement.id,
                target_type="open_issue",
                target_id=str(LEGACY_ID),
                relation_type="depends_on",
            ),
        ]
    )
    db.commit()
    comment = create_test_requirement_target_comment(
        document=document,
        author=admin,
        target_type="open_issue",
        target_id=LEGACY_ID,
        body="廃止前のレビューコメント",
    )
    authorize_as(client, admin)
    return {
        "client": client,
        "project": project,
        "document": document,
        "requirement": requirement,
        "item": item,
        "comment": comment,
        "base": f"/projects/{project.id}",
        "admin": admin,
        "guest": guest,
    }


def test_table_and_api_are_retired(setup, db):
    """旧テーブルと旧APIはなく、旧IDへの新しいコメント・関連付けは受け付けない。"""
    client, base = setup["client"], setup["base"]
    assert "requirement_open_issues" not in inspect(db.get_bind()).get_table_names()
    assert client.get(base + "/open-issues").status_code == 404
    assert client.get(base + f"/open-issues/{LEGACY_ID}").status_code == 404
    comment = client.post(
        base + "/comments",
        json={"target_type": "open_issue", "target_id": LEGACY_ID, "body": "新規"},
    )
    assert comment.status_code == 404, comment.text
    relation = client.post(
        base + f"/requirements/{setup['requirement'].id}/relations",
        json={
            "target_type": "open_issue",
            "target_id": str(LEGACY_ID),
            "relation_type": "depends_on",
        },
    )
    assert relation.status_code == 404, relation.text


def test_past_records_still_display(setup, db):
    """承認・コメント・関連付け・通知・Q&Aの移行元表示は、旧IDのまま見える。"""
    client, base, item = setup["client"], setup["base"], setup["item"]
    params = {"target_type": "open_issue", "target_id": LEGACY_ID}
    approvals = client.get(base + "/approvals", params=params)
    assert approvals.status_code == 200, approvals.text
    assert [row["target_id"] for row in approvals.json()["items"]] == [LEGACY_ID]

    comments = client.get(base + "/comments", params=params)
    assert comments.status_code == 200, comments.text
    assert [row["body"] for row in comments.json()] == ["廃止前のレビューコメント"]

    relations = client.get(
        base + f"/requirements/{setup['requirement'].id}/relations"
    ).json()
    summary = relations[0]["target_summary"]
    assert (summary["code"], summary["title"]) == ("ISSUE-1", "SSO範囲")

    qa = client.get(base + f"/qa-items/{item.id}").json()
    assert (qa["legacy_open_issue_id"], qa["legacy_open_issue_code"]) == (
        LEGACY_ID,
        "ISSUE-1",
    )
    # ゲスト種別には移行元を返さない。
    authorize_as(client, setup["guest"])
    shared = client.get(base + f"/qa-items/{item.id}").json()
    assert (shared["legacy_open_issue_id"], shared["legacy_open_issue_code"]) == (
        None,
        None,
    )

    repository = NotificationRepository()
    notices = [
        Notification(target_type="open_issue", target_id=str(LEGACY_ID)),
        Notification(
            target_type="requirement_target_comment",
            target_id=str(setup["comment"].id),
        ),
    ]
    assert repository.available_targets(db, notices) == {
        ("open_issue", str(LEGACY_ID)),
        ("requirement_target_comment", str(setup["comment"].id)),
    }
    # 移行先のQ&Aを消すと、未決事項を消したときと同じく対象なしになる。
    item.deleted_at = item.updated_at
    db.commit()
    assert repository.available_targets(db, notices) == set()


def test_mcp_open_issue_keeps_contract(setup, db):
    """MCPのopen_issueは同じツール名・引数で移行先のQ&Aを読み、指摘を残す。"""
    client, project, item = setup["client"], setup["project"], setup["item"]
    direct, tokens, _ = connect(client, project.id)
    headers = api_headers(direct, tokens["access_token"])
    read = operate(
        direct,
        headers,
        "get_requirement_target",
        project.id,
        key=False,
        target_type="open_issue",
        target_id=LEGACY_ID,
    )
    assert read.status_code == 200, read.text
    body = read.json()
    assert (
        body["id"],
        body["issue_code"],
        body["status"],
        body["description"],
        body["related_requirement_id"],
        body["migrated_qa_code"],
    ) == (
        LEGACY_ID,
        "ISSUE-1",
        "in_review",
        "対象の範囲を決める",
        setup["requirement"].id,
        "QA-1",
    )
    data = {
        "target_type": "open_issue",
        "target_id": LEGACY_ID,
        "version": item.version,
        "field": "description",
        "quote": "範囲",
        "quote_start": 3,
        "body": "対象外も明記してください",
    }
    comment = operate(direct, headers, "comment_requirement", project.id, **data)
    assert comment.status_code == 200, comment.text
    saved = db.scalar(select(QaComment).where(QaComment.qa_item_id == item.id))
    assert saved.audience == "internal" and "対象外も明記" in saved.body
    stale = operate(
        direct,
        headers,
        "comment_requirement",
        project.id,
        **{**data, "version": item.version + 5},
    )
    assert stale.status_code == 409
    missing = operate(
        direct,
        headers,
        "get_requirement_target",
        project.id,
        key=False,
        target_type="open_issue",
        target_id=LEGACY_ID + 1,
    )
    assert missing.status_code == 404


def test_guest_type_follows_qa_visibility_in_past_records(setup, db):
    """移行先のQ&Aを社内限定・削除にすると、過去の記録もゲスト種別に出ない。"""
    client, base, item = setup["client"], setup["base"], setup["item"]
    # 廃止前に残った変更履歴。コメントの履歴はコメント先を値に持つ。
    target = {"target_type": "open_issue", "target_id": LEGACY_ID}
    db.add_all(
        [
            RequirementChangeLog(
                document_id=setup["document"].id,
                target_type="open_issue",
                target_id=LEGACY_ID,
                action="updated",
                new_value={"title": "SSO範囲"},
            ),
            RequirementChangeLog(
                document_id=setup["document"].id,
                target_type="comment",
                target_id=setup["comment"].id,
                action="created",
                new_value={**target, "body": "廃止前のレビューコメント"},
            ),
        ]
    )
    db.commit()

    def seen():
        """過去の記録の読み取り経路ごとに、内容が見えるかを返す。"""
        logs = client.get(base + "/change-logs", params={"page_size": 100})
        relations = client.get(
            base + f"/requirements/{setup['requirement'].id}/relations"
        )
        exported = client.post(
            base + f"/requirement-documents/{setup['document'].id}/exports",
            json={
                "format": "markdown",
                "include_comments": True,
                "include_change_logs": True,
            },
        )
        for response in (logs, relations, exported):
            assert response.status_code == 200, response.text
        # 出力の操作も履歴に残るため、件数ではなく対象の種類で見る。
        kinds = {row["target_type"] for row in logs.json()["items"]}
        return {
            "comments": client.get(base + "/comments", params=target).status_code
            == 200,
            "issue_log": "requirement_open_issue" in kinds,
            "comment_log": "requirement_comment" in kinds,
            "relation": "SSO範囲" in relations.text,
            "export": "廃止前のレビューコメント" in exported.text,
        }

    authorize_as(client, setup["guest"])
    assert all(seen().values()), seen()
    item.visibility = "internal"
    db.commit()
    assert not any(seen().values()), seen()
    authorize_as(client, setup["admin"])
    assert all(seen().values()), seen()
    item.visibility = "customer"
    item.deleted_at = item.updated_at
    db.commit()
    authorize_as(client, setup["guest"])
    assert not any(seen().values()), seen()


def test_past_notifications_follow_qa_visibility_for_guest_type(setup, db):
    """旧IDを指す通知も、移行先が社内限定になった後はゲスト種別に内容を見せない。"""
    notices = [
        Notification(target_type="open_issue", target_id=str(LEGACY_ID)),
        Notification(
            target_type="requirement_target_comment",
            target_id=str(setup["comment"].id),
        ),
    ]
    repository = NotificationRepository()
    assert repository.guest_hidden_targets(db, notices) == set()
    setup["item"].visibility = "internal"
    db.commit()
    assert repository.guest_hidden_targets(db, notices) == {
        ("open_issue", str(LEGACY_ID)),
        ("requirement_target_comment", str(setup["comment"].id)),
    }


def test_mcp_hides_internal_fields_and_records_from_guest_type(setup, db):
    """MCPでも、ゲスト種別には社内向けの項目と、社内限定にした後の記録を返さない。"""
    client, project, item = setup["client"], setup["project"], setup["item"]
    item.impact_scope = "社内向けの影響範囲"
    db.commit()
    authorize_as(client, setup["guest"])
    direct, tokens, _ = connect(client, project.id)
    headers = api_headers(direct, tokens["access_token"])

    def read(tool):
        return operate(
            direct,
            headers,
            tool,
            project.id,
            key=False,
            target_type="open_issue",
            target_id=LEGACY_ID,
        )

    shown = read("get_requirement_target")
    assert shown.status_code == 200, shown.text
    assert shown.json()["title"] == "SSO範囲"
    assert shown.json()["impact_scope"] is None
    assert shown.json()["blocks_approval"] is False
    assert read("list_requirement_comments").json()["total"] == 1
    item.visibility = "internal"
    db.commit()
    assert read("get_requirement_target").status_code == 404
    assert read("list_requirement_comments").status_code == 404
