"""招待ゲストのQ&A（QA-007・QA-008、AC-24〜26・28・29）を実PostgreSQLで検証する。"""

import csv
import io
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.models.artifact_publication_access import ProjectGuestParticipation
from app.models.audit_log import AuditLog
from app.models.notification import Notification
from app.models.tenant import TenantMember
from app.services.qa import GUEST_VISIBLE_ACTIONS
from tests.helpers.auth import authorize_as


@pytest.fixture
def guest_qa(client, db, create_test_user, create_test_project, assign_project_role):
    """社内の管理者・メンバー・閲覧者と、組織に所属しない招待ゲスト2名を用意する。"""
    project = create_test_project()
    other_project = create_test_project()
    users = {}
    for key, role in (
        ("admin", "project_admin"),
        ("member", "member"),
        ("viewer", "viewer"),
    ):
        users[key] = create_test_user(email=f"{key}@example.com", name=key)
        assign_project_role(user=users[key], project=project, role_key=role)
    parts = {}
    for key, target in (("guest", project), ("outsider", other_project)):
        user = create_test_user(email=f"{key}@example.com", name=f"顧客{key}")
        db.execute(
            update(TenantMember)
            .where(TenantMember.user_id == user.id)
            .values(status="removed")
        )
        user.user_type = "guest"
        part = ProjectGuestParticipation(
            id=uuid4(),
            project_id=target.id,
            user_id=user.id,
            generation=1,
            display_label=f"{key}窓口",
            status="active",
            version=1,
            expires_at=datetime.now(UTC) + timedelta(days=7),
            created_by=users["admin"].id,
        )
        db.add(part)
        users[key] = user
        parts[key] = part
    db.commit()

    def as_(key):
        authorize_as(client, users[key])
        return client

    return project, users, parts, as_


def shared(part, suffix=""):
    return f"/shared/projects/{part.id}/qa-items{suffix}"


