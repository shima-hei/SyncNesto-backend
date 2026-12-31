"""公開OAuth接続で作業管理の権限、版、再送、案件境界を確認する。"""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.mcp import PLUGIN_CLIENT_ID
from app.models.task_phase import ProjectPhase
from app.repositories.rbac import RbacRepository
from tests.routers.test_mcp import api_headers, connect, operate, remote_call
from tests.routers.test_mcp import context as context
from tests.routers.test_mcp import remote_context as remote_context


def test_work_json_rpc(remote_context, context, monkeypatch):
    """SDK経由でも構造化応答と本文が一致し、未知の更新項目を黙って落とさない。"""
    monkeypatch.setattr(settings, "mcp_work_tools_enabled", True)
    remote, _ = remote_context
    pid = context[1].id
    for name in ("create_todo", "create_qa_item"):
        args = {
            "project_id": pid,
            "idempotency_key": uuid4().hex,
            "data": {"title": "Review"},
        }
        invalid = remote_call(
            remote, name, {**args, "data": {"title": "Review", "unknown": "not-echoed"}}
        )
        assert invalid["isError"] and "not-echoed" not in invalid["content"][0]["text"]
        response = remote_call(remote, name, args)
        assert response["structuredContent"]["version"] == 1
        assert response["structuredContent"] == json.loads(
            response["content"][0]["text"]
        )


@pytest.fixture
def work(client, context, db, monkeypatch):
    """既存の公開クライアントで同意した1案件に限定する。"""
    _, project, member = context
    admin = RbacRepository().get_role_by_key_scope(
        db, key="project_admin", scope="project"
    )
    assert admin is not None
    member.role_id = admin.id
    db.commit()
    for flag in (
        "work_tools",
        "design_tools",
        "development_tools",
        "task_comments",
        "read_context",
    ):
        monkeypatch.setattr(settings, "mcp_" + flag + "_enabled", True)
    direct, tokens, _ = connect(client, project.id, client_id=PLUGIN_CLIENT_ID)
    headers = api_headers(direct, tokens["access_token"])

    def call(name, *, status=200, project_id=project.id, **args):
        """操作結果をステータスとともに照合する。"""
        if name == "catalog":
            return {
                r["name"]: r
                for r in direct.get(
                    "/integrations/mcp/catalog", headers=headers
                ).json()["tools"]
            }
        if name.startswith(("list_", "get_")):
            args["key"] = False
        response = operate(direct, headers, name, project_id, **args)
        assert response.status_code == status, (name, response.text)
        return response.json()

    return call


def test_public_work_flags_and_permissions(work, monkeypatch, context, db):
    """切戻し・未同意・権限降格は既存接続にも反映する。"""
    tools = work("catalog")
    assert len(tools) == 101
    for tool in tools.values():
        assert "link_id" not in tool["inputSchema"]["properties"]
    for name in ("remove_qa_link", "unlink_requirement_from_design"):
        schema = tools[name]["inputSchema"]
        assert "relation_id" in schema["required"]
        assert schema["properties"]["relation_id"]["type"] == "integer"
    assert tools["delete_qa_item"]["annotations"]["destructiveHint"]
    assert tools["get_task_phase"]["annotations"]["readOnlyHint"]
    monkeypatch.setattr(settings, "mcp_work_tools_enabled", False)
    assert len(work("catalog")) == 76
    work("create_todo", data={"title": "hidden"}, status=404)
    monkeypatch.setattr(settings, "mcp_work_tools_enabled", True)
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", False)
    assert "link_requirement_to_design" not in work("catalog")
    work("list_todos", project_id=context[1].id + 1, status=403)
    qa = work("create_qa_item", data={"title": "Private"})
    member = RbacRepository().get_role_by_key_scope(db, key="member", scope="project")
    assert member is not None
    context[2].role_id = member.id
    db.commit()
    assert "delete_qa_item" not in work("catalog")
    work(
        "delete_qa_item",
        qa_id=qa["id"],
        version=qa["version"],
        confirmed=True,
        status=403,
    )
    assert work("get_qa_item", qa_id=qa["id"])["visibility"] == "internal"


def test_todo_crud_replay_and_promotion(work):
    """ToDoの再送、部分更新、競合、完了、削除、昇格を検証する。"""
    args = dict(data={"title": "Pickup %", "note": "Keep"}, key=uuid4().hex)
    created = work("create_todo", **args)
    assert work("create_todo", **args) == created
    work("create_todo", key=args["key"], data={"title": "Different"}, status=409)
    assert work("list_todos", q="%")["total"] == 1
    tid = created["id"]
    work("update_todo", todo_id=tid, data={"version": 1, "title": "Renamed"})
    work("delete_todo", todo_id=tid, version=2, status=400)
    work("delete_todo", todo_id=tid, version=2, confirmed=1, status=400)
    work("delete_todo", todo_id=tid, version=1, confirmed=True, status=409)
    read = work("get_todo", todo_id=tid)
    assert read["title"] == "Renamed" and read["note"] == "Keep"
    done = work("set_todo_completion", todo_id=tid, version=2, is_done=True)
    assert done["is_done"] and work("list_todos", state="open")["total"] == 0
    work("delete_todo", todo_id=tid, version=done["version"], confirmed=True)
    work("get_todo", todo_id=tid, status=404)
    item = work("create_todo", data={"title": "New"})
    promoted = work("promote_todo_to_task", todo_id=item["id"], data={"version": 1})
    assert (
        work("get_task_phase", task_id=promoted["task_id"])["phase_scope"]
        == "unclassified"
    )


