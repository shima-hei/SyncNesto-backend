"""ローカルMCPの設計項目・一括保存・従来カタログの境界。"""

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.mcp import PLUGIN_CLIENT_ID
from app.models.audit_log import AuditLog
from app.models.mcp import McpConnection
from app.models.user import User
from app.services.mcp_operations import McpOperationsService
from tests.helpers.auth import authorize_as
from tests.routers.test_mcp import api_headers, connect, operate, remote_call
from tests.routers.test_mcp import context as context
from tests.routers.test_mcp import remote_context as remote_context


@pytest.fixture
def design_mcp(client, context, monkeypatch):
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", True)
    project = context[1]
    direct, tokens, _ = connect(client, project.id)
    headers = api_headers(direct, tokens["access_token"])

    def call(name, **arguments):
        return operate(direct, headers, name, project.id, **arguments)

    return call


def test_items_and_bulk_patch_keep_versions_and_are_atomic(design_mcp):
    call = design_mcp
    field = str(uuid4())
    mockup = str(uuid4())
    html_source = "<article>" + "x" * 80000 + "</article>"
    screen_response = call(
        "create_design_artifact",
        data={
            "title": "画面",
            "content": {
                "type": "screen",
                "route": "/test",
                "fields": [{"id": field, "name": "旧項目"}],
                "mockups": [
                    {
                        "id": mockup,
                        "name": "レイアウト",
                        "html": html_source,
                        "css": "/* CSS */",
                    }
                ],
            },
        },
    )
    assert screen_response.status_code == 200, screen_response.text
    screen = screen_response.json()["id"]
    table_response = call(
        "create_design_artifact",
        data={"title": "テーブル", "content": {"type": "database"}},
    )
    assert table_response.status_code == 200, table_response.text
    table = table_response.json()["id"]
    column = str(uuid4())
    changes = [
        {
            "design_id": screen,
            "version": 1,
            "items": [
                {
                    "section": "fields",
                    "item_id": field,
                    "mode": "update",
                    "values": {"name": "新項目"},
                }
            ],
        },
        {
            "design_id": table,
            "version": 1,
            "items": [
                {
                    "section": "columns",
                    "item_id": column,
                    "mode": "add",
                    "values": {"physical_name": "identifier", "data_type": "integer"},
                }
            ],
        },
    ]
    invalid = {
        **changes[1],
        "items": [{**changes[1]["items"][0], "values": {"data_type": "unknown_type"}}],
    }
    assert (
        call("patch_design_artifacts", updates=[changes[0], invalid]).status_code == 400
    )
    before = call(
        "get_design_items", key=False, design_id=screen, section="fields"
    ).json()
    assert before["version"] == 1 and before["items"][0]["name"] == "旧項目"
    key = uuid4().hex
    saved = call("patch_design_artifacts", key=key, updates=changes)
    assert saved.status_code == 200, saved.text
    assert [item["version"] for item in saved.json()["items"]] == [2, 2]
    assert (
        call("patch_design_artifacts", key=key, updates=changes).json() == saved.json()
    )
    assert call("patch_design_artifacts", updates=changes).status_code == 409
    fixed = call(
        "get_design_items",
        key=False,
        design_id=screen,
        section="fields",
        revision=1,
        item_ids=[field],
        page_size=1,
    ).json()
    assert fixed["source"] == "revision" and fixed["items"][0]["name"] == "旧項目"
    current = call(
        "get_design_items", key=False, design_id=screen, section="fields"
    ).json()
    assert (
        current["items"][0]["id"] == field and current["items"][0]["name"] == "新項目"
    )
    metadata = call("get_design_items", key=False, design_id=screen, section="mockups")
    assert len(metadata.content) < 2048
    mockups = metadata.json()["items"]
    assert (
        mockups[0]["id"] == mockup
        and "html" not in mockups[0]
        and "css" not in mockups[0]
    )
    raw = call(
        "get_design_artifact", key=False, design_id=screen, section="mockups"
    ).json()["mockups"]
    assert raw[0]["html"] == html_source