def ok(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def revoke(client, project, part):
    """既存の参加失効APIで世代を失効させる。"""
    ok(
        client.post(
            f"/projects/{project.id}/guest-participations/{part.id}/revoke",
            json={
                "version": part.version,
                "request_id": str(uuid4()),
                "reason": "検証",
            },
        )
    )


def activity(client):
    return ok(client.get("/shared/activity"))["items"]


def test_guest_reads_customer_qa_answers_and_asks(guest_qa, db):
    project, users, parts, as_ = guest_qa
    base = f"/projects/{project.id}"
    guest, part = users["guest"], parts["guest"]

    # 社内側：回答者にできる参加中のゲストを取得し、顧客公開の質問に割り当てる。
    client = as_("admin")
    candidates = ok(client.get(base + "/qa-guest-answerers"))["items"]
    assert [(c["id"], c["display_label"]) for c in candidates] == [
        (guest.id, "guest窓口")
    ]
    internal = ok(client.post(base + "/qa-items", json={"title": "社内限定"}), 201)
    assert (
        client.post(
            base + "/qa-items", json={"title": "社内", "answerer_id": guest.id}
        ).status_code
        == 400
    )
    asked = ok(
        client.post(
            base + "/qa-items",
            json={
                "title": "帳票の締め日",
                "question": "月末で良いか",
                "visibility": "customer",
                "answerer_id": guest.id,
            },
        ),
        201,
    )
    ok(
        client.post(
            f"{base}/qa-items/{asked['id']}/comments",
            json={"body": "社内メモ", "audience": "internal"},
        ),
        201,
    )
    public_comment = ok(
        client.post(
            f"{base}/qa-items/{asked['id']}/comments",
            json={"body": "補足です", "audience": "customer"},
        ),
        201,
    )
    internal_comment_id = client.get(f"{base}/qa-items/{asked['id']}/comments").json()[
        "items"
    ][0]["id"]
    assert as_("viewer").get(base + "/qa-guest-answerers").status_code == 403

    # ゲスト：顧客公開の質問・顧客向けコメント・見せてよい履歴だけが返る（AC-24）。
    client = as_("guest")
    notices = activity(client)
    assert [(n["kind"], n["title"], n["qa_item_id"]) for n in notices] == [
        ("qa_assigned", "QA-2 帳票の締め日", asked["id"])
    ]
    assert notices[0]["participation_id"] == str(part.id)
    assert notices[0]["publication_id"] is None
    listing = ok(client.get(shared(part)))
    assert [item["qa_code"] for item in listing["items"]] == ["QA-2"]
    assert listing["items"][0]["requirement_document_id"] is None
    assert ok(client.get(shared(part, "/summary")))["awaiting_answer"] == 1
    # 出力も顧客公開の質問だけで、関連項目の列を含めない（AC-35）。
    exported = client.get(shared(part, "/export"), params={"format": "csv"})
    assert exported.status_code == 200, exported.text
    rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert rows[0][-1] == "公開範囲" and "関連項目" not in rows[0]
    assert [row[0] for row in rows[1:]] == ["QA-2"]
    assert client.get(shared(part, f"/{internal['id']}")).status_code == 404
    assert client.get(shared(part, f"/{internal['id']}/comments")).status_code == 404
    comments = ok(client.get(shared(part, f"/{asked['id']}/comments")))["items"]
    assert [c["id"] for c in comments] == [public_comment["id"]]
    logs = ok(client.get(shared(part, f"/{asked['id']}/change-logs")))["items"]
    assert logs and {log["action"] for log in logs} <= GUEST_VISIBLE_ACTIONS
    # 社内のAPIは案件所属がないため使えない。
    assert client.get(base + "/qa-items").status_code == 403

    # 回答：自分が回答者の質問だけ（AC-25、Q-02）。社内の質問者に通知する。
    answered = ok(
        client.post(
            shared(part, f"/{asked['id']}/answer"),
            json={"version": asked["version"], "answer": "月末で問題ありません"},
        )
    )
    assert answered["status"] == "awaiting_confirmation"
    assert db.scalar(
        select(Notification.id).where(
            Notification.recipient_user_id == users["admin"].id,
            Notification.type == "qa_answered",
            Notification.target_id == str(asked["id"]),
        )
    )
    assert (
        client.post(
            shared(part, f"/{asked['id']}/accept"),
            json={"version": answered["version"]},
        ).status_code
        == 403
    )

    # 起票は顧客公開に固定され、回答者・分類は付かない。
    mine = ok(
        client.post(
            shared(part),
            json={
                "title": "納品形式の確認",
                "visibility": "internal",
                "answerer_id": users["member"].id,
            },
        ),
        201,
    )
    assert mine["visibility"] == "customer"
    assert mine["answerer"] is None
    assert mine["asker"]["id"] == guest.id
    assert (
        client.post(
            shared(part, f"/{mine['id']}/answer"),
            json={"version": mine["version"], "answer": "自分で回答"},
        ).status_code
        == 403
    )

    # 顧客向けコメントだけを投稿できる。社内向けコメントへの返信は見つからない扱い。
    comment = ok(
        client.post(
            shared(part, f"/{mine['id']}/comments"),
            json={"body": "急ぎではありません", "audience": "internal"},
        ),
        201,
    )
    assert comment["audience"] == "customer"
    assert (
        client.post(
            shared(part, f"/{asked['id']}/comments"),
            json={"body": "返信", "parent_comment_id": internal_comment_id},
        ).status_code
        == 404
    )

    # 社内が回答→ゲストに共有通知→差し戻し→再回答→了承。
    client = as_("member")
    current = client.get(f"{base}/qa-items/{mine['id']}").json()
    current = ok(
        client.post(
            f"{base}/qa-items/{mine['id']}/answer",
            json={"version": current["version"], "answer": "PDFです"},
        )
    )
    client = as_("guest")
    assert "qa_answered" in {n["kind"] for n in activity(client)}
    returned = ok(
        client.post(
            shared(part, f"/{mine['id']}/return"),
            json={"version": current["version"], "comment": "Excelも必要です"},
        )
    )
    assert returned["status"] == "awaiting_answer"
    audiences = {
        c["body"]: c["audience"]
        for c in ok(client.get(shared(part, f"/{mine['id']}/comments")))["items"]
    }
    assert audiences["Excelも必要です"] == "customer"
    client = as_("member")
    assert db.scalar(
        select(Notification.id).where(
            Notification.recipient_user_id == users["member"].id,
            Notification.type == "qa_returned",
        )
    )
    current = ok(
        client.post(
            f"{base}/qa-items/{mine['id']}/answer",
            json={"version": returned["version"], "answer": "PDFとExcelです"},
        )
    )
    client = as_("guest")
    resolved = ok(
        client.post(
            shared(part, f"/{mine['id']}/accept"),
            json={"version": current["version"]},
        )
    )
    assert resolved["status"] == "resolved"
    assert db.scalar(
        select(Notification.id).where(
            Notification.recipient_user_id == users["member"].id,
            Notification.type == "qa_resolved",
        )
    )

    # 取り下げ。既読は本人の現在の通知だけ。
    extra = ok(client.post(shared(part), json={"title": "不要になった質問"}), 201)
    withdrawn = ok(
        client.post(
            shared(part, f"/{extra['id']}/withdraw"),
            json={"version": extra["version"], "reason": "別途確認済み"},
        )
    )
    assert withdrawn["status"] == "withdrawn"
    notice = activity(client)[0]
    assert ok(client.post(f"/shared/activity/{notice['id']}/read"))["read_at"]


def test_guest_boundaries_and_visibility_change(guest_qa, db):
    project, users, parts, as_ = guest_qa
    base = f"/projects/{project.id}"
    guest, part = users["guest"], parts["guest"]
    client = as_("admin")
    asked = ok(
        client.post(
            base + "/qa-items",
            json={
                "title": "顧客確認",
                "visibility": "customer",
                "answerer_id": guest.id,
            },
        ),
        201,
    )

    # 別案件のゲストは、自分の参加IDでも他案件の質問を参照できない（AC-26）。
    client = as_("outsider")
    outsider = parts["outsider"]
    assert ok(client.get(shared(outsider)))["total"] == 0
    assert client.get(shared(outsider, f"/{asked['id']}")).status_code == 404
    assert client.get(shared(part)).status_code == 404
    assert client.post(shared(part), json={"title": "なりすまし"}).status_code == 404

    # 別案件にだけ参加しているゲストは回答者にできない。
    client = as_("admin")
    assert (
        client.patch(
            f"{base}/qa-items/{asked['id']}",
            json={"version": asked["version"], "answerer_id": users["outsider"].id},
        ).status_code
        == 400
    )

    # 公開範囲の変更は管理者だけ。ゲストが回答者のままでは社内限定にできない（AC-28）。
    client = as_("member")
    assert (
        client.patch(
            f"{base}/qa-items/{asked['id']}",
            json={"version": asked["version"], "visibility": "internal"},
        ).status_code
        == 403
    )
    client = as_("admin")
    assert (
        client.patch(
            f"{base}/qa-items/{asked['id']}",
            json={"version": asked["version"], "visibility": "internal"},
        ).status_code
        == 400
    )
    client = as_("guest")
    assert ok(client.get(shared(part, f"/{asked['id']}")))["title"] == "顧客確認"
    assert len(activity(client)) == 1
    client = as_("admin")
    changed = ok(
        client.patch(
            f"{base}/qa-items/{asked['id']}",
            json={
                "version": asked["version"],
                "visibility": "internal",
                "answerer_id": None,
            },
        )
    )
    assert changed["visibility"] == "internal"
    assert db.scalar(
        select(AuditLog.id).where(
            AuditLog.event_type == "qa_item.visibility_changed",
            AuditLog.resource_id == asked["id"],
        )
    )
    client = as_("guest")
    assert client.get(shared(part, f"/{asked['id']}")).status_code == 404
    assert ok(client.get(shared(part)))["total"] == 0
    assert activity(client) == []

    # 期限切れ・失効・世代違いはすべて拒否する。
    mine = ok(client.post(shared(part), json={"title": "期限前の質問"}), 201)
    short = ProjectGuestParticipation(
        id=uuid4(),
        project_id=project.id,
        user_id=users["outsider"].id,
        generation=1,
        display_label="短期",
        status="active",
        version=1,
        expires_at=datetime.now(UTC) + timedelta(seconds=2),
        created_by=users["admin"].id,
    )
    db.add(short)
    db.commit()
    client = as_("outsider")
    assert ok(client.get(shared(short)))["total"] == 1
    time.sleep(2.2)
    assert client.get(shared(short)).status_code == 404
    assert client.get(shared(short, f"/{mine['id']}")).status_code == 404
    revoke(as_("admin"), project, part)
    client = as_("guest")
    renewed = ProjectGuestParticipation(
        id=uuid4(),
        project_id=project.id,
        user_id=guest.id,
        generation=2,
        display_label="guest窓口",
        status="active",
        version=1,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        created_by=users["admin"].id,
    )
    db.add(renewed)
    db.commit()
    assert client.get(shared(part)).status_code == 404
    assert [i["id"] for i in ok(client.get(shared(renewed)))["items"]] == [mine["id"]]

    # 参加が切れた後に残った質問は、管理者が理由を付けて代理で取り下げられる。
    revoke(as_("admin"), project, renewed)
    assert as_("guest").get(shared(renewed)).status_code == 404
    client = as_("admin")
    assert client.get(base + "/qa-guest-answerers").json()["items"] == []
    closed = ok(
        client.post(
            f"{base}/qa-items/{mine['id']}/withdraw",
            json={"version": mine["version"], "reason": "顧客の参加終了"},
        )
    )
    assert closed["status"] == "withdrawn"


def test_history_recorded_while_internal_stays_hidden_from_guests(guest_qa):
    """社内限定の間の値や理由は、顧客公開に変えたあともゲストの履歴に出さない。"""
    project, _, parts, as_ = guest_qa
    url = f"/projects/{project.id}/qa-items"
    client = as_("admin")

    def patch(item, **data):
        body = {"version": item["version"], **data}
        return ok(client.patch(f"{url}/{item['id']}", json=body))

    item = ok(client.post(url, json={"title": "社内の題名"}), 201)
    item = patch(item, question="社内の下書き")
    item = ok(
        client.post(
            f"{url}/{item['id']}/withdraw",
            json={"version": item["version"], "reason": "社内の理由"},
        )
    )
    item = ok(
        client.post(f"{url}/{item['id']}/reopen", json={"version": item["version"]})
    )
    # 公開と同時に変えた項目も、変更前の値は社内限定の間のもの。
    item = patch(item, visibility="customer", title="公開の題名", question="公開の質問")
    item = patch(item, title="公開後の題名")
    # 社内限定へ戻すのと同時に変えた値も見せない。
    item = patch(item, title="再び社内の題名", visibility="internal")
    item = patch(item, visibility="customer", title="最後の題名")

    shown = ok(as_("guest").get(shared(parts["guest"], f"/{item['id']}/change-logs")))
    assert [
        (log["field_name"], log["old_value"], log["new_value"], log["reason"])
        for log in shown["items"]
    ] == [("title", "公開の題名", "公開後の題名", None)]
    # 社内の履歴にはすべて残る。
    everything = ok(as_("admin").get(f"{url}/{item['id']}/change-logs"))["items"]
    assert any(log["old_value"] == "社内の下書き" for log in everything)
    assert any(log["reason"] == "社内の理由" for log in everything)


def test_guest_posts_are_bounded(guest_qa, monkeypatch):
    """ゲスト1人の質問とコメントは件数・文字数で止め、社内の操作は止めない。"""
    from app.services import qa, qa_comment

    monkeypatch.setattr(qa, "GUEST_QUESTION_LIMIT", 2)
    monkeypatch.setattr(qa, "GUEST_QUESTION_CHARS_LIMIT", 10)
    monkeypatch.setattr(qa_comment, "GUEST_COMMENT_LIMIT", 2)
    monkeypatch.setattr(qa_comment, "GUEST_COMMENT_CHARS_LIMIT", 10)
    project, _, parts, as_ = guest_qa
    part = parts["guest"]
    base = f"/projects/{project.id}/qa-items"

    client = as_("guest")
    first = ok(
        client.post(shared(part), json={"title": "1", "question": "あ" * 6}), 201
    )
    too_long = client.post(shared(part), json={"title": "2", "question": "あ" * 5})
    assert too_long.status_code == 409
    assert too_long.json()["code"] == "QA_GUEST_QUESTION_LIMIT"
    second = ok(client.post(shared(part), json={"title": "2"}), 201)
    assert client.post(shared(part), json={"title": "3"}).status_code == 409
    # 自分で取り下げても枠は空かない。
    ok(
        client.post(
            shared(part, f"/{second['id']}/withdraw"),
            json={"version": second["version"], "reason": "不要"},
        )
    )
    assert client.post(shared(part), json={"title": "3"}).status_code == 409

    comments = shared(part, f"/{first['id']}/comments")
    ok(client.post(comments, json={"body": "い" * 6}), 201)
    assert client.post(comments, json={"body": "い" * 5}).status_code == 409
    ok(client.post(comments, json={"body": "2件目"}), 201)
    refused = client.post(comments, json={"body": "3"})
    assert refused.status_code == 409
    assert refused.json()["code"] == "QA_GUEST_COMMENT_LIMIT"

    client = as_("member")
    ok(client.post(base, json={"title": "社内の質問", "question": "う" * 20}), 201)
    ok(client.post(f"{base}/{first['id']}/comments", json={"body": "う" * 20}), 201)


def test_guest_type_member_does_not_receive_guest_answerers(
    guest_qa, db, create_test_user, assign_project_role
):
    """案件メンバーのゲスト種別に、ほかの招待ゲストの氏名を返さない。"""
    project, users, _, as_ = guest_qa
    member = create_test_user(email="guest-member@example.com", name="別の顧客")
    assign_project_role(user=member, project=project, role_key="member")
    member.user_type = "guest"
    db.commit()
    users["guest_member"] = member
    url = f"/projects/{project.id}/qa-guest-answerers"
    assert len(ok(as_("member").get(url))["items"]) == 1
    assert ok(as_("guest_member").get(url))["items"] == []


def test_guest_question_is_recorded_in_organization_audit_log(guest_qa, db):
    """組織に所属しないゲストの起票も、案件を持つ組織の監査ログに残す。"""
    project, users, parts, as_ = guest_qa
    ok(as_("guest").post(shared(parts["guest"]), json={"title": "質問"}), 201)
    tenants = db.scalars(
        select(AuditLog.tenant_id).where(AuditLog.actor_user_id == users["guest"].id)
    ).all()
    assert tenants and set(tenants) == {project.tenant_id}


def test_guest_is_marked_with_the_label_given_by_the_inviter(guest_qa, db):
    """社員を名乗る氏名にも印を付け、呼び名は社内にだけ見せる。"""
    project, users, parts, as_ = guest_qa
    users["guest"].name = "admin"
    db.commit()
    asked = ok(
        as_("guest").post(
            shared(parts["guest"]), json={"title": "質問", "question": "確認したい"}
        ),
        201,
    )
    assert asked["asker"]["name"] == "admin（ゲスト）"
    path = f"/projects/{project.id}/qa-items/{asked['id']}"
    assert ok(as_("admin").get(path))["asker"]["name"] == "admin（ゲスト：guest窓口）"
    # 参加を失効した後も、過去の記録の印は残す。
    revoke(as_("admin"), project, parts["guest"])
    assert ok(as_("admin").get(path))["asker"]["name"] == "admin（ゲスト：guest窓口）"
    own = ok(
        as_("admin").post(f"/projects/{project.id}/qa-items", json={"title": "社内"}),
        201,
    )
    assert own["asker"]["name"] == "admin"