def test_qa_crud_and_decisions(work, context, create_test_task):
    """顧客公開の明示確認、社内コメント、関連、回答から再オープンまで。"""
    data = {"title": "Locker", "visibility": "customer"}
    work("create_qa_item", data=data, status=400)
    public = work("create_qa_item", data=data, customer_confirmed=True)
    work(
        "answer_qa_item",
        qa_id=public["id"],
        data={"version": 1, "answer": "no"},
        status=400,
    )
    qa = work("create_qa_item", data={"title": "Internal", "question": "Where?"})
    qid = qa["id"]
    assert work("list_qa_items", q="Internal", visibility="internal")["total"] == 1
    work("update_qa_item", qa_id=qid, data={"version": 1, "title": "Box"})
    work("update_qa_item", qa_id=qid, data={"version": 1, "title": "stale"}, status=409)
    current = work("get_qa_item", qa_id=qid)
    assert current["title"] == "Box" and current["question"] == "Where?"
    work(
        "create_qa_comment",
        qa_id=qid,
        version=current["version"],
        data={"body": "check"},
    )
    assert work("list_qa_comments", qa_id=qid)["items"][0]["audience"] == "internal"
    task = create_test_task(project=context[1])

    def version():
        """関連編集前にも最新の版を使う。"""
        return work("get_qa_item", qa_id=qid)["version"]

    work(
        "add_qa_link",
        qa_id=qid,
        version=version(),
        data={"kind": "task", "id": str(task.id)},
    )
    link = work("list_qa_links", qa_id=qid)["items"][0]
    work(
        "remove_qa_link",
        qa_id=qid,
        version=version(),
        relation_id=link["id"],
        link_id=link["id"] + 1,
        status=400,
    )
    args = {"qa_id": qid, "version": version(), "key": uuid4().hex}
    removed = work("remove_qa_link", **args, relation_id=link["id"])
    assert work("remove_qa_link", **args, link_id=link["id"]) == removed
    assert work("list_qa_links", qa_id=qid)["total"] == 0
    for action, fields, state in [
        ("answer_qa_item", {"answer": "A"}, "awaiting_confirmation"),
        ("return_qa_answer", {"comment": "retry"}, "awaiting_answer"),
        ("answer_qa_item", {"answer": "B"}, "awaiting_confirmation"),
        ("accept_qa_answer", {}, "resolved"),
        ("reopen_qa_item", {}, "awaiting_answer"),
        ("withdraw_qa_item", {"reason": "Done"}, "withdrawn"),
    ]:
        result = work(action, qa_id=qid, data={"version": version(), **fields})
        assert result["status"] == state
    work("delete_qa_item", qa_id=qid, version=version(), confirmed=True)
    work("get_qa_item", qa_id=qid, status=404)


def test_design_link_and_target_guard(
    work,
    context,
    create_test_requirement_document,
    create_test_requirement,
    create_test_project,
):
    """関連ID・要件ID・設計版を確認し、別案件の要件を結び付けない。"""
    req = create_test_requirement(
        document=create_test_requirement_document(project=context[1])
    )
    other = create_test_requirement(
        document=create_test_requirement_document(project=create_test_project())
    )
    for kind in ("screen", "database", "api"):
        design = work(
            "create_design_artifact", data={"title": kind, "content": {"type": kind}}
        )
        ids = dict(design_id=design["id"], requirement_id=req.id)
        work(
            "link_requirement_to_design",
            design_id=design["id"],
            requirement_id=other.id,
            version=1,
            status=404,
        )
        work("link_requirement_to_design", **ids, version=99, status=409)
        link = work("link_requirement_to_design", **ids, version=1)
        assert work("link_requirement_to_design", **ids, version=1) == link
        work(
            "unlink_requirement_from_design",
            **ids,
            version=1,
            link_id=link["link_id"] + 1,
            status=404,
        )
        assert work("get_design_links", design_id=design["id"])["total"] == 1
        args = {**ids, "version": 1, "key": uuid4().hex}
        removed = work(
            "unlink_requirement_from_design", **args, relation_id=link["link_id"]
        )
        assert (
            work("unlink_requirement_from_design", **args, link_id=link["link_id"])
            == removed
        )
        assert work("get_design_links", design_id=design["id"])["total"] == 0


def test_task_phase_scope(work, context, db, create_test_task, create_test_project):
    """共通・工程所属・アーカイブを区別し、他案件のタスクを隠す。"""
    task = create_test_task(project=context[1])
    task.phase_scope = "shared"
    db.commit()
    assert work("get_task_phase", task_id=task.id)["phase_scope"] == "shared"
    phase = ProjectPhase(
        project_id=context[1].id, name="Design", archived_at=datetime.now(UTC)
    )
    db.add(phase)
    db.flush()
    task.phase_id = phase.id
    task.phase_scope = "phase"
    db.commit()
    result = work("get_task_phase", task_id=task.id)
    assert result["phase_name"] == "Design" and result["phase_archived"]
    work(
        "get_task_phase",
        task_id=create_test_task(project=create_test_project()).id,
        status=404,
    )
