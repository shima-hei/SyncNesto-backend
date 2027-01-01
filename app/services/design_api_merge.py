"""仮APIの利用要求と固定版を保持し、現行の画面参照を統合する。"""

from copy import deepcopy

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.design_workspace import ScreenListEditReceipt
from app.models.specification import Specification
from app.models.user import User
from app.schemas.screen_design_v3 import ApiMergeApply, ApiMergePlan, ApiMergeScreen
from app.schemas.specification import SpecificationListItem, SpecificationUpdate
from app.services.artifact_release_snapshot import digest
from app.services.audit_log import AuditLogService
from app.services.design_workspace import lock_project
from app.services.specification import SpecificationService

SERVICE = SpecificationService()
MAX_MERGE_SCREENS = 100


def _api_rows(db: Session, project_id: int, source_id: int, target_id: int, lock: bool):
    if source_id == target_id:
        raise BadRequestError("別のAPIを統合先に指定してください")
    model = Specification
    query = (
        select(model)
        .where(
            model.project_id == project_id,
            model.id.in_((source_id, target_id)),
            model.kind == "api",
            model.deleted_at.is_(None),
        )
        .order_by(model.id)
        .execution_options(populate_existing=True)
    )
    rows = {
        row.id: row for row in db.scalars(query.with_for_update() if lock else query)
    }
    if len(rows) != 2:
        raise NotFoundError("選択したAPIが見つかりません")
    source, target = rows[source_id], rows[target_id]
    if (
        not source.content.get("provisional")
        or source.content.get("operation") is not None
    ):
        raise BadRequestError("正式契約が未定義の仮APIを統合元に指定してください")
    if source.content.get("superseded_by_id") or target.content.get("superseded_by_id"):
        raise BadRequestError("統合済みのAPIは統合元・統合先に指定できません")
    return source, target


def _screen_rows(db: Session, project_id: int, source_id: int, *, lock: bool = False):
    model = Specification
    step = {"kind": "api", "specification_id": source_id}
    query = (
        select(model)
        .where(
            model.project_id == project_id,
            model.kind == "screen",
            model.deleted_at.is_(None),
            or_(
                model.content.contains({"actions": [{"steps": [step]}]}),
                model.content.contains({"fields": [{"options_api_id": source_id}]}),
            ),
        )
        .order_by(model.id)
        .limit(MAX_MERGE_SCREENS + 1)
        .execution_options(populate_existing=True)
    )
    rows = list(db.scalars(query.with_for_update() if lock else query))
    if len(rows) > MAX_MERGE_SCREENS:
        raise BadRequestError(
            "参照元が100画面を超えています。先に利用元を整理してください"
        )
    return rows


def _uses(content: dict, source_id: int):
    steps = [
        step
        for action in content.get("actions", [])
        for step in action.get("steps", [])
        if step["kind"] == "api" and step.get("specification_id") == source_id
    ]
    fields = [
        field
        for field in content.get("fields", [])
        if field.get("options_api_id") == source_id
    ]
    return steps, fields


def _plan(
    db: Session,
    source: Specification,
    target: Specification,
    screens: list[Specification],
):
    model = Specification
    manual = [
        SpecificationListItem.model_validate(row)
        for row in db.scalars(
            select(model)
            .where(
                model.project_id == source.project_id,
                model.id != source.id,
                model.deleted_at.is_(None),
                or_(
                    model.content.contains({"mappings": [{"target_id": source.id}]}),
                    model.content.contains(
                        {
                            "processing_steps": [
                                {"kind": "api", "specification_id": source.id}
                            ]
                        }
                    ),
                ),
            )
            .order_by(model.id)
            .limit(MAX_MERGE_SCREENS)
        )
    ]
    affected = []
    for screen in screens:
        steps, fields = _uses(screen.content, source.id)
        affected.append(
            ApiMergeScreen(
                id=screen.id,
                version=screen.version,
                title=screen.title,
                status=screen.status,
                calls=len(steps),
                option_sources=len(fields),
                requirements=sum(
                    len((step.get("api_use") or {}).get("items", [])) for step in steps
                ),
            )
        )
    return ApiMergePlan(
        source=SpecificationListItem.model_validate(source),
        target=SpecificationListItem.model_validate(target),
        screens=affected,
        manual_references=manual,
        fingerprint=digest(
            {
                "source": [source.id, source.version],
                "target": [target.id, target.version],
                "screens": [(row.id, row.version) for row in affected],
                "manual": [(row.id, row.version) for row in manual],
            }
        ),
    )


def preview_merge(
    db: Session, project_id: int, source_id: int, target_id: int
) -> ApiMergePlan:
    source, target = _api_rows(db, project_id, source_id, target_id, False)
    return _plan(db, source, target, _screen_rows(db, project_id, source_id))


def apply_merge(
    db: Session,
    project_id: int,
    actor: User,
    command: ApiMergeApply,
    *,
    commit: bool = True,
) -> ApiMergePlan:
    key = (project_id, actor.id, command.request_id)
    signature = digest(
        {"operation": "merge-provisional-api", "input": command.model_dump(mode="json")}
    )
    lock_project(db, project_id, allow_references=True)
    if receipt := db.get(ScreenListEditReceipt, key):
        if receipt.request_digest != signature:
            raise ConflictError()
        return ApiMergePlan.model_validate(receipt.result[0])

    locked = _screen_rows(db, project_id, command.source_id, lock=True)
    source, target = _api_rows(
        db, project_id, command.source_id, command.target_id, True
    )
    # API行のロックを待った間に作成された参照も再取得する。
    screens = _screen_rows(db, project_id, source.id)
    plan = _plan(db, source, target, screens)
    if {row.id for row in screens} != {
        row.id for row in locked
    } or plan.fingerprint != command.fingerprint:
        raise ConflictError(
            "プレビュー後に設計または利用元が変わりました。もう一度影響を確認してください"
        )
    if plan.manual_references:
        raise BadRequestError(
            "設計間の項目マッピングとAPI内の参照は先に付け替えてください"
        )

    for row in screens:
        content = deepcopy(row.content)
        steps, fields = _uses(content, source.id)
        for step in steps:
            step["specification_id"] = target.id
            if use := step.get("api_use"):
                use["status"] = "pending"
                for item in use.get("items", []):
                    item["contract_path"] = ""
                    item["contract_version"] = None
        for field in fields:
            field["options_api_id"] = target.id
        SERVICE.stage_update(
            db,
            row,
            SpecificationUpdate.model_validate(
                {
                    "title": row.title,
                    "summary": row.summary,
                    "version": row.version,
                    "content": content,
                    # 参照先の付け替えだけで、実装する内容は変わらない。
                    "change_kind": "revision" if row.change_count else "wording",
                }
            ),
            actor,
        )
    source.content = {**source.content, "superseded_by_id": target.id}
    source.version += 1
    source.updated_by = actor.id
    SERVICE.record_revision(db, source, actor.id, content_changed=False)
    db.add(
        ScreenListEditReceipt(
            project_id=project_id,
            actor_id=actor.id,
            request_id=command.request_id,
            request_digest=signature,
            result=[plan.model_dump(mode="json")],
        )
    )
    AuditLogService().repository.create(
        db,
        event_type="specification.api_merged",
        actor_user_id=actor.id,
        project_id=project_id,
        resource_type="specification",
        resource_id=source.id,
        metadata={"target_id": target.id, "screen_ids": [row.id for row in screens]},
        commit=False,
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return plan
