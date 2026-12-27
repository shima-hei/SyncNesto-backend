"""実際の公開OAuth clientでも既存の文書・同意・停止の境界を通る。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import event

from app.core.config import settings
from app.core.mcp import PLUGIN_CLIENT_ID
from app.db.session import independent_engine
from app.models.test_design import PatternTable
from app.models.test_design import TestDesign as Design
from app.models.test_design import TestItem as Item
from app.services.test_design import TestDesignService as DesignService
from tests.routers.test_mcp import api_headers, connect, operate
from tests.routers.test_mcp import context as context


def test_public_test_design_page_matches_saved_component(
    client, context, db, create_test_project
):
    """ページの順序・総件数・ID・JSON形式を保ち、構成外のテーブルを読まない。"""
    user, project, _ = context
    other_project = create_test_project()
    design, other = [
        Design(
            project_id=pid,
            name="Fixture design",
            created_by=user.id,
            updated_by=user.id,
        )
        for pid in (project.id, other_project.id)
    ]
    db.add_all([design, other])
    db.flush()
    table = PatternTable(design_id=design.id, name="検証用")
    db.add(table)
    db.flush()
    db.add_all(
        [
            Item(
                design_id=design.id,
                pattern_table_id=table.id,
                position=pos,
                code=code,
                deleted_at=datetime.now(UTC) if deleted else None,
            )
            for pos, code, deleted in [(2, "B", False), (1, "A", False), (0, "Z", True)]
        ]
    )
    db.commit()
    whole = DesignService().read(db, design).model_dump(mode="json")
    direct, tokens, _ = connect(client, project.id, client_id=PLUGIN_CLIENT_ID)
    headers = api_headers(direct, tokens["access_token"])
    project_id, design_id, other_id = project.id, design.id, other.id
    queries = []

    def collect(_, cursor, statement, parameters, context, executemany):
        if "FROM test_" in statement:
            queries.append(statement)

    bind = independent_engine(db.get_bind().engine, "mcp")
    event.listen(bind, "before_cursor_execute", collect)
    try:

        def component(name, **fields):
            return operate(
                direct,
                headers,
                "get_test_design",
                project_id,
                key=False,
                component=name,
                **fields,
            )

        page = component("items", design_id=design_id, page=2, page_size=1)
        assert page.status_code == 200, page.text
        assert page.json()["items"] == whole["items"][1:2]
        assert page.json()["total"] == 2
        assert len([query for query in queries if "FROM test_items" in query]) == 2
        assert not any("test_pattern_tables" in query for query in queries)
        assert any("LIMIT" in query and "FROM test_items" in query for query in queries)
        beyond = component("items", design_id=design_id, page=3, page_size=1).json()
        assert beyond["items"] == [] and beyond["total"] == 2
        assert (
            component("pattern_tables", design_id=design_id).json()["items"]
            == whole["pattern_tables"]
        )
        assert component("items", design_id=other_id).status_code == 404
    finally:
        event.remove(bind, "before_cursor_execute", collect)


def test_public_document_update_distinguishes_omitted_and_empty_body(
    client, context, monkeypatch
):
    """タイトルだけの変更で本文を保持し、明示した空文字は保存する。"""
    monkeypatch.setattr(settings, "mcp_plugin_extended_tools_enabled", True)
    project = context[1]
    direct, tokens, _ = connect(client, project.id, client_id=PLUGIN_CLIENT_ID)
    headers = api_headers(direct, tokens["access_token"])
    created = operate(
        direct,
        headers,
        "create_project_document",
        project.id,
        data={"title": "初版", "body": "合意済みの本文😀"},
    )
    assert created.status_code == 200, created.text
    document_id = created.json()["id"]

    def call(name, **arguments):
        return operate(
            direct, headers, name, project.id, document_id=document_id, **arguments
        )

    renamed = call("update_project_document", data={"title": "改題", "version": 1})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["version"] == 2
    current = call("get_project_document", key=False).json()
    assert current["title"] == "改題"
    assert current["body"] == "合意済みの本文😀"

    cleared = call(
        "update_project_document", data={"title": "改題", "version": 2, "body": ""}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["version"] == 3
    assert call("get_project_document", key=False).json()["body"] == ""


def test_public_client_document_patch_replay_and_flag_rollback(
    client, context, monkeypatch
):
    """公開接続で文書を往復し、再送・未同意案件・停止後の直接callを検証する。"""
    monkeypatch.setattr(settings, "mcp_development_tools_enabled", False)
    monkeypatch.setattr(settings, "mcp_plugin_extended_tools_enabled", True)
    project = context[1]
    direct, tokens, _ = connect(client, project.id, client_id=PLUGIN_CLIENT_ID)
    headers = api_headers(direct, tokens["access_token"])
    created = operate(
        direct,
        headers,
        "create_project_document",
        project.id,
        data={"title": "公開接続の検証", "body": "決定😀"},
    )
    assert created.status_code == 200, created.text
    document_id = created.json()["id"]
    outline = operate(
        direct,
        headers,
        "get_project_document_content",
        project.id,
        key=False,
        document_id=document_id,
        mode="outline",
    )
    assert outline.status_code == 200, outline.text
    assert outline.json()["body_length"] == 3
    arguments = {
        "document_id": document_id,
        "version": outline.json()["version"],
        "edits": [{"start": 2, "end": 3, "expected_text": "😀", "replacement": "MFA"}],
        "key": uuid4().hex,
    }
    patched = operate(
        direct, headers, "patch_project_document", project.id, **arguments
    )
    assert patched.status_code == 200, patched.text
    assert (
        operate(
            direct, headers, "patch_project_document", project.id, **arguments
        ).json()
        == patched.json()
    )
    current = operate(
        direct,
        headers,
        "get_project_document",
        project.id,
        key=False,
        document_id=document_id,
    )
    assert current.status_code == 200, current.text
    assert current.json()["body"] == "決定MFA"
    assert (
        operate(
            direct,
            headers,
            "get_project_document",
            project.id + 1000,
            key=False,
            document_id=document_id,
        ).status_code
        == 403
    )
    monkeypatch.setattr(settings, "mcp_plugin_extended_tools_enabled", False)
    assert (
        operate(
            direct, headers, "patch_project_document", project.id, **arguments
        ).status_code
        == 404
    )
    assert (
        operate(direct, headers, "list_tasks", project.id, key=False).status_code == 200
    )


def test_public_design_reads_reuse_web_permissions_and_share_write_flag(
    client, context, db, monkeypatch, create_test_project, assign_project_role
):
    """読取り専用flag、同意範囲、設計ID、SQL互換と共通の書込みflagを検証する。"""
    user, project, _ = context
    other_project = create_test_project()
    assign_project_role(user=user, project=other_project, role_key="member")
    content = {
        "type": "screen",
        "mockups": [
            {"id": str(uuid4()), "name": name, "html": "<p>fixture</p>", "css": ""}
            for name in ("First", "Second")
        ],
    }
    path = f"/projects/{project.id}/specifications"
    created = client.post(path, json={"title": "Read design", "content": content})
    assert created.status_code == 201, created.text
    web_design = created.json()
    design_id = web_design["id"]
    direct, tokens, _ = connect(client, project.id, client_id=PLUGIN_CLIENT_ID)
    headers = api_headers(direct, tokens["access_token"])
    args = {"key": False, "design_id": design_id}

    monkeypatch.setattr(settings, "mcp_design_tools_enabled", False)
    assert (
        operate(direct, headers, "get_design_artifact", project.id, **args).status_code
        == 404
    )
    monkeypatch.setattr(settings, "mcp_plugin_design_read_tools_enabled", True)
    catalog = direct.get("/integrations/mcp/catalog", headers=headers).json()["tools"]
    assert len(catalog) == 36
    added = {
        row["name"]: row for row in catalog if row["name"].startswith("get_design")
    }
    assert len(added) == 6
    assert all(row["annotations"]["readOnlyHint"] for row in added.values())
    assert "patch_design_artifacts" not in {row["name"] for row in catalog}

    queries = []

    def collect_sql(
        conn, cursor, statement, parameters, execution_context, executemany
    ):
        if "FROM specifications" in statement:
            queries.append(statement)

    bind = independent_engine(db.get_bind().engine, "mcp")
    event.listen(bind, "before_cursor_execute", collect_sql)
    try:
        detail = operate(direct, headers, "get_design_artifact", project.id, **args)
    finally:
        event.remove(bind, "before_cursor_execute", collect_sql)
    assert detail.status_code == 200, detail.text
    assert detail.json() == {
        key: value for key, value in web_design.items() if key != "content"
    }
    assert len(queries) == 1
    assert "specifications.content" not in queries[0]

    page = operate(
        direct,
        headers,
        "get_design_items",
        project.id,
        **args,
        section="mockups",
        page=2,
        page_size=1,
    ).json()
    assert page["total"] == 2
    assert [item["name"] for item in page["items"]] == ["Second"]
    assert "html" not in page["items"][0]
    for target in (other_project.id, project.id + 1000):
        assert (
            operate(direct, headers, "get_design_artifact", target, **args).status_code
            == 403
        )
    assert (
        operate(
            direct,
            headers,
            "get_design_artifact",
            project.id,
            key=False,
            design_id=design_id + 1000,
        ).status_code
        == 404
    )
    assert (
        operate(
            direct, headers, "patch_design_artifacts", project.id, updates=[]
        ).status_code
        == 404
    )
    monkeypatch.setattr(settings, "mcp_plugin_design_read_tools_enabled", False)
    assert (
        operate(direct, headers, "get_design_artifact", project.id, **args).status_code
        == 404
    )
    monkeypatch.setattr(settings, "mcp_design_tools_enabled", True)
    names = {
        row["name"]
        for row in direct.get("/integrations/mcp/catalog", headers=headers).json()[
            "tools"
        ]
    }
    assert {"get_design_artifact", "patch_design_artifacts"} <= names
