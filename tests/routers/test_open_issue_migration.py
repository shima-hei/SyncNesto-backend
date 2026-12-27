"""未決事項からQ&Aへの移行（OI-002、AC-33）を実PostgreSQLで検証する。

全状態の未決事項と、それを対象にした変更履歴・レビューコメントを用意し、
試行・本移行・ロールバックで件数・内容・状態の対応、過去の記録の表示、
承認判定、出力、MCPの互換を確かめる。
"""

from datetime import date
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.core.exceptions import BadRequestError
from app.db.session import session_local
from app.models.qa import QaComment, QaItem, QaItemLink
from app.models.requirement import RequirementOpenIssue
from app.models.user import UserType
from app.services.open_issue_migration import (
    MigrationResult,
    MigrationScope,
    OpenIssueMigration,
)
from tests.helpers.auth import authorize_as
from tests.routers.test_mcp import api_headers, connect, operate

STATUSES = ("open", "in_review", "resolved", "closed")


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
):
    """全状態の未決事項と、それを対象にした過去の記録を用意する。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "mcp_enabled", True)
    monkeypatch.setattr(settings, "mcp_issuer_url", "http://127.0.0.1:8000")
    monkeypatch.setattr(settings, "mcp_resource_url", "http://127.0.0.1:8765/mcp")
    project = create_test_project()
    admin = create_test_user(email="admin@example.com", name="管理 花子")
    member = create_test_user(email="member@example.com", name="回答 太郎")
    outsider = create_test_user(email="outsider@example.com", name="部外 三郎")
    approver = create_test_user(email="approver@example.com", name="承認 四郎")
    assign_project_role(user=admin, project=project, role_key="project_admin")
    assign_project_role(user=member, project=project, role_key="member")
    assign_project_role(user=approver, project=project, role_key="project_admin")
    guest = create_test_user(email="guest@example.com", name="顧客 一郎")
    assign_project_role(user=guest, project=project, role_key="member")
    guest.user_type = UserType.GUEST
    db.commit()
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document, title="ログイン")
    authorize_as(client, admin)
    base = f"/projects/{project.id}"
    issues = {}
    for index, status in enumerate(STATUSES, start=1):
        response = client.post(
            base + "/open-issues",
            json={
                "document_id": document.id,
                "title": f"論点{index}",
                "description": f"説明{index}",
                "impact_scope": f"画面{index}",
                "assignee_id": member.id,
                "due_date": f"2027-01-0{index}",
                "status": status,
                "resolution": f"解決{index}" if status != "open" else None,
                "related_requirement_id": requirement.id,
                "blocks_approval": True,
            },
        )
        assert response.status_code == 201, response.text
        issues[status] = response.json()
    # 担当者が案件外の人。移行先では回答者を外して警告する。
    # 新しく選ぶことはできないため、制限より前に保存されたデータをDBで再現する。
    orphan = client.post(
        base + "/open-issues",
        json={
            "document_id": document.id,
            "title": "部外者の論点",
            "blocks_approval": False,
        },
    ).json()
    db.execute(
        update(RequirementOpenIssue)
        .where(RequirementOpenIssue.id == orphan["id"])
        .values(assignee_id=outsider.id)
    )
    db.commit()
    orphan["assignee_id"] = outsider.id
    deleted = client.post(
        base + "/open-issues",
        json={"document_id": document.id, "title": "削除済み"},
    ).json()
    assert client.delete(base + f"/open-issues/{deleted['id']}").status_code == 204
    # 過去の記録：変更履歴とレビューコメントがopen_issueを対象にしている。
    first = issues["open"]
    updated = client.patch(
        base + f"/open-issues/{first['id']}",
        json={"version": first["version"], "description": "説明1（更新）"},
    )
    assert updated.status_code == 200, updated.text
    issues["open"] = updated.json()
    comment = client.post(
        base + "/comments",
        json={
            "target_type": "open_issue",
            "target_id": first["id"],
            "body": "移行前のレビューコメント",
        },
    )
    assert comment.status_code == 201, comment.text
    return {
        "client": client,
        "project": project,
        "document": document,
        "requirement": requirement,
        "base": base,
        "doc_url": base + f"/requirement-documents/{document.id}",
        "issues": issues,
        "orphan": orphan,
        "deleted": deleted,
        "comment": comment.json(),
        "users": {
            "admin": admin,
            "member": member,
            "approver": approver,
            "guest": guest,
        },
    }


def _scope(project, include_deleted: bool) -> MigrationScope:
    return MigrationScope(
        tenant_id=project.tenant_id,
        project_id=project.id,
        include_deleted=include_deleted,
    )


def migration_report(project, include_deleted=False) -> dict[str, Any]:
    """管理スクリプトと同じく、組織を固定した別セッションで事前報告を作る。"""
    with session_local() as work:
        work.info["tenant_id"] = project.tenant_id
        return OpenIssueMigration().report(work, _scope(project, include_deleted))


def run(project, command, include_deleted=False, **options) -> MigrationResult:
    """管理スクリプトと同じく、組織を固定した別セッションで移行・ロールバックする。"""
    scope = _scope(project, include_deleted)
    with session_local() as work:
        work.info["tenant_id"] = project.tenant_id
        service = OpenIssueMigration()
        if command == "migrate":
            return service.migrate(work, scope, actor_id=None, **options)
        return service.rollback(work, scope, actor_id=None, **options)


def count(db, model) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model))


def blockers(setup):
    users, client = setup["users"], setup["client"]
    response = client.post(
        setup["doc_url"] + "/formal-approval-requests/preview",
        json={
            "document_version": setup["document"].version,
            "participant_ids": [users["approver"].id],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["blockers"]


def export(setup, fmt="markdown") -> str:
    response = setup["client"].post(setup["doc_url"] + "/exports", json={"format": fmt})
    assert response.status_code == 200, response.text
    return response.json()["content"]


def test_report_dry_run_apply_and_compatibility(setup, db):
    """事前報告・試行・本移行で件数・内容・状態が照合でき、過去の記録と互換が保たれる。"""
    project, base, client = setup["project"], setup["base"], setup["client"]
    issues = setup["issues"]

    report = migration_report(project)
    assert report["count"] == 5
    assert report["deleted_remaining"] == 1
    assert report["statuses"] == {
        "open": 2,
        "in_review": 1,
        "resolved": 1,
        "closed": 1,
    }
    # Q-04：承認前解決ありの「クローズ」は、移行後に承認を止めなくなる。
    assert [row["issue_code"] for row in report["closed_blocking_approval"]] == [
        issues["closed"]["issue_code"]
    ]
    before = {row["id"] for row in blockers(setup) if row["kind"] == "open_issue"}
    assert before == {
        str(issues[status]["id"]) for status in ("open", "in_review", "closed")
    }

    # 試行はDBを変えない。照合表は本移行と同じ。
    trial = run(project, "migrate", dry_run=True)
    assert trial.summary()["count"] == 5
    assert count(db, QaItem) == 0
    assert count(db, QaItemLink) == 0

    applied = run(project, "migrate", dry_run=False)
    summary = applied.summary()
    assert summary["count"] == 5
    assert summary["status_mapping"] == {
        "open->awaiting_answer": 2,
        "in_review->awaiting_confirmation": 1,
        "resolved->resolved": 1,
        "closed->withdrawn": 1,
    }
    assert summary["warnings"] == 1
    assert [row["changed"] for row in summary["blocking_changes"]] == [True]
    assert [row["qa_code"] for row in applied.rows] == [
        "QA-1",
        "QA-2",
        "QA-3",
        "QA-4",
        "QA-5",
    ]
    # 二度目は対象なし（再実行しても重複しない）。
    assert run(project, "migrate", dry_run=False).summary()["count"] == 0

    db.expire_all()
    items = {item.legacy_open_issue_id: item for item in db.scalars(select(QaItem))}
    first = items[issues["open"]["id"]]
    assert (
        first.title,
        first.question,
        first.status,
        first.answerer_id,
        first.due_date,
        first.impact_scope,
        first.blocks_approval,
        first.requirement_document_id,
        first.visibility,
    ) == (
        "論点1",
        "説明1（更新）",
        "awaiting_answer",
        setup["users"]["member"].id,
        date(2027, 1, 1),
        "画面1",
        True,
        setup["document"].id,
        "customer",
    )
    closed = items[issues["closed"]["id"]]
    assert (closed.status, closed.answer, closed.withdrawn_reason) == (
        "withdrawn",
        "解決4",
        "未決事項のクローズから移行しました",
    )
    assert items[setup["orphan"]["id"]].answerer_id is None
    link = db.scalar(select(QaItemLink).where(QaItemLink.qa_item_id == first.id))
    assert (link.target_kind, link.target_id, link.container_id) == (
        "requirement",
        str(setup["requirement"].id),
        setup["document"].id,
    )
    # 元の未決事項は書き換えず残す。
    original = db.get(RequirementOpenIssue, issues["open"]["id"])
    assert (original.status, original.version) == ("open", issues["open"]["version"])

    # Q&A側に元の未決事項コードを返す。
    read = client.get(base + f"/qa-items/{first.id}").json()
    assert read["legacy_open_issue_code"] == issues["open"]["issue_code"]

    # 一覧・件数は移行先のQ&Aで数え、旧の未決事項としては出さない。
    listed = client.get(
        base + "/open-issues", params={"document_id": setup["document"].id}
    ).json()
    assert listed["total"] == 0
    management = client.get(setup["doc_url"] + "/review-management").json()
    assert management["open_issue_count"] == 0
    assert (
        management["open_qa_count"],
        management["blocking_qa_count"],
        management["resolved_qa_count"],
    ) == (3, 2, 2)
    # 承認判定：クローズ→取り下げは承認を止めない（Q-04で了承を得る点）。
    assert {row["title"] for row in blockers(setup)} == {"QA-1 論点1", "QA-2 論点2"}

    # 過去の記録：個別取得・変更履歴・レビューコメントはそのまま読め、移行先が分かる。
    old = client.get(base + f"/open-issues/{issues['open']['id']}").json()
    assert (old["description"], old["migrated_qa_code"]) == ("説明1（更新）", "QA-1")
    logs = client.get(
        base + "/change-logs",
        params={"target_type": "open_issue", "target_id": issues["open"]["id"]},
    ).json()
    assert logs["total"] >= 2
    comments = client.get(
        base + "/comments",
        params={"target_type": "open_issue", "target_id": issues["open"]["id"]},
    ).json()
    assert [row["body"] for row in comments] == ["移行前のレビューコメント"]
    # 移行済みの未決事項は読み取り専用。
    for response in (
        client.patch(
            base + f"/open-issues/{old['id']}",
            json={"version": old["version"], "title": "x"},
        ),
        client.delete(base + f"/open-issues/{old['id']}"),
    ):
        assert response.status_code == 409, response.text

    # 出力の未決事項の章は紐付いたQ&Aから作る。
    markdown = export(setup)
    assert "### QA-1 論点1" in markdown
    assert "- ステータス: 取り下げ" in markdown
    assert issues["open"]["issue_code"] not in markdown
    html = export(setup, "html")
    assert "QA-4 論点4" in html

    # 移行先は顧客公開。ゲスト種別にも要件定義書の未決事項として見え、出力にも載る。
    authorize_as(client, setup["users"]["guest"])
    seen = client.get(
        base + "/qa-items", params={"requirement_document_id": setup["document"].id}
    ).json()
    assert seen["total"] == 5
    assert {row["legacy_open_issue_code"] for row in seen["items"]} == {None}
    assert "### QA-1 論点1" in export(setup)
    authorize_as(client, setup["users"]["admin"])


def test_mcp_open_issue_reads_and_writes_migrated_qa(setup, db):
    """MCPのopen_issueは同じツール名・引数で、移行先のQ&Aを読み書きする。"""
    project, base, client = setup["project"], setup["base"], setup["client"]
    issue = setup["issues"]["in_review"]
    run(project, "migrate", dry_run=False)
    item = db.scalar(select(QaItem).where(QaItem.legacy_open_issue_id == issue["id"]))
    # Q&Aで編集した内容が、MCPのopen_issueに見える。
    edited = client.patch(
        base + f"/qa-items/{item.id}",
        json={"version": item.version, "question": "Q&Aで直した説明"},
    )
    assert edited.status_code == 200, edited.text
    version = edited.json()["version"]

    direct, tokens, _ = connect(client, project.id)
    headers = api_headers(direct, tokens["access_token"])
    read = operate(
        direct,
        headers,
        "get_requirement_target",
        project.id,
        key=False,
        target_type="open_issue",
        target_id=issue["id"],
    )
    assert read.status_code == 200, read.text
    body = read.json()
    assert (
        body["issue_code"],
        body["description"],
        body["status"],
        body["resolution"],
        body["version"],
        body["migrated_qa_code"],
    ) == (issue["issue_code"], "Q&Aで直した説明", "in_review", "解決2", version, "QA-2")

    data = {
        "target_type": "open_issue",
        "target_id": issue["id"],
        "version": version,
        "field": "description",
        "quote": "直した",
        "quote_start": 4,
        "body": "根拠を追記してください",
    }
    comment = operate(direct, headers, "comment_requirement", project.id, **data)
    assert comment.status_code == 200, comment.text
    assert comment.json()["qa_code"] == "QA-2"
    db.expire_all()
    saved = db.scalar(select(QaComment).where(QaComment.qa_item_id == item.id))
    assert saved.audience == "internal"
    assert "根拠を追記してください" in saved.body
    stale = operate(
        direct, headers, "comment_requirement", project.id, **{**data, "quote_start": 0}
    )
    assert stale.status_code == 409


def test_rollback_restores_and_writes_back_changes(setup, db):
    """ロールバックは元に戻し、移行後の変更は元の未決事項へ書き戻す。"""
    project, base, client = setup["project"], setup["base"], setup["client"]
    issues = setup["issues"]
    run(project, "migrate", dry_run=False)
    item = db.scalar(
        select(QaItem).where(QaItem.legacy_open_issue_id == issues["open"]["id"])
    )
    answered = client.post(
        base + f"/qa-items/{item.id}/answer",
        json={"version": item.version, "answer": "Q&Aで回答"},
    )
    assert answered.status_code == 200, answered.text
    commented = client.post(
        base + f"/qa-items/{item.id}/comments", json={"body": "移行後のコメント"}
    )
    assert commented.status_code == 201, commented.text

    # 移行後に増えた記録があると、指定なしでは戻さない。試行では何も変えない。
    with pytest.raises(BadRequestError):
        run(project, "rollback", force=False, dry_run=False)
    trial = run(project, "rollback", force=True, dry_run=True)
    assert trial.summary()["count"] == 5
    assert count(db, QaItem) == 5

    result = run(project, "rollback", force=True, dry_run=False)
    assert result.summary()["conflicts"] == 1
    assert count(db, QaItem) == 0
    assert count(db, QaComment) == 0
    restored = db.get(RequirementOpenIssue, issues["open"]["id"])
    assert (restored.status, restored.resolution) == ("in_review", "Q&Aで回答")
    untouched = db.get(RequirementOpenIssue, issues["closed"]["id"])
    assert (untouched.status, untouched.version) == (
        "closed",
        issues["closed"]["version"],
    )
    listed = client.get(
        base + "/open-issues", params={"document_id": setup["document"].id}
    ).json()
    assert listed["total"] == 5
    assert {row["kind"] for row in blockers(setup)} == {"open_issue"}
    # ロールバックで消したQ&Aの番号（QA-1〜5）は再利用しない。
    created = client.post(base + "/qa-items", json={"title": "ロールバック後の質問"})
    assert created.json()["qa_code"] == "QA-6"
    # もう一度移行できる。
    again = run(project, "migrate", dry_run=False)
    assert [row["qa_code"] for row in again.rows][0] == "QA-7"


def test_include_deleted_maps_every_row_as_deleted_qa(setup, db):
    """旧テーブル廃止の前提：削除済みの未決事項も削除済みのQ&Aとして移し、全行に対応を作る。"""
    project, base, client = setup["project"], setup["base"], setup["client"]
    run(project, "migrate", dry_run=False)
    assert migration_report(project)["deleted_remaining"] == 1
    result = run(project, "migrate", include_deleted=True, dry_run=False)
    assert result.summary()["count"] == 1
    db.expire_all()
    item = db.scalar(
        select(QaItem).where(QaItem.legacy_open_issue_id == setup["deleted"]["id"])
    )
    assert item.deleted_at is not None
    assert migration_report(project)["deleted_remaining"] == 0
    unmapped = db.scalar(
        select(func.count())
        .select_from(RequirementOpenIssue)
        .where(
            ~select(QaItem.id)
            .where(QaItem.legacy_open_issue_id == RequirementOpenIssue.id)
            .exists()
        )
    )
    assert unmapped == 0
    # 削除済みのQ&Aは一覧・承認判定に出ない。
    listed = client.get(
        base + "/qa-items", params={"requirement_document_id": setup["document"].id}
    ).json()
    assert setup["deleted"]["title"] not in {row["title"] for row in listed["items"]}


def test_guest_type_follows_qa_visibility_in_old_apis(setup, db):
    """移行先のQ&Aを社内限定・削除にした未決事項は、過去の記録からもゲスト種別に出ない。"""
    project, base, client = setup["project"], setup["base"], setup["client"]
    users, issues = setup["users"], setup["issues"]
    issue, other = issues["open"], issues["in_review"]
    relation = client.post(
        base + f"/requirements/{setup['requirement'].id}/relations",
        json={
            "target_type": "open_issue",
            "target_id": str(issue["id"]),
            "relation_type": "related",
        },
    )
    assert relation.status_code == 201, relation.text
    run(project, "migrate", dry_run=False)

    def item(legacy_id):
        db.expire_all()
        return db.scalar(select(QaItem).where(QaItem.legacy_open_issue_id == legacy_id))

    def seen():
        """旧APIの読み取り経路ごとに、対象の未決事項の内容が見えるかを返す。"""
        logs = client.get(base + "/change-logs", params={"page_size": 100})
        assert logs.status_code == 200, logs.text
        exported = client.post(
            setup["doc_url"] + "/exports",
            json={
                "format": "markdown",
                "include_comments": True,
                "include_change_logs": True,
            },
        )
        assert exported.status_code == 200, exported.text
        params = {"target_type": "open_issue", "target_id": issue["id"]}
        relations = client.get(
            base + f"/requirements/{setup['requirement'].id}/relations"
        )
        assert relations.status_code == 200, relations.text
        return {
            "detail": client.get(base + f"/open-issues/{issue['id']}").status_code
            == 200,
            "comments": client.get(base + "/comments", params=params).status_code
            == 200,
            "issue_logs": any(
                row["target_type"] == "requirement_open_issue"
                and str(row["target_id"]) == str(issue["id"])
                for row in logs.json()["items"]
            ),
            "comment_logs": "移行前のレビューコメント" in logs.text,
            "export": "論点1" in exported.text
            or "移行前のレビューコメント" in exported.text,
            "relation": "論点1" in relations.text,
        }

    authorize_as(client, users["guest"])
    assert all(seen().values()), seen()

    authorize_as(client, users["admin"])
    current = item(issue["id"])
    changed = client.patch(
        base + f"/qa-items/{current.id}",
        json={
            "version": current.version,
            "visibility": "internal",
        },
    )
    assert changed.status_code == 200, changed.text
    assert all(seen().values()), seen()
    authorize_as(client, users["guest"])
    assert not any(seen().values()), seen()
    # 顧客公開のままの未決事項は、引き続き見える。
    assert client.get(base + f"/open-issues/{other['id']}").status_code == 200

    authorize_as(client, users["admin"])
    current = item(other["id"])
    deleted = client.delete(
        base + f"/qa-items/{current.id}", params={"version": current.version}
    )
    assert deleted.status_code == 204, deleted.text
    authorize_as(client, users["guest"])
    assert client.get(base + f"/open-issues/{other['id']}").status_code == 404


def test_mcp_hides_internal_fields_and_records_from_guest_type(setup, db):
    """MCPでも、ゲスト種別には社内向けの項目と、社内限定にした後の記録を返さない。"""
    project, client = setup["project"], setup["client"]
    issue = setup["issues"]["open"]
    run(project, "migrate", dry_run=False)
    authorize_as(client, setup["users"]["guest"])
    direct, tokens, _ = connect(client, project.id)
    headers = api_headers(direct, tokens["access_token"])
    target = {"target_type": "open_issue", "target_id": issue["id"]}

    def read(tool, **data):
        return operate(direct, headers, tool, project.id, key=False, **target, **data)

    shown = read("get_requirement_target")
    assert shown.status_code == 200, shown.text
    assert shown.json()["title"] == "論点1"
    assert shown.json()["impact_scope"] is None
    assert shown.json()["blocks_approval"] is False
    assert read("list_requirement_comments").json()["total"] == 1

    db.expire_all()
    current = db.scalar(
        select(QaItem).where(QaItem.legacy_open_issue_id == issue["id"])
    )
    current.visibility = "internal"
    db.commit()
    assert read("get_requirement_target").status_code == 404
    assert read("list_requirement_comments").status_code == 404


def test_rollback_reports_internal_visibility_as_conflict(setup, db):
    """社内限定のQ&Aは、公開範囲が失われることを示してから止める。"""
    project = setup["project"]
    run(project, "migrate", dry_run=False)
    item = db.scalar(
        select(QaItem).where(
            QaItem.legacy_open_issue_id == setup["issues"]["open"]["id"]
        )
    )
    db.execute(update(QaItem).where(QaItem.id == item.id).values(visibility="internal"))
    db.commit()
    with pytest.raises(BadRequestError):
        run(project, "rollback", force=False, dry_run=False)
    trial = run(project, "rollback", force=True, dry_run=True)
    assert [(row["qa_id"], row["activity"]) for row in trial.conflicts] == [
        (item.id, ["社内限定の指定"])
    ]
