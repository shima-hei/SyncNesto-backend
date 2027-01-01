"""設計のMCP操作をHTTP APIと同じサービスに接続する。"""

from copy import deepcopy
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    BadRequestError,
    McpInvalidInputError,
    NotFoundError,
    VersionConflictError,
)
from app.models.user import User
from app.schemas.design_workspace import CollectionRead
from app.schemas.mcp_design import (
    DesignArtifactInput,
    DesignArtifactPatchBatch,
    DesignArtifactSummary,
    DesignItemsInput,
    MockupReplacement,
)
from app.schemas.specification import (
    SpecificationListItem,
    SpecificationRead,
    SpecificationUpdate,
)
from app.services import screen_diagram_review
from app.services.design_api_merge import apply_merge, preview_merge
from app.services.design_formats import export_ddl, export_openapi
from app.services.design_impact import analyze_impact, save_impact
from app.services.design_review_request import DesignReviewService
from app.services.design_workspace import DesignWorkspaceService, collection
from app.services.screen_design_v3 import (
    create_related_draft,
    read_api_uses,
    read_shared_layout_uses,
    search_apis,
)
from app.services.screen_list import ScreenListService
from app.services.specification import SpecificationService

SERVICE = SpecificationService()
WORKSPACE = DesignWorkspaceService()
COMMENT_DISPLAY_FIELDS = {"author_avatar_url", "images"}

SECTIONS = {
    "screen": {
        "fields",
        "actions",
        "steps",
        "api_use_items",
        "states",
        "transitions",
        "artboards",
        "components",
        "mockups",
        "layout_images",
        "annotations",
        "shared_layouts",
        "mappings",
    },
    "api": {
        "request_fields",
        "response_fields",
        "responses",
        "processing_steps",
        "mappings",
    },
    "database": {"columns", "constraints", "indexes", "relationships", "mappings"},
}


def read_artifact(db: Session, data: DesignArtifactInput) -> dict:
    """概要、構造、モックアップ、仕様出力を選択して取得する。"""
    if data.section in {"openapi", "ddl"}:
        export = export_openapi if data.section == "openapi" else export_ddl
        return export(
            db, data.project_id, None, data.design_id, data.revision
        ).model_dump(mode="json")
    if data.revision:
        result = SERVICE.revision(
            db, data.project_id, data.design_id, data.revision
        ).snapshot.copy()
    elif data.section == "summary":
        row = SERVICE.get(db, data.project_id, data.design_id, include_content=False)
        return DesignArtifactSummary.model_validate(row).model_dump(mode="json")
    else:
        row = SERVICE.get(db, data.project_id, data.design_id)
        result = SpecificationRead.model_validate(row).model_dump(mode="json")
    content = result.pop("content", {})
    if data.section == "structure":
        result["content"] = {
            key: value for key, value in content.items() if key != "mockups"
        }
        result["mockup_count"] = len(content.get("mockups", []))
    if data.section == "mockups":
        result["mockups"] = content.get("mockups", [])
    return result


def read_items(db: Session, data: DesignItemsInput) -> dict:
    """大きいHTMLやレイアウト本体は専用指定で取得する。"""
    if data.revision is not None:
        snapshot = SERVICE.revision(
            db, data.project_id, data.design_id, data.revision
        ).snapshot
        content, version = snapshot["content"], data.revision
    else:
        row = SERVICE.get(db, data.project_id, data.design_id)
        content, version = row.content, row.version
    items = _section(content, data.section, data.parent_id)
    if data.item_ids is not None:
        ids = {str(identifier) for identifier in data.item_ids}
        items = [item for item in items if item.get("id") in ids]
    page = _page(items, data)
    if not data.include_html:
        page["items"] = [_compact_item(data.section, item) for item in page["items"]]
    return {
        "design_id": data.design_id,
        "version": version,
        "source": "revision" if data.revision else "current",
        "section": data.section,
        **page,
    }


