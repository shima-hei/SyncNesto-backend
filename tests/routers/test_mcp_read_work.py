"""テストケース・本人の作業・変更記録・失敗の判別をMCPの実経路で検証する。"""

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from mcp.types import TextContent
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.exceptions import (
    BadRequestError,
    DuplicateResourceError,
    McpInvalidInputError,
    VersionConflictError,
)
from app.mcp import EmbeddedMCP
from app.models.qa import QaChangeLog, QaItem
from app.models.rbac import Permission, RolePermission
from app.models.requirement import (
    RequirementChangeLog,
    RequirementDocument,
    RequirementTargetComment,
)
from app.models.task import Task, TaskChangeLog
from app.models.test_design import TestCase as Case
from app.models.user import User
from tests.routers.test_mcp import context as context
from tests.routers.test_mcp_development import development as development
from tests.routers.test_mcp_read import invoke, result
from tests.routers.test_mcp_read import read_setup as read_setup


def revoke(db, member, *codes):
    """接続後に業務権限を外す。"""
    ids = select(Permission.id).where(Permission.code.in_(codes))
    db.execute(
        delete(RolePermission).where(
            RolePermission.role_id == member.role_id,
            RolePermission.permission_id.in_(ids),
        )
    )
    db.commit()


def test_case_detail_follows_search_and_hides_other_projects(
    read_setup, db, create_test_project
):
    """検索結果の参照だけで1件を読め、設計から消えた内容は有効と示さない。"""
    c = read_setup
    dev = c["development"]
    case = Case(
        design_id=c["design"].id,
        position=1,
        source_key="removed",
        source={"item": {"id": str(c["item"].id), "code": "T1", "content": "独自手順"}},
        source_hash="0" * 64,
        status="failed",
        actual_result="表示されない",
        notes="再現した",
    )
    db.add(case)
    db.commit()
    found = result(dev, "search_project_items", query="独自手順")["items"]
    reference = next(r for r in found if r["entity_type"] == "test_case")["read"]
    assert reference["tool"] == "get_test_case"
    assert reference["arguments"] == {
        "project_id": c["project"].id,
        "case_id": str(case.id),
    }
    detail = result(dev, "get_test_case", case_id=str(case.id))
    assert detail["source"]["item"]["content"] == "独自手順"
    assert (detail["entity"]["status"], detail["actual_result"]) == (
        "failed",
        "表示されない",
    )
    assert detail["source_state"] == "inactive"
    assert detail["design"]["id"] == str(c["design"].id)
    assert detail["item"]["tool"] == "get_test_design"
    assert invoke(dev, "get_test_case", case_id=str(uuid4())).status_code == 404
    c["design"].deleted_at = datetime.now(UTC)
    db.commit()
    assert invoke(dev, "get_test_case", case_id=str(case.id)).status_code == 404


def test_classification_is_reported_without_guessing(read_setup):
    """保存された設計の種別は返し、一般文書は題名から分類しない。"""
    c = read_setup
    dev = c["development"]
    spec = result(dev, "search_project_items", query="画面の設計")["items"]
    assert [r["classification"] for r in spec] == ["screen"]
    found = result(dev, "search_project_items", query="関連する設計文書")
    assert [r["classification"] for r in found["items"]] == ["unclassified"]
    assert any("do_not_infer_from_title" in w for w in found["warnings"])
    listed = result(dev, "list_project_documents", q="関連する設計文書")["items"]
    assert listed[0]["classification"] == "unclassified"
    detail = result(dev, "get_project_document", document_id=c["narrative"].id)
    assert detail["classification"] == "unclassified"


def test_goal_source_guidance_distinguishes_missing_states(read_setup, db):
    """未選択・目標が空・選択済みを区別し、候補を自動で選ばない。"""
    c = read_setup
    dev = c["development"]
    empty = RequirementDocument(
        project_id=c["project"].id, title="目標なし", document_code="RD-EMPTY"
    )
    db.add(empty)
    c["project"].goal_document_id = None
    db.commit()
    goals = result(dev, "get_project_brief", include=["objectives"])["objectives"]
    assert goals["source_state"] == "unselected" and goals["goal"] is None
    assert goals["next_action"] == "ask_user_to_select_goal_source"
    assert [r["id"] for r in goals["candidates"]["items"]] == [str(c["doc"].id)]
    db.refresh(c["project"])
    assert c["project"].goal_document_id is None
    for document, action in [(empty, "ask_user_to_set_goal"), (c["doc"], None)]:
        c["project"].goal_document_id = document.id
        db.commit()
        goals = result(dev, "get_project_brief", include=["objectives"])["objectives"]
        assert goals["source_state"] == "selected"
        assert goals["next_action"] == action and goals["candidates"] is None


