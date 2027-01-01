"""画面設計の仮登録・関連付けと、呼び出し単位の利用要求を扱う。"""

from collections import defaultdict
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import Integer, String, case, cast, column, func, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.db.like import escape_like
from app.models.design_workspace import (
    DesignCollection,
    DesignMembership,
    ScreenListEditReceipt,
)
from app.models.specification import Specification
from app.models.user import User
from app.schemas.design_content import ApiUse
from app.schemas.screen_design_v3 import (
    ApiCandidate,
    ApiCandidates,
    ApiUseRead,
    ApiUses,
    RelatedDraftCreate,
    RelatedDraftRead,
    SharedLayoutUse,
    SharedLayoutUses,
)
from app.schemas.specification import (
    ApiSpecification,
    ScreenSpecification,
    SpecificationCreate,
    SpecificationListItem,
    SpecificationRead,
    SpecificationUpdate,
)
from app.services.artifact_release_snapshot import digest
from app.services.design_workspace import collection, lock_project, replace_memberships
from app.services.screen_list import ScreenListService
from app.services.specification import SpecificationService

SERVICE = SpecificationService()


def create_related_draft(
    db: Session,
    project_id: int,
    actor: User,
    command: RelatedDraftCreate,
    *,
    commit: bool = True,
) -> RelatedDraftRead:
    """元画面・参照先・再送記録を同じトランザクションで保存する。"""
    key = (project_id, actor.id, command.request_id)
    signature = digest(
        {
            "operation": "related-draft",
            "value": command.model_dump(mode="json", exclude_unset=True),
        }
    )
    lock_project(db, project_id)
    source = SERVICE.get(db, project_id, command.source_id, lock=True)
    SERVICE.check_locked_permissions(
        db, project_id, actor, "document:update", "document:create"
    )
    if source.kind != "screen":
        raise NotFoundError("画面設計が見つかりません")
    if receipt := db.get(ScreenListEditReceipt, key):
        if receipt.request_digest != signature:
            raise ConflictError()
        item = receipt.result[0]
        revision = SERVICE.revision(db, project_id, source.id, item["source_version"])
        return RelatedDraftRead(
            # 実装状態は版に含めないため、現在の値を返す。
            source=SpecificationRead.model_validate(
                {
                    **revision.snapshot,
                    "implementation_status": source.implementation_status,
                }
            ),
            created=SpecificationListItem.model_validate(item["created"]),
        )
    SERVICE.check_version(source, command.source.version)
    if command.assignee_id is not None and not any(
        member.id == command.assignee_id
        for member in ScreenListService.members(db, project_id)
    ):
        raise BadRequestError(
            "担当者は案件に所属する有効なメンバーから指定してください"
        )
    for group in sorted(command.group_ids):
        collection(db, project_id, group, "group")

    raw = command.source.content.model_dump(mode="json")
    step: dict | None = None
    field: dict | None = None
    if command.kind == "api":
        if command.field_id:
            field = next(
                (item for item in raw["fields"] if item["id"] == str(command.field_id)),
                None,
            )
            if field is None:
                raise BadRequestError("APIの取得元を設定する項目が見つかりません")
        else:
            event = next(
                (
                    item
                    for item in raw["actions"]
                    if item["id"] == str(command.event_id)
                ),
                None,
            )
            step = next(
                (
                    item
                    for item in (event or {}).get("steps", [])
                    if item["id"] == str(command.step_id) and item["kind"] == "api"
                ),
                None,
            )
            if step is None:
                raise BadRequestError("APIを利用する処理が見つかりません")
        api = command.api
        target_content = ApiSpecification(
            provisional=True,
            method=api.method if api and "method" in api.model_fields_set else None,
            path=api.path if api else "",
            collection_id=api.collection_id if api else None,
        )
    else:
        target_content = ScreenSpecification()
    created = SERVICE.stage_create(
        db,
        project_id,
        SpecificationCreate(
            title=command.title, summary=command.summary, content=target_content
        ),
        actor,
        assignee_id=command.assignee_id,
    )
    replace_memberships(db, project_id, created.id, command.group_ids)
    if step is not None:
        usage = step.get("api_use")
        if step.get("specification_id") and usage:
            usage["status"] = "pending"
            for item in usage.get("items", []):
                item.update(contract_path="", contract_version=None)
        step["specification_id"] = created.id
        step.setdefault("api_use", ApiUse().model_dump(mode="json"))
    elif field is not None:
        field["options_api_id"] = created.id
    else:
        transition = (
            command.transition.model_dump(mode="json", exclude_none=True)
            if command.transition is not None
            else {"name": command.title}
        )
        transition.setdefault("id", str(uuid4()))
        raw["transitions"].append({**transition, "target_id": created.id})
        if event_id := transition.get("event_id"):
            action = next(
                (item for item in raw["actions"] if item["id"] == event_id), None
            )
            if command.create_transition_event:
                if action is not None:
                    raise BadRequestError("同じIDのイベントが既にあります")
                action = {
                    "id": event_id,
                    "name": transition.get("name") or command.title,
                    "trigger": transition.get("trigger") or "クリック",
                    "steps": [],
                }
                raw["actions"].append(action)
            if action is None:
                raise BadRequestError("遷移へ割り当てるイベントが見つかりません")
            action["steps"].append(
                {
                    "id": str(uuid4()),
                    "kind": "transition",
                    "name": transition.get("name") or command.title,
                    "transition_id": transition["id"],
                }
            )
    try:
        updated = ScreenSpecification.model_validate(raw)
    except ValidationError as error:
        raise BadRequestError("参照追加後の画面仕様が無効です") from error
    SERVICE.stage_update(
        db,
        source,
        SpecificationUpdate(
            title=command.source.title,
            summary=command.source.summary,
            version=command.source.version,
            content=updated,
        ),
        actor,
    )
    result = RelatedDraftRead(
        source=SpecificationRead.model_validate(source),
        created=SpecificationListItem.model_validate(created),
    )
    db.add(
        ScreenListEditReceipt(
            project_id=project_id,
            actor_id=actor.id,
            request_id=command.request_id,
            request_digest=signature,
            result=[
                {
                    "source_version": source.version,
                    "created": result.created.model_dump(mode="json"),
                }
            ],
        )
    )
    db.flush()
    SERVICE.audit(db, created, actor.id, "created", commit=False)
    SERVICE.audit(db, source, actor.id, "updated", commit=False)
    if commit:
        db.commit()
    return result