def _section(
    content: dict, section: str, parent_id: UUID | None, *, for_edit: bool = False
):
    kind = content.get("type")
    if not isinstance(kind, str) or section not in SECTIONS.get(kind, set()):
        raise BadRequestError("設計の種類に含まれる構成を指定してください")
    if section not in {"components", "steps", "api_use_items"}:
        return content.setdefault(section, []) if for_edit else content.get(section, [])
    if section == "steps":
        event = next(
            (
                item
                for item in content.get("actions", [])
                if item["id"] == str(parent_id)
            ),
            None,
        )
        if event is None:
            raise NotFoundError("画面イベントが見つかりません")
        return event.setdefault("steps", []) if for_edit else event.get("steps", [])
    if section == "api_use_items":
        step = next(
            (
                item
                for event in content.get("actions", [])
                for item in event.get("steps", [])
                if item["id"] == str(parent_id)
            ),
            None,
        )
        if step is None or not step.get("api_use"):
            raise NotFoundError("API利用要求が見つかりません")
        usage = step["api_use"]
        return usage.setdefault("items", []) if for_edit else usage.get("items", [])
    parent = next(
        (
            item
            for item in content.get("artboards", [])
            if item.get("id") == str(parent_id)
        ),
        None,
    )
    if parent is None:
        raise NotFoundError("アートボードが見つかりません")
    return (
        parent.setdefault("components", [])
        if for_edit
        else parent.get("components", [])
    )


def _compact_item(section: str, item: dict) -> dict:
    if section == "mockups":
        return {key: value for key, value in item.items() if key not in {"html", "css"}}
    if section == "artboards":
        return {
            **{key: value for key, value in item.items() if key != "components"},
            "component_count": len(item.get("components", [])),
        }
    return item


def _replace_parts(item: dict, replacements: list[MockupReplacement]) -> dict:
    """指定した文字列が一か所だけにあるときに置き換え、違う場所の変更を防ぐ。"""
    item = dict(item)
    for number, part in enumerate(replacements, 1):
        source = item.get(part.field) or ""
        count = source.count(part.old_text)
        if count != 1:
            reason = "見つかりません" if count == 0 else f"{count}か所にあります"
            raise BadRequestError(
                f"replacementsの{number}番目：{part.field}に置き換える前の文字列が{reason}。"
                "一か所だけに一致するように指定してください"
            )
        item[part.field] = source.replace(part.old_text, part.new_text)
    return item


def _page(items: list, data) -> dict:
    start = (data.page - 1) * data.page_size
    return {
        "items": items[start : start + data.page_size],
        "total": len(items),
        "page": data.page,
        "page_size": data.page_size,
    }


def patch_artifacts(db: Session, actor: User, data: DesignArtifactPatchBatch) -> dict:
    """順に行をロックし、全行を照合してから同じ保存処理に渡す。"""
    prepared = db.no_autoflush
    updates = []
    with prepared:
        for patch in sorted(data.updates, key=lambda item: item.design_id):
            row = SERVICE.get(db, data.project_id, patch.design_id, lock=True)
            if row.version != patch.version:
                raise VersionConflictError(
                    SpecificationListItem.model_validate(row).model_dump(mode="json")
                )
            content = deepcopy(row.content)
            content.update(patch.settings)
            for edit in patch.items:
                items = _section(content, edit.section, edit.parent_id, for_edit=True)
                identifier = str(edit.item_id)
                index = next(
                    (
                        index
                        for index, item in enumerate(items)
                        if item.get("id") == identifier
                    ),
                    None,
                )
                if edit.mode == "add":
                    if index is not None:
                        raise BadRequestError("追加する項目IDがすでに存在します")
                    items.append({**edit.values, "id": identifier})
                elif index is None:
                    raise NotFoundError("変更する設計項目が見つかりません")
                elif edit.mode == "remove":
                    items.pop(index)
                else:
                    items[index] = _replace_parts(
                        {**items[index], **edit.values}, edit.replacements
                    )
            try:
                command = SpecificationUpdate.model_validate(
                    {
                        "title": row.title if patch.title is None else patch.title,
                        "summary": row.summary
                        if patch.summary is None
                        else patch.summary,
                        "content": content,
                        "version": patch.version,
                        "change_kind": patch.change_kind,
                    }
                )
            except ValidationError as exc:
                # 変更後の設計全体を検証するため、どの設計の誤りかを位置に含める。
                raise McpInvalidInputError.from_validation(
                    exc, prefix=f"design_id={patch.design_id}"
                ) from exc
            updates.append((row, command))
    for row, command in updates:
        SERVICE.stage_update(db, row, command, actor)
    return {
        "items": [
            SpecificationListItem.model_validate(row).model_dump(mode="json")
            for row, _ in updates
        ]
    }