def test_screen_classification_shares_http_batch_and_mcp_conflict(
    client, context, design_mcp
):
    project = context[1]
    first, second = [
        design_mcp(
            "create_design_artifact",
            data={"title": title, "content": {"type": "screen"}},
        ).json()
        for title in ("受付", "照会")
    ]
    path = f"/projects/{project.id}/design-workspace/screen-list"
    unclassified = client.get(path, params={"unclassified": "true"}).json()
    assert {item["id"] for item in unclassified["items"]} == {first["id"], second["id"]}
    assert (
        design_mcp(
            "list_design_screens", key=False, filters={"unclassified": True}
        ).json()
        == unclassified
    )

    command = {
        "request_id": str(uuid4()),
        "new_group_name": "受付業務",
        "edits": [
            {"id": item["id"], "version": item["version"], "group_ids": []}
            for item in (first, second)
        ],
    }
    key = uuid4().hex
    saved = design_mcp("save_design_screen_list", key=key, data=command)
    assert saved.status_code == 200, saved.text
    assert client.post(path + "/edits", json=command).json() == saved.json()["items"]
    assert client.get(path, params={"unclassified": "true"}).json()["total"] == 0
    rows = client.get(path).json()["items"]
    assert len(rows) == 2 and rows[0]["groups"] == rows[1]["groups"]
    assert rows[0]["groups"][0]["name"] == "受付業務"
    stale = {**command, "request_id": str(uuid4()), "new_group_name": "競合した分類"}
    assert design_mcp("save_design_screen_list", data=stale).status_code == 409
    collections = client.get(
        f"/projects/{project.id}/design-workspace/collections"
    ).json()
    assert [item["name"] for item in collections] == ["受付業務"]


def test_review_decision_requires_the_assigned_reviewer(
    client, context, design_mcp, create_test_user, assign_project_role
):
    _, project, _ = context
    reviewer = create_test_user(email="mcp-reviewer@example.com")
    assign_project_role(user=reviewer, project=project, role_key="project_admin")
    created = design_mcp(
        "create_design_artifact",
        data={
            "title": "利用状況",
            "summary": "集計結果を表示する",
            "content": {"type": "screen", "route": "/usage"},
        },
    )
    assert created.is_success, created.text
    screen = created.json()
    request = design_mcp(
        "create_design_review_request",
        data={
            "request_id": str(uuid4()),
            "reviewer_id": reviewer.id,
            "kind": "review",
            "targets": [{"specification_id": screen["id"], "version": 1}],
        },
    )
    assert request.is_success, request.text
    args = {
        "request_id": request.json()["id"],
        "data": {"status": "reviewed"},
        "key": str(uuid4()),
    }
    assert design_mcp("decide_design_review_request", **args).status_code == 403
    authorize_as(client, reviewer)
    direct, tokens, _ = connect(client, project.id)
    headers = api_headers(direct, tokens["access_token"])
    first = operate(direct, headers, "decide_design_review_request", project.id, **args)
    assert first.is_success, first.text
    assert first.json()["status"] == "reviewed"
    retry = operate(direct, headers, "decide_design_review_request", project.id, **args)
    assert retry.json() == first.json()


def test_mcp_provisional_merge_reuses_preview_and_receipt(design_mcp):
    source = design_mcp(
        "create_design_artifact",
        data={
            "title": "統合元の仮API",
            "content": {"type": "api", "provisional": True, "method": None},
        },
    ).json()
    target = design_mcp(
        "create_design_artifact",
        data={"title": "利用先API", "content": {"type": "api", "path": "/canonical"}},
    ).json()
    pair = {"source_id": source["id"], "target_id": target["id"]}
    preview = design_mcp("preview_design_api_merge", key=False, **pair)
    assert preview.is_success, preview.text
    command = {
        **pair,
        "fingerprint": preview.json()["fingerprint"],
        "request_id": str(uuid4()),
    }
    key = str(uuid4())
    saved = design_mcp("apply_design_api_merge", key=key, data=command)
    assert saved.is_success, saved.text
    assert (
        design_mcp("apply_design_api_merge", key=key, data=command).json()
        == saved.json()
    )
    results = design_mcp("search_design_apis", key=False, q=source["title"])
    assert results.json()["total"] == 0