def _calls(project_id: int):
    screen = aliased(Specification)
    events = (
        func.jsonb_array_elements(screen.content["actions"])
        .table_valued(column("value", JSONB))
        .alias("event")
    )
    steps = (
        func.jsonb_array_elements(events.c.value["steps"])
        .table_valued(column("value", JSONB))
        .alias("step")
    )
    call = steps.c.value
    return (
        select(
            screen.id.label("screen_id"),
            screen.title.label("screen_title"),
            events.c.value.label("event"),
            call.label("step"),
            call["api_use"].label("use"),
            call["specification_id"].as_integer().label("api_id"),
        )
        .select_from(screen)
        .join(events, true())
        .join(steps, true())
        .where(
            screen.project_id == project_id,
            screen.kind == "screen",
            screen.deleted_at.is_(None),
            call["kind"].as_string() == "api",
            call["specification_id"].as_integer().is_not(None),
        )
    ).subquery("calls")


def _screen_uses(project_id: int, ids: list[int]):
    calls = _calls(project_id)
    fields = (
        func.jsonb_array_elements(Specification.content["fields"])
        .table_valued(column("value", JSONB))
        .alias("screen_field")
    )
    field_api = fields.c.value["options_api_id"].as_integer()
    return (
        select(calls.c.api_id, calls.c.screen_id)
        .where(calls.c.api_id.in_(ids))
        .union_all(
            select(field_api, Specification.id.label("screen_id"))
            .select_from(Specification)
            .join(fields, true())
            .where(
                Specification.project_id == project_id,
                Specification.kind == "screen",
                Specification.deleted_at.is_(None),
                field_api.in_(ids),
            )
        )
        .subquery()
    )