def read_design(db: Session, actor: User, name: str, data) -> dict:
    if name == "list_design_screens":
        return (
            ScreenListService()
            .listing(db, data.project_id, data.filters, actor)
            .model_dump(mode="json")
        )
    if name == "search_design_apis":
        return search_apis(
            db,
            data.project_id,
            data.q,
            data.page,
            data.page_size,
            data.group_id,
            data.maturity,
            data.api_ids,
        ).model_dump(mode="json")
    if name == "get_design_api_uses":
        return read_api_uses(
            db, data.project_id, data.api_id, data.page, data.page_size
        ).model_dump(mode="json")
    if name == "get_design_items":
        return read_items(db, data)
    if name == "get_design_artifact":
        return read_artifact(db, data)
    if name == "list_design_artifacts":
        return SERVICE.list(
            db,
            data.project_id,
            data.kind,
            data.q,
            data.page,
            data.page_size,
            data.implementation,
        ).model_dump(mode="json")
    if name == "list_design_collections":
        return {
            "items": [
                CollectionRead.model_validate(row).model_dump(
                    mode="json", exclude={"configuration"}
                )
                for row in WORKSPACE.collections(db, data.project_id)
            ]
        }
    if name == "get_design_group_removal_impact":
        return WORKSPACE.group_removal_impact(
            db, data.project_id, data.group_id
        ).model_dump(mode="json")
    if name == "get_design_collection":
        return CollectionRead.model_validate(
            collection(db, data.project_id, data.collection_id, data.kind)
        ).model_dump(mode="json")
    if name == "get_design_diagram":
        return WORKSPACE.diagram(
            db,
            data.project_id,
            data.kind,
            data.group_id,
            data.q,
            data.page,
            data.page_size,
            collection_id=data.collection_id,
            include_references=data.include_references,
            namespace=data.namespace,
            screen_id=data.screen_id,
            screen_kind=data.screen_kind,
        ).model_dump(mode="json")
    if name == "get_design_links":
        page = _page(SERVICE.links(db, data.project_id, data.design_id, actor), data)
        page["items"] = [item.model_dump(mode="json") for item in page["items"]]
        return page
    if name == "get_design_changes":
        result = SERVICE.changes(
            db, data.project_id, data.design_id, data.base_version
        ).model_dump(mode="json")
        changes = result.pop("changes")
        return {**result, **_page(changes, data)}
    if name == "get_design_impact":
        row = SERVICE.get(db, data.project_id, data.design_id)
        result = analyze_impact(
            db, data.project_id, row, actor, data.base_version
        ).model_dump(mode="json")
        return {**result, **_page(result["items"], data)}
    if name == "list_design_review_requests":
        return {
            "items": [
                item.model_dump(mode="json")
                for item in DesignReviewService().listing(
                    db, data.project_id, actor, data.pending_only
                )
            ]
        }
    if name == "list_screen_diagram_comments":
        result = screen_diagram_review.listing(
            db, data.project_id, data.page, data.page_size
        )
        return {
            "diagram_revision": result.diagram_revision,
            "total": result.total,
            "page": data.page,
            "page_size": data.page_size,
            "items": [
                row.model_dump(mode="json", exclude=COMMENT_DISPLAY_FIELDS)
                for row in result.comments
            ],
        }
    if name == "list_design_comments":
        rows = SERVICE.comments(
            db, data.project_id, data.design_id, data.page, data.page_size
        )
        return {
            "items": [
                row.model_dump(mode="json", exclude=COMMENT_DISPLAY_FIELDS)
                for row in rows
            ],
            "total": SERVICE.repository.comment_count(db, data.design_id),
            "page": data.page,
            "page_size": data.page_size,
        }
    if name == "get_design_shared_layout_uses":
        return read_shared_layout_uses(
            db, data.project_id, data.layout_id, data.page, data.page_size
        ).model_dump(mode="json")
    if name == "preview_design_api_merge":
        return preview_merge(
            db, data.project_id, data.source_id, data.target_id
        ).model_dump(mode="json")
    raise NotFoundError()