def test_mcp_screen_review_comment_is_versioned_and_replayable(design_mcp):
    rule = str(uuid4())
    design = design_mcp(
        "create_design_artifact",
        data={
            "title": "判定画面",
            "content": {
                "type": "screen",
                "states": [{"id": rule, "name": "エラー", "display": "hidden"}],
            },
        },
    )
    assert design.is_success, design.text
    identifier = design.json()["id"]
    path = f"content/states/{rule}"
    body = {"specification_version": 1, "field_path": path, "body": "条件を明記"}
    stale = design_mcp(
        "create_design_comment",
        design_id=identifier,
        data={**body, "specification_version": 2},
    )
    assert stale.status_code == 409
    key = str(uuid4())
    saved = design_mcp(
        "create_design_comment", design_id=identifier, data=body, key=key
    )
    assert saved.is_success, saved.text
    assert (
        design_mcp(
            "create_design_comment", design_id=identifier, data=body, key=key
        ).json()
        == saved.json()
    )
    comment = saved.json()
    assert (comment["field_path"], comment["specification_version"]) == (path, 1)
    resolved = design_mcp(
        "update_design_comment",
        design_id=identifier,
        comment_id=comment["id"],
        data={"version": comment["version"], "is_resolved": True},
    )
    assert resolved.is_success, resolved.text
    listing = design_mcp("list_design_comments", key=False, design_id=identifier)
    assert listing.is_success, listing.text
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["is_resolved"] is True


def test_design_tools_work_over_embedded_mcp_transport(
    remote_context, context, monkeypatch
):
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", True)
    remote, _ = remote_context
    _, project, _ = context
    listed = remote.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )
    assert listed.is_success, listed.text
    tools = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert {
        "search_design_apis",
        "create_related_design_draft",
        "patch_design_artifacts",
    } <= tools

    def call(name, **arguments):
        result = remote_call(remote, name, {"project_id": project.id, **arguments})
        assert not result.get("isError"), result
        return result["structuredContent"]

    screen = call(
        "create_design_artifact",
        idempotency_key=uuid4().hex,
        data={
            "title": "設備詳細",
            "content": {"type": "screen", "route": "/equipment"},
        },
    )
    event, step = str(uuid4()), str(uuid4())
    made = call(
        "create_related_design_draft",
        idempotency_key=uuid4().hex,
        data={
            "request_id": str(uuid4()),
            "source_id": screen["id"],
            "source": {
                "version": screen["version"],
                "title": screen["title"],
                "content": {
                    "type": "screen",
                    "actions": [{"id": event, "steps": [{"id": step, "kind": "api"}]}],
                },
            },
            "kind": "api",
            "title": "判定候補",
            "event_id": event,
            "step_id": step,
        },
    )
    identifier = made["created"]["id"]
    hit = call("search_design_apis", q="判定候補")["items"][0]
    assert hit["id"] == identifier and hit["screen_count"] == 1
    second_event, second_step, item, edge = (str(uuid4()) for _ in range(4))
    second = call(
        "create_design_artifact",
        idempotency_key=uuid4().hex,
        data={
            "title": "設備一覧",
            "content": {
                "type": "screen",
                "transitions": [
                    {"id": edge, "target_id": screen["id"], "name": "詳細"}
                ],
                "actions": [
                    {
                        "id": second_event,
                        "steps": [
                            {
                                "id": second_step,
                                "kind": "api",
                                "specification_id": hit["id"],
                                "api_use": {
                                    "items": [
                                        {
                                            "id": item,
                                            "name": "備品",
                                            "direction": "input",
                                        }
                                    ]
                                },
                            }
                        ],
                    }
                ],
            },
        },
    )
    calls = call("get_design_api_uses", api_id=identifier)
    assert calls["screen_count"] == 2 and calls["requirement_count"] == 1
    graph = call("get_design_diagram", kind="screen", screen_id=second["id"])
    assert graph["edges"][0]["id"] == edge
    saved = call(
        "update_design_artifact",
        idempotency_key=uuid4().hex,
        design_id=identifier,
        data={
            "version": made["created"]["version"],
            "title": hit["title"],
            "content": {
                "type": "api",
                "method": "GET",
                "path": "/equipment/check",
                "operation": {
                    "responses": {"200": {"description": "OK"}},
                    "parameters": [
                        {"name": "q", "in": "query", "schema": {"type": "string"}}
                    ],
                },
            },
        },
    )
    assert saved["id"] == identifier
    second = call("get_design_artifact", design_id=second["id"], section="structure")
    requirement = second["content"]["actions"][0]["steps"][0]["api_use"]["items"][0]
    requirement.update(
        contract_path="content/operation/parameters/@query:q/schema",
        contract_version=saved["version"],
    )
    patch = {key: second[key] for key in ("title", "version", "content")}
    changed = call(
        "update_design_artifact",
        design_id=second["id"],
        data=patch,
        idempotency_key=uuid4().hex,
    )
    assert changed["version"] == second["version"] + 1
    stale = remote_call(
        remote,
        "update_design_artifact",
        {
            "project_id": project.id,
            "design_id": second["id"],
            "data": patch,
            "idempotency_key": uuid4().hex,
        },
    )
    assert stale.get("isError"), stale
    after = call("get_design_api_uses", api_id=identifier)
    assert {entry["step_id"] for entry in after["items"]} == {step, second_step}
    assert after["pending_count"] == 0


