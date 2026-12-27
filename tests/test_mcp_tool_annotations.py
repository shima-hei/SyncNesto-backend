"""MCPの副作用をホストへ正しく伝える契約を検証する。"""

import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.mcp import PLUGIN_CLIENT_ID
from app.models.mcp import McpConnection
from app.models.user import User
from app.services.mcp_operations import McpOperationsService

pytestmark = pytest.mark.no_db


def test_public_design_annotations_and_roll_back(monkeypatch):
    """公開49操作を保ち、追加専用の作成と上書き・判断・削除を区別する。"""
    service = McpOperationsService()
    monkeypatch.setattr(service, "allowed", lambda *args: True)
    for flag in (
        "mcp_plugin_extended_tools_enabled",
        "mcp_plugin_design_read_tools_enabled",
        "mcp_task_comments_enabled",
        "mcp_read_context_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    connection = McpConnection(client_id=PLUGIN_CLIENT_ID, project_ids=[1])
    with Session() as db:

        def catalog(enabled: bool):
            """設計フラグごとの公開定義を返す。"""
            monkeypatch.setattr(settings, "mcp_design_tools_enabled", enabled)
            return {t["name"]: t for t in service.catalog(db, connection, User())}

        baseline = catalog(False)
        expanded = catalog(True)
        assert len(baseline) == 49 and len(expanded) == 76
        assert catalog(False) == baseline
    assert all(expanded[name] == tool for name, tool in baseline.items())
    additions = expanded.keys() - baseline.keys()
    writes = {
        name for name in additions if not expanded[name]["annotations"]["readOnlyHint"]
    }
    assert len(writes) == 18
    assert {
        "decide_design_review_request",
        "remove_design_group",
        "apply_design_api_merge",
    } <= writes
    additive = {"create_design_artifact", "create_design_collection"}
    assert additive <= writes
    for name in additions:
        assert expanded[name]["annotations"] == {
            "readOnlyHint": name not in writes,
            "destructiveHint": name in writes - additive,
            "idempotentHint": True,
            "openWorldHint": False,
        }


def test_schedule_preview_declares_saved_plan_without_destructive_changes(monkeypatch):
    """保存する日程案は書込み、業務日程への適用は破壊的変更として伝える。"""
    service = McpOperationsService()
    monkeypatch.setattr(service, "allowed", lambda *args: True)
    with Session() as db:
        catalog = {
            tool["name"]: tool
            for tool in service.catalog(db, McpConnection(project_ids=[1]), User())
        }
    assert catalog["preview_task_schedule"]["annotations"] == {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    assert catalog["apply_task_schedule"]["annotations"]["readOnlyHint"] is False
    assert catalog["apply_task_schedule"]["annotations"]["destructiveHint"] is True
    assert catalog["get_task"]["annotations"]["readOnlyHint"] is True
    assert catalog["get_task"]["annotations"]["destructiveHint"] is False