def test_review_summary_counts_threads_without_bodies(read_setup, db):
    """返信と削除を指摘の件数に混ぜず、要求しない限り取得しない。"""
    c = read_setup
    dev = c["development"]

    def comment(**values):
        row = RequirementTargetComment(
            document_id=c["doc"].id,
            target_type="requirement_item",
            target_id=c["req"].id,
            author_id=c["user"].id,
            **{"body": "非公開の本文", **values},
        )
        db.add(row)
        db.flush()
        return row

    root = comment(target_anchor={"field": "description", "target_version": 1})
    comment(parent_comment_id=root.id)
    comment(is_resolved=True)
    comment()
    comment(deleted_at=datetime.now(UTC))
    db.commit()
    skipped = result(dev, "get_requirement_context", requirement_id=c["req"].id)
    assert skipped["review_summary"]["state"] == "not_requested"
    assert skipped["review_summary"]["unresolved"] is None
    data = result(
        dev,
        "get_requirement_context",
        requirement_id=c["req"].id,
        include=["review"],
    )
    summary = data["review_summary"]
    assert (summary["unresolved"], summary["resolved"]) == (2, 1)
    assert summary["unresolved_by_field"] == {"description": 1, "unspecified": 1}
    assert summary["threads"][0]["comment_id"] == root.id
    assert summary["threads"][0]["replies"] == 1
    assert "非公開の本文" not in str(summary)


def test_brief_reports_which_day_was_used(read_setup):
    """指定日・利用者の地域・既定のUTCのどれで数えたかを返す。"""
    dev = read_setup["development"]
    given = result(
        dev, "get_project_brief", as_of_date="2026-10-23", timezone="Asia/Tokyo"
    )["tasks"]
    assert (given["date_source"], given["overdue"]) == ("caller", 0)
    local = result(dev, "get_project_brief", timezone="Pacific/Kiritimati")["tasks"]
    assert (local["date_source"], local["timezone"]) == (
        "timezone",
        "Pacific/Kiritimati",
    )
    assert date.fromisoformat(local["as_of_date"]) >= datetime.now(UTC).date()
    default = result(dev, "get_project_brief")["tasks"]
    assert (default["date_source"], default["timezone"]) == ("default_utc", "UTC")
    assert invoke(dev, "get_project_brief", timezone="Nowhere").status_code == 400


def test_work_queue_is_limited_to_self_and_consented_project(
    read_setup, context, db, create_test_project, assign_project_role
):
    """他の人・完了・同意していない案件の作業を返さず、権限外と0件を分ける。"""
    c = read_setup
    dev = c["development"]
    other = create_test_project()
    assign_project_role(user=c["user"], project=other, role_key="member")
    c["task"].assignee_id = c["user"].id
    db.add(
        Task(
            project_id=other.id,
            task_code="OTHER",
            title="別案件の作業",
            assignee_id=c["user"].id,
        )
    )
    db.commit()
    queue = result(dev, "get_work_queue", timezone="Asia/Tokyo")
    assert [r["title"] for r in queue["items"]] == ["正式な作業"]
    assert queue["items"][0]["read"]["tool"] == "get_task"
    assert queue["pagination"]["total"] == queue["kind_counts"]["task"] == 1
    assert queue["due_counts"]["overdue"] == 1
    assert queue["availability"]["task"] == "loaded"
    assert queue["availability"]["mentions"] == "unsupported"
    assert "projects" not in queue and "別案件の作業" not in str(queue)
    assert result(dev, "get_work_queue", due="today")["items"] == []
    revoke(db, context[2], "task:read")
    hidden = result(dev, "get_work_queue")
    assert hidden["items"] == []
    assert hidden["availability"]["task"] == "unavailable"