def test_collection_settings_and_new_tools_use_local_gate(design_mcp, monkeypatch):
    call = design_mcp
    created = call(
        "create_design_collection",
        data={
            "kind": "api_set",
            "name": "API",
            "configuration": {"info": {"title": "API", "version": "1"}},
        },
    )
    assert created.status_code == 200, created.text
    collection_id = created.json()["id"]
    stored = call(
        "get_design_collection", key=False, collection_id=collection_id, kind="api_set"
    ).json()
    assert stored["configuration"]["info"]["version"] == "1"
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", False)
    assert (
        call(
            "get_design_collection",
            key=False,
            collection_id=collection_id,
            kind="api_set",
        ).status_code
        == 404
    )
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", True)
    service = McpOperationsService()
    monkeypatch.setattr(service, "allowed", lambda *args: True)
    with Session() as db:
        catalog = service.catalog(
            db, McpConnection(project_ids=[1], client_id=PLUGIN_CLIENT_ID), User()
        )
    # 公開pluginも同じflagで設計の読取り・書込みを提示する。
    assert {"get_design_items", "patch_design_artifacts"} <= {
        item["name"] for item in catalog
    }


def test_mcp_creates_provisional_api_and_reuses_same_identity(design_mcp):
    event, step, request_id = (str(uuid4()) for _ in range(3))
    call = design_mcp
    created_screen = call(
        "create_design_artifact", data={"title": "画面A", "content": {"type": "screen"}}
    )
    assert created_screen.status_code == 200, created_screen.text
    screen = created_screen.json()
    command = {
        "request_id": request_id,
        "source_id": screen["id"],
        "kind": "api",
        "title": "備品候補",
        "event_id": event,
        "step_id": step,
        "source": {
            "title": screen["title"],
            "summary": "目的",
            "version": screen["version"],
            "content": {
                "type": "screen",
                "actions": [
                    {
                        "id": event,
                        "name": "検索",
                        "steps": [{"id": step, "kind": "api"}],
                    }
                ],
            },
        },
    }
    receipt = uuid4().hex
    response = call("create_related_design_draft", key=receipt, data=command)
    assert response.status_code == 200, response.text
    assert (
        call("create_related_design_draft", key=receipt, data=command).json()
        == response.json()
    )
    result = response.json()
    api = result["created"]
    search = call("search_design_apis", key=False, q="備品候補").json()
    assert (
        search["items"][0]["id"] == api["id"] and search["items"][0]["method"] is None
    )
    uses = call("get_design_api_uses", key=False, api_id=api["id"]).json()
    assert uses["total"] == 1 and uses["items"][0]["step_id"] == step
    change = call(
        "update_design_artifact",
        design_id=api["id"],
        data={
            "title": api["title"],
            "summary": "目的",
            "version": api["version"],
            "content": {
                "type": "api",
                "method": "GET",
                "path": "/design-example",
                "operation": {"responses": {"200": {"description": "OK"}}},
            },
        },
    )
    assert change.status_code == 200, change.text
    assert change.json()["id"] == api["id"]
    after = call("get_design_api_uses", key=False, api_id=api["id"]).json()
    assert after["api"]["maturity"] == "contract" and after["total"] == 1


