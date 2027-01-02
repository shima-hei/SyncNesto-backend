"""MCPの読取で共有する、権限確認・ページ情報・詳細取得の案内。"""

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.user import User
from app.schemas import mcp_read as s
from app.services.authorization import AuthorizationService


def can_read(db: Session, user: User, project_id: int, permission: str) -> bool:
    """取得しない分野の件数や存在を漏らさない。"""
    return AuthorizationService().has_project_permission(
        db, user=user, project_id=project_id, permission_code=permission
    )


def read_page(total, page, page_size):
    """件数0と次ページがある状態を区別する。"""
    more = page * page_size < total
    return s.ReadPage(
        page=page,
        page_size=page_size,
        total=total,
        has_more=more,
        next_page=page + 1 if more else None,
    )


def reference(kind, project_id, entity_id, container_id=None):
    """公開済みツールだけを案内し、存在しない詳細操作を作らない。"""
    base = {"project_id": project_id}
    if kind in {"requirement", "requirement_document", "section"}:
        target = {
            "requirement": "requirement_item",
            "requirement_document": "document",
            "section": "section",
        }[kind]
        return s.ReadReference(
            tool="get_requirement_target",
            arguments={
                **base,
                "target_type": target,
                "target_id": int(entity_id),
            },
        )
    if kind == "task":
        return s.ReadReference(
            tool="get_task", arguments={**base, "task_id": int(entity_id)}
        )
    if kind in {"test_design", "test_item"}:
        design_id = int(entity_id) if kind == "test_design" else container_id
        return s.ReadReference(
            tool="get_test_design",
            arguments={
                **base,
                "design_id": design_id,
                "component": "items",
            },
        )
    if kind == "document":
        return s.ReadReference(
            tool="get_project_document_content",
            arguments={
                **base,
                "document_id": int(entity_id),
                "mode": "outline",
            },
        )
    return _optional_reference(kind, base, entity_id)


def _optional_reference(kind, base, entity_id):
    """機能フラグで公開が変わる操作は、有効な場合だけ案内する。"""
    design = (
        settings.mcp_design_tools_enabled
        or settings.mcp_plugin_design_read_tools_enabled
    )
    name, field, enabled = {
        "test_case": ("get_test_case", "case_id", True),
        "specification": ("get_design_artifact", "design_id", design),
        "qa_item": ("get_qa_item", "qa_id", settings.mcp_work_tools_enabled),
        "todo": ("get_todo", "todo_id", settings.mcp_work_tools_enabled),
    }.get(kind, ("", "", False))
    if not enabled:
        return None
    value = str(entity_id) if kind == "test_case" else int(entity_id)
    return s.ReadReference(tool=name, arguments={**base, field: value})