def test_project_changes_pages_through_equal_times(read_setup, context, db):
    """同じ日時の記録も欠落・重複なく続け、権限外と期間外を0件と区別する。"""
    c = read_setup
    dev = c["development"]
    now = datetime.now(UTC).replace(microsecond=0)
    question = QaItem(
        project_id=c["project"].id,
        qa_code="QA-1",
        title="質問",
        question="本文",
        asker_id=c["user"].id,
    )
    db.add(question)
    db.flush()
    author = {"changed_by": c["user"].id}
    db.add_all(
        [
            TaskChangeLog(
                project_id=c["project"].id,
                target_type="task",
                target_id=c["task"].id,
                action="status.changed",
                field_name="status",
                new_value={"status": "変更後の値"},
                changed_at=now,
                **author,
            )
            for _ in range(3)
        ]
        + [
            RequirementChangeLog(
                document_id=c["doc"].id,
                target_type="requirement_item",
                target_id=c["req"].id,
                action="updated",
                field_name="title",
                changed_at=now,
                **author,
            ),
            QaChangeLog(
                qa_item_id=question.id, action="created", created_at=now, **author
            ),
            TaskChangeLog(
                project_id=c["project"].id,
                target_type="task",
                target_id=c["task"].id,
                action="deleted",
                changed_at=now - timedelta(days=2),
                **author,
            ),
        ]
    )
    db.commit()
    seen, cursor = [], None
    while True:
        extra = {"cursor": cursor} if cursor else {}
        page = result(dev, "get_project_changes", page_size=2, **extra)
        seen += page["items"]
        cursor = page["next_cursor"]
        assert page["has_more"] is (cursor is not None)
        if cursor is None:
            break
    keys = [(r["kind"], r["change_id"]) for r in seen]
    assert len(keys) == len(set(keys)) == 6
    assert "変更後の値" not in str(seen)
    assert seen[-1]["action"] == "deleted" and seen[-1]["read"] is None
    edited = next(r for r in seen if r["kind"] == "requirement")
    assert (edited["target_type"], edited["field"]) == ("requirement", "title")
    assert edited["read"]["tool"] == "get_requirement_target"
    assert edited["changed_by"] == c["user"].name
    recent = result(
        dev,
        "get_project_changes",
        kinds=["task"],
        since=(now - timedelta(days=1)).isoformat(),
    )
    assert len(recent["items"]) == 3
    assert recent["coverage"]["qa"]["state"] == "not_requested"
    assert recent["coverage"]["task"]["oldest_record_at"] is not None
    for bad in (
        {"cursor": "broken"},
        {"since": now.isoformat(), "until": "2020-01-01T00:00:00Z"},
    ):
        assert invoke(dev, "get_project_changes", **bad).status_code == 400
    revoke(db, context[2], "task:read")
    hidden = result(dev, "get_project_changes")
    assert hidden["coverage"]["task"]["state"] == "unavailable"
    assert {r["kind"] for r in hidden["items"]} == {"requirement", "qa"}


@pytest.mark.no_db
@pytest.mark.parametrize(
    "error,code,text",
    [
        (McpInvalidInputError(["data.title: 必須"]), "INVALID_ARGUMENT", "data.title"),
        (BadRequestError("完了は進捗100%が必要です"), "STATE_CONSTRAINT", "進捗100%"),
        (VersionConflictError({}), "VERSION_CONFLICT", "(409)"),
        (DuplicateResourceError(), "CONFLICT", DuplicateResourceError.message),
    ],
)
def test_failures_are_distinguished_by_cause(monkeypatch, error, code, text):
    """同じ状態コードでも、直し方の異なる失敗を別のコードで返す。"""
    monkeypatch.setattr("app.mcp.get_access_token", lambda: User())

    class Broken:
        def __init__(self, *args):
            raise error

    monkeypatch.setattr("app.mcp.McpAuthService", Broken)
    server = EmbeddedMCP(settings.mcp_issuer_url, "http://127.0.0.1:8765/mcp")
    response = asyncio.run(server.call_tool("update_task", {"project_id": 1}))
    assert response.is_error and response.structured_content is not None
    found = response.structured_content["error"]
    assert found["code"] == code and found["next_action"]
    assert isinstance(response.content[0], TextContent)
    assert text in response.content[0].text == found["message"]