def test_diagram_comment_and_group_removal_use_workspace_services(design_mcp):
    call = design_mcp
    revision = call("list_screen_diagram_comments", key=False).json()[
        "diagram_revision"
    ]
    post = call(
        "create_screen_diagram_comment",
        data={"diagram_revision": revision, "body": "図全体の指摘"},
    )
    assert post.status_code == 200, post.text
    row = post.json()
    listed = call("list_screen_diagram_comments", key=False).json()
    assert listed["items"][0]["id"] == row["id"]
    assert listed["items"][0]["diagram_revision"] == revision
    assert (
        call(
            "resolve_screen_diagram_comment",
            comment_id=row["id"],
            data={"version": 1, "is_resolved": True},
        ).json()["is_resolved"]
        is True
    )
    group = call(
        "create_design_collection", data={"kind": "group", "name": "MCP整理"}
    ).json()
    assert call(
        "get_design_group_removal_impact", key=False, group_id=group["id"]
    ).json() == {
        "version": 1,
        "members": 0,
        "children": 0,
    }
    deleted = call(
        "remove_design_group", group_id=group["id"], version=group["version"]
    )
    assert deleted.status_code == 200, deleted.text
    assert (
        call(
            "get_design_group_removal_impact", key=False, group_id=group["id"]
        ).status_code
        == 404
    )


def test_http_screen_import_and_duplicate_share_existing_mcp_projection(
    client,
    context,
    design_mcp,
):
    _, project, _ = context
    path = f"/projects/{project.id}/design-workspace/screen-list"
    created = client.post(
        path + "/import",
        json={
            "request_id": str(uuid4()),
            "rows": [
                {"title": "一括登録とMCP", "summary": "利用目的", "route": "/qa-sheet"}
            ],
        },
    )
    assert created.status_code == 200, created.text
    (first,) = created.json()["saved"]
    duplicate = client.post(
        path + f"/{first['id']}/duplicate",
        json={
            "request_id": str(uuid4()),
            "source_version": first["version"],
            "title": "複製とMCP",
        },
    )
    assert duplicate.status_code == 201, duplicate.text
    for expected in (first, duplicate.json()):
        looked_up = design_mcp(
            "list_design_screens", key=False, filters={"q": f"SCR-{expected['id']:04d}"}
        )
        assert looked_up.status_code == 200, looked_up.text
        (item,) = looked_up.json()["items"]
        assert item["id"] == expected["id"] and item["title"] == expected["title"]
        assert item["version"] == 1 and item["status"] == "draft"


def test_mcp_design_writes_leave_target_in_business_audit(design_mcp, db):
    """画面と同じ種別で対象を記録し、再送では増やさない。"""
    design = design_mcp(
        "create_design_artifact",
        data={"title": "画面", "content": {"type": "screen", "route": "/audit"}},
    ).json()
    key = str(uuid4())
    data = {"specification_version": 1, "field_path": "summary", "body": "確認"}
    for _ in range(2):
        saved = design_mcp(
            "create_design_comment", design_id=design["id"], data=data, key=key
        )
        assert saved.is_success, saved.text
    resolved = design_mcp(
        "update_design_comment",
        design_id=design["id"],
        comment_id=saved.json()["id"],
        data={"version": saved.json()["version"], "is_resolved": True},
    )
    assert resolved.is_success, resolved.text
    events = [
        (row.event_type, row.resource_id)
        for row in db.scalars(
            select(AuditLog)
            .where(AuditLog.event_type.like("specification.comment%"))
            .order_by(AuditLog.id)
        )
    ]
    assert events == [
        ("specification.commented", design["id"]),
        ("specification.comment_resolved", design["id"]),
    ]