def _screen_counts(db: Session, project_id: int, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    uses = _screen_uses(project_id, ids)
    return {
        key: count
        for key, count in db.execute(
            select(uses.c.api_id, func.count(func.distinct(uses.c.screen_id))).group_by(
                uses.c.api_id
            )
        )
    }


def _abstract_api():
    content = Specification.content
    return select(
        Specification.id,
        Specification.title,
        Specification.summary,
        content["method"].as_string().label("method"),
        content["path"].as_string().label("path"),
        content["operation"]["operationId"].as_string().label("operation_id"),
        content["operation"].as_string().is_not(None).label("has_operation"),
        content["provisional"].as_boolean().label("provisional"),
        content["collection_id"].as_string().label("collection_id"),
        content["detail_confirmed"].as_boolean().label("detail_confirmed"),
        Specification.version,
    )


def _candidates(db: Session, project_id: int, rows) -> list[ApiCandidate]:
    ids = [row.id for row in rows]
    counts = _screen_counts(db, project_id, ids)
    memberships = defaultdict(list)
    for id_, group in db.execute(
        select(DesignMembership.specification_id, DesignMembership.group_id)
        .where(
            DesignMembership.project_id == project_id,
            DesignMembership.specification_id.in_(ids),
        )
        .order_by(DesignMembership.group_id)
    ):
        memberships[id_].append(group)
    results = []
    for row in rows:
        use_count = counts.get(row.id, 0)
        contract = (
            row.method and row.path and (row.has_operation or not row.provisional)
        )
        maturity = (
            ("detailed" if row.detail_confirmed else "contract")
            if contract
            else ("requested" if use_count else "provisional")
        )
        results.append(
            ApiCandidate(
                id=row.id,
                title=row.title,
                summary=row.summary,
                method=row.method,
                path=row.path or "",
                operation_id=row.operation_id or "",
                group_ids=memberships[row.id],
                collection_id=row.collection_id,
                maturity=maturity,
                screen_count=use_count,
            )
        )
    return results


def search_apis(
    db: Session,
    project_id: int,
    q: str,
    page: int,
    page_size: int,
    group_id: UUID | None = None,
    maturity: str = "all",
    api_ids: list[int] | None = None,
) -> ApiCandidates:
    """認可された案件の全セットから、契約未定のAPIを含めて検索する。"""
    spec = Specification
    content = spec.content
    query = _abstract_api().where(
        spec.project_id == project_id,
        spec.kind == "api",
        spec.deleted_at.is_(None),
        content["superseded_by_id"].as_integer().is_(None),
    )
    if api_ids is not None:
        query = query.where(spec.id.in_(api_ids))
    contract = (
        content["method"].as_string().is_not(None)
        & (func.coalesce(content["path"].as_string(), "") != "")
        & (
            content["operation"].as_string().is_not(None)
            | ~func.coalesce(content["provisional"].as_boolean(), False)
        )
    )
    if maturity != "all":
        query = query.where(contract if maturity == "contract" else ~contract)
    order = []
    if q := q.strip():
        escaped = "%" + escape_like(q) + "%"
        form = q.removeprefix("API-").removeprefix("api-")
        exact_id = (
            spec.id == int(form)
            if form.isascii()
            and form.isdecimal()
            and len(form) <= 10
            and int(form) <= 2_147_483_647
            else spec.id == -1
        )
        calls = _calls(project_id)
        group_match = (
            select(DesignMembership.specification_id)
            .join(
                DesignCollection,
                (DesignCollection.id == DesignMembership.group_id)
                & (DesignCollection.project_id == DesignMembership.project_id),
            )
            .where(
                DesignMembership.project_id == project_id,
                DesignCollection.name.ilike(escaped, escape="\\"),
            )
        )
        query = query.where(
            or_(
                exact_id,
                *(
                    field.ilike(escaped, escape="\\")
                    for field in (
                        spec.title,
                        spec.summary,
                        content["path"].as_string(),
                        content["operation"]["operationId"].as_string(),
                        cast(content["operation"]["tags"], String),
                    )
                ),
                spec.id.in_(group_match),
                spec.id.in_(
                    select(calls.c.api_id).where(
                        cast(calls.c.use, String).ilike(escaped, escape="\\")
                    )
                ),
            )
        )
        order.append(
            case(
                (exact_id, 0),
                (func.lower(spec.title) == q.lower(), 1),
                (spec.title.ilike(escaped, escape="\\"), 2),
                else_=3,
            )
        )
    if group_id is not None:
        group = select(DesignMembership.specification_id).where(
            DesignMembership.project_id == project_id,
            DesignMembership.group_id == group_id,
        )
        order.append(case((spec.id.in_(group), 0), else_=1))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.execute(
            query.order_by(*order, spec.title, spec.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return ApiCandidates(
        items=_candidates(db, project_id, rows),
        total=total,
        page=page,
        page_size=page_size,
    )


def read_api_uses(
    db: Session, project_id: int, api_id: int, page: int, page_size: int
) -> ApiUses:
    """呼び出しを列挙する。要求の内容や名称から同一性を推測しない。"""
    row = db.execute(
        _abstract_api().where(
            Specification.project_id == project_id,
            Specification.id == api_id,
            Specification.kind == "api",
            Specification.deleted_at.is_(None),
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("API設計が見つかりません")
    api = _candidates(db, project_id, [row])[0]
    calls = _calls(project_id)
    filtered = select(calls).where(calls.c.api_id == api_id)
    total = db.scalar(select(func.count()).select_from(filtered.subquery())) or 0
    items = [
        ApiUseRead(
            screen_id=item.screen_id,
            screen_title=item.screen_title,
            event_id=item.event["id"],
            event_name=item.event.get("name", ""),
            step_id=item.step["id"],
            step_name=item.step.get("name", ""),
            use=ApiUse.model_validate(item.use) if item.use else None,
        )
        for item in db.execute(
            filtered.order_by(
                calls.c.screen_id,
                calls.c.event["id"].as_string(),
                calls.c.step["id"].as_string(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ]
    requirements = (
        func.jsonb_array_elements(calls.c.use["items"])
        .table_valued(column("value", JSONB))
        .alias("requirement")
    )
    requirement_count, pending = db.execute(
        select(
            func.count(),
            func.count().filter(
                or_(
                    func.coalesce(requirements.c.value["contract_path"].as_string(), "")
                    == "",
                    func.coalesce(
                        cast(
                            requirements.c.value["contract_version"].as_string(),
                            Integer,
                        ),
                        0,
                    )
                    != row.version,
                ),
            ),
        )
        .select_from(calls)
        .join(requirements, true())
        .where(calls.c.api_id == api_id)
    ).one()
    screens = _screen_uses(project_id, [api_id])
    reviewing, approved = db.execute(
        select(
            func.count().filter(Specification.status == "in_review"),
            func.count().filter(Specification.status == "approved"),
        ).where(Specification.id.in_(select(screens.c.screen_id)))
    ).one()
    return ApiUses(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        screen_count=api.screen_count,
        pending_count=pending,
        requirement_count=requirement_count,
        reviewing_screen_count=reviewing,
        approved_screen_count=approved,
        api=api,
    )


def read_shared_layout_uses(
    db: Session, project_id: int, layout_id: int, page: int, page_size: int
) -> SharedLayoutUses:
    """固定版を適用している案件内の現行画面を返す。"""
    layout = SERVICE.get(db, project_id, layout_id)
    if layout.kind != "screen" or layout.content.get("screen_kind") != "layout":
        raise NotFoundError("共通レイアウトが見つかりません")
    screen = Specification
    pins = (
        func.jsonb_array_elements(screen.content["shared_layouts"])
        .table_valued(column("value", JSONB))
        .alias("layout_pin")
    )
    query = (
        select(
            screen.id.label("screen_id"),
            screen.title.label("screen_title"),
            pins.c.value["version"].as_integer().label("layout_version"),
        )
        .select_from(screen)
        .join(pins, pins.c.value["target_id"].as_integer() == layout_id)
        .where(
            screen.project_id == project_id,
            screen.kind == "screen",
            screen.deleted_at.is_(None),
        )
    )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.order_by(screen.title, screen.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).mappings()
    return SharedLayoutUses(
        items=[SharedLayoutUse.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