def write_design(db: Session, actor: User, name: str, data) -> dict:
    if name == "save_design_screen_list":
        rows = ScreenListService().save(
            db, data.project_id, actor, data.data, commit=False
        )
        return {"items": [row.model_dump(mode="json") for row in rows]}
    if name == "create_screen_diagram_comment":
        return screen_diagram_review.post(
            db, data.project_id, data.data, actor, commit=False
        ).model_dump(mode="json", exclude=COMMENT_DISPLAY_FIELDS)
    if name == "resolve_screen_diagram_comment":
        return screen_diagram_review.resolve(
            db, data.project_id, data.comment_id, data.data, commit=False
        ).model_dump(mode="json", exclude=COMMENT_DISPLAY_FIELDS)
    if name == "create_design_comment":
        return SERVICE.comment(
            db, data.project_id, data.design_id, data.data, actor, commit=False
        ).model_dump(mode="json", exclude=COMMENT_DISPLAY_FIELDS)
    if name == "update_design_comment":
        return SERVICE.resolve(
            db,
            data.project_id,
            data.design_id,
            data.comment_id,
            data.data.version,
            data.data.is_resolved,
            actor,
            commit=False,
        ).model_dump(mode="json", exclude=COMMENT_DISPLAY_FIELDS)
    if name == "apply_design_api_merge":
        return apply_merge(
            db, data.project_id, actor, data.data, commit=False
        ).model_dump(mode="json")
    if name == "save_screen_diagram_route":
        return WORKSPACE.place_screen_edge(
            db, data.project_id, data.data, commit=False
        ).model_dump(mode="json")
    if name == "set_design_implementation_status":
        items = SERVICE.set_implementation(
            db,
            data.project_id,
            data.command(),
            actor,
            commit=False,
        )
        return {"items": [item.model_dump(mode="json") for item in items]}
    if name == "withdraw_design_revision":
        row = SERVICE.withdraw(
            db, data.project_id, data.design_id, data.version, actor, commit=False
        )
        return SpecificationListItem.model_validate(row).model_dump(mode="json")
    if name == "set_design_memberships":
        row = WORKSPACE.save_memberships(
            db, data.project_id, data.design_id, data.data, actor, commit=False
        )
        return SpecificationListItem.model_validate(row).model_dump(mode="json")
    if name == "create_design_review_request":
        return (
            DesignReviewService()
            .create(db, data.project_id, actor, data.data, commit=False)
            .model_dump(mode="json")
        )
    if name == "decide_design_review_request":
        return (
            DesignReviewService()
            .decide(
                db, data.project_id, data.request_id, actor, data.data, commit=False
            )
            .model_dump(mode="json")
        )
    if name == "create_related_design_draft":
        result = create_related_draft(
            db, data.project_id, actor, data.data, commit=False
        )
        return {
            "source": SpecificationListItem.model_validate(
                result.source, from_attributes=True
            ).model_dump(mode="json"),
            "created": result.created.model_dump(mode="json"),
        }
    if name == "patch_design_artifacts":
        return patch_artifacts(db, actor, data)
    if name == "remove_design_group":
        WORKSPACE.remove_empty_group(
            db, data.project_id, data.group_id, data.version, commit=False
        )
        return {"group_id": str(data.group_id)}
    if name in {"create_design_collection", "update_design_collection"}:
        value = WORKSPACE.save_collection(
            db, data.project_id, getattr(data, "collection_id", None), data.data
        )
        return CollectionRead.model_validate(value).model_dump(
            mode="json", exclude={"configuration"}
        )
    if name == "save_design_impact_decision":
        return save_impact(
            db, data.project_id, data.design_id, data.data, actor
        ).model_dump(mode="json")
    if name == "create_design_artifact":
        row = SERVICE.create(db, data.project_id, data.data, actor)
    elif name == "update_design_artifact":
        row = SERVICE.update(db, data.project_id, data.design_id, data.data, actor)
    else:
        raise NotFoundError()
    return SpecificationListItem.model_validate(row).model_dump(mode="json")