def test_embedded_transport_returns_argument_reasons_without_input_values(
    remote_context, context, monkeypatch
):
    """400は引数の位置と理由を返し、入力値は返さない。モックアップは1件ずつ追加できる。"""
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", True)
    remote, _ = remote_context
    _, project, _ = context

    def call(name, **arguments):
        return remote_call(remote, name, {"project_id": project.id, **arguments})

    screen = call(
        "create_design_artifact",
        idempotency_key=uuid4().hex,
        data={"title": "モックアップ追加", "content": {"type": "screen"}},
    )
    assert not screen.get("isError"), screen
    screen = screen["structuredContent"]

    missing_parent = call(
        "get_design_items", design_id=screen["id"], section="components"
    )
    assert missing_parent["isError"]
    text = missing_parent["content"][0]["text"]
    assert text.startswith("Syncnestoの操作に失敗しました (400)：")
    assert "componentsにはparent_idが必要です" in text and "artboards" in text

    secret = "SECRET-" + "v" * 300
    invalid_title = call(
        "create_design_artifact",
        idempotency_key=uuid4().hex,
        data={"title": secret, "content": {"type": "screen"}},
    )
    assert invalid_title["isError"]
    text = invalid_title["content"][0]["text"]
    assert "data.title" in text and "SECRET-" not in text

    table = call(
        "create_design_artifact",
        idempotency_key=uuid4().hex,
        data={"title": "テーブル", "content": {"type": "database"}},
    )["structuredContent"]
    invalid_column = call(
        "patch_design_artifacts",
        idempotency_key=uuid4().hex,
        updates=[
            {
                "design_id": table["id"],
                "version": table["version"],
                "items": [
                    {
                        "section": "columns",
                        "item_id": str(uuid4()),
                        "mode": "add",
                        "values": {
                            "physical_name": "code",
                            "data_type": "unknown_kind",
                        },
                    }
                ],
            }
        ],
    )
    assert invalid_column["isError"]
    text = invalid_column["content"][0]["text"]
    assert f"design_id={table['id']}.content.database.columns[0].data_type" in text
    assert "unknown_kind" not in text

    mockup = str(uuid4())
    html_source = "<main>" + "画面" * 20000 + "</main>"
    added = call(
        "patch_design_artifacts",
        idempotency_key=uuid4().hex,
        updates=[
            {
                "design_id": screen["id"],
                "version": screen["version"],
                "items": [
                    {
                        "section": "mockups",
                        "item_id": mockup,
                        "mode": "add",
                        "values": {"name": "一覧", "html": html_source, "css": ""},
                    }
                ],
            }
        ],
    )
    assert not added.get("isError"), added
    raw = call("get_design_artifact", design_id=screen["id"], section="mockups")
    assert raw["structuredContent"]["mockups"][0]["html"] == html_source


def test_parent_id_rule_is_in_input_schema():
    """モデルが一覧取得の時点で親IDの要否を読める。"""
    from app.core.schema_cache import model_json_schema
    from app.schemas.mcp_design import DesignItemEdit, DesignItemsInput

    for schema in (DesignItemsInput, DesignItemEdit):
        parent = model_json_schema(schema)["properties"]["parent_id"]
        assert "artboards" in parent["description"]


def test_mcp_reads_and_edits_part_of_one_mockup(design_mcp):
    """見本を1件だけ読み、変える所だけを直せる。あいまいな指定は何も変えない。"""
    target, other = str(uuid4()), str(uuid4())
    design = design_mcp(
        "create_design_artifact",
        data={
            "title": "画面",
            "content": {
                "type": "screen",
                "mockups": [
                    {
                        "id": target,
                        "html": "<p>旧</p><b>同じ</b><b>同じ</b>",
                        "css": "p{color:red}",
                    },
                    {"id": other, "html": "<p>別の見本</p>"},
                ],
            },
        },
    ).json()["id"]

    def read(**values):
        return design_mcp(
            "get_design_items",
            key=False,
            design_id=design,
            section="mockups",
            include_html=True,
            **values,
        )

    def edit(replacements, **values):
        item = {"section": "mockups", "item_id": target, "mode": "update", **values}
        return design_mcp(
            "patch_design_artifacts",
            updates=[
                {
                    "design_id": design,
                    "version": 1,
                    "items": [{**item, "replacements": replacements}],
                }
            ],
        )

    def part(old, new, field="html"):
        return {"field": field, "old_text": old, "new_text": new}

    assert read().status_code == 400
    assert edit([part("同じ", "違う")]).status_code == 400
    missing = edit([part("旧", "新"), part("ない", "新")])
    assert missing.status_code == 400 and "2番目" in missing.text
    assert edit([part("旧", "新")], values={"html": "<p></p>"}).status_code == 400
    assert edit([part("旧", "新")], section="fields").status_code == 400
    before = read(item_ids=[target]).json()
    assert before["version"] == 1 and before["total"] == 1
    assert before["items"][0]["html"] == "<p>旧</p><b>同じ</b><b>同じ</b>"

    saved = edit(
        [part("旧", "新"), part("<p>新</p>", "<p>新しい</p>"), part("red", "", "css")],
        values={"name": "改修後"},
    )
    assert saved.status_code == 200, saved.text
    after = read(item_ids=[target, other]).json()
    items = {item["id"]: item for item in after["items"]}
    assert after["version"] == 2 and items[target]["name"] == "改修後"
    assert items[target]["html"] == "<p>新しい</p><b>同じ</b><b>同じ</b>"
    assert items[target]["css"] == "p{color:}"
    assert items[other]["html"] == "<p>別の見本</p>"


def test_mcp_sets_and_filters_status(design_mcp):
    """MCPからもまとめて変え、廃止を除いて一覧できる。"""
    ids = [
        design_mcp(
            "create_design_artifact",
            data={"title": title, "content": {"type": "api", "path": "/x"}},
        ).json()["id"]
        for title in ("現行", "旧版")
    ]
    saved = design_mcp(
        "set_design_implementation_status",
        design_ids=[ids[1]],
        implementation_status="deprecated",
    )
    assert saved.is_success, saved.text
    assert saved.json()["items"][0]["implementation_status"] == "deprecated"
    listed = design_mcp("list_design_artifacts", key=False, implementation="active")
    assert [item["id"] for item in listed.json()["items"]] == [ids[0]]


def test_mcp_revision_plan_can_be_read_recorded_and_withdrawn(design_mcp):
    """MCPの更新は改修案になり、変更点の確認、取りやめ、記載の直しができる。"""
    design = design_mcp(
        "create_design_artifact",
        data={"title": "在庫", "content": {"type": "api", "path": "/stocks"}},
    ).json()["id"]

    def patch(version: int, **values):
        return design_mcp(
            "patch_design_artifacts",
            updates=[{"design_id": design, "version": version, **values}],
        )

    def record(**values):
        return design_mcp(
            "set_design_implementation_status",
            design_ids=[design],
            implementation_status="implemented",
            **values,
        )

    assert record(versions={design: 1}).is_success
    planned = patch(1, title="在庫検索").json()["items"][0]
    assert (planned["implemented_version"], planned["change_count"]) == (1, 1)
    changes = design_mcp("get_design_changes", key=False, design_id=design).json()
    assert changes["base_version"] == 1 and changes["total"] == 1
    assert changes["items"][0]["details"][0]["after"] == "在庫検索"
    assert record(versions={design: 1}).status_code == 409
    withdrawn = design_mcp("withdraw_design_revision", design_id=design, version=2)
    assert withdrawn.is_success, withdrawn.text
    assert withdrawn.json()["title"] == "在庫"
    worded = patch(3, summary="説明を補った", change_kind="wording").json()["items"][0]
    assert (worded["implemented_version"], worded["change_count"]) == (4, 0)
