"""変更内容を比較し、関連する設計は更新せず確認候補を返す。"""

import json
from collections import defaultdict
from hashlib import sha256
from types import SimpleNamespace
from typing import Literal, cast

from sqlalchemy import or_, select, tuple_
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.design_workspace import DesignImpactDecision
from app.models.specification import Specification, SpecificationRevision
from app.models.user import User
from app.schemas.design_workspace import (
    DesignImpactDifference,
    DesignImpactItem,
    DesignImpactRead,
    DesignImpactUpdate,
    ScreenDatabaseReference,
    ScreenDesignReference,
)
from app.services.design_impact_checks import mapping_change
from app.services.design_impact_shared import shared_changes
from app.services.design_paths import MISSING, design_value
from app.services.specification import SpecificationService

SPECIFICATIONS = SpecificationService()


def _screen_references(db: Session, row: Specification) -> list[ScreenDesignReference]:
    if row.kind != "screen":
        return []
    content = row.content
    paths: dict[int, list[str]] = defaultdict(list)
    for section in ("transitions", "shared_layouts", "mappings"):
        for item in content.get(section, []):
            if item.get("target_id") and item.get("id"):
                paths[item["target_id"]].append(f"content/{section}/{item['id']}")
    for field in content.get("fields", []):
        if field.get("options_api_id"):
            paths[field["options_api_id"]].append(
                f"content/fields/{field['id']}/options_api_id"
            )
    for event in content.get("actions", []):
        for step in event.get("steps", []):
            if step.get("specification_id"):
                paths[step["specification_id"]].append(
                    f"content/actions/{event['id']}/steps/{step['id']}"
                )
    if not paths:
        return []
    return [
        ScreenDesignReference(
            id=dependency["id"],
            title=dependency["title"],
            kind=dependency["kind"],
            paths=paths[dependency["id"]],
        )
        for dependency in SPECIFICATIONS.repository.design_dependencies(db, row)
        if dependency["id"] in paths
    ]


def _api_contract(content: dict) -> str:
    method, path = content.get("method"), content.get("path")
    if (
        not method
        or not path
        or (content.get("provisional") and not content.get("operation"))
    ):
        return "契約未確定"
    return f"{method} {path}"


def _impact_value(value: object) -> str:
    if value is MISSING:
        return "項目なし"
    if isinstance(value, dict):
        value = {
            key: value[key]
            for key in (
                "name",
                "type",
                "data_type",
                "format",
                "required",
                "minimum",
                "maximum",
                "minLength",
                "maxLength",
                "enum",
            )
            if key in value
        }
    return (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, default=str)
    )[:250]


def _outbound_api_impacts(db: Session, row: Specification):
    if row.kind != "screen":
        return
    calls = [
        (event, step)
        for event in row.content.get("actions", [])
        for step in event.get("steps", [])
        if step.get("kind") == "api" and step.get("specification_id")
    ]
    if not calls:
        return
    apis = {
        api.id: api
        for api in db.scalars(
            select(Specification).where(
                Specification.project_id == row.project_id,
                Specification.deleted_at.is_(None),
                Specification.kind == "api",
                Specification.id.in_({step["specification_id"] for _, step in calls}),
            )
        )
    }
    pinned = (
        db.scalar(
            select(SpecificationRevision.snapshot)
            .where(
                SpecificationRevision.specification_id == row.id,
                SpecificationRevision.snapshot.has_key("dependencies"),  # noqa: W601
            )
            .order_by(SpecificationRevision.number.desc())
            .limit(1)
        )
        or {}
    )
    versions = {
        item["id"]: item["version"]
        for item in pinned.get("dependencies", [])
        if item.get("kind") == "api"
    }
    inspected = []
    for event, step in calls:
        api = apis.get(step["specification_id"])
        if api is None or api.version <= 1:
            continue
        requirements = (step.get("api_use") or {}).get("items") or [None]
        for item in requirements:
            base = (
                (item or {}).get("contract_version")
                or versions.get(api.id)
                or api.version - 1
            )
            if base < api.version:
                inspected.append((api, base, event, step, item))
    if not inspected:
        return
    revisions = {
        (revision.specification_id, revision.number): revision.snapshot["content"]
        for revision in db.scalars(
            select(SpecificationRevision).where(
                tuple_(
                    SpecificationRevision.specification_id, SpecificationRevision.number
                ).in_({(api.id, base) for api, base, _, _, _ in inspected})
            )
        )
        if "content" in revision.snapshot
    }
    for api, base, event, step, item in inspected:
        previous = revisions.get((api.id, base))
        if previous is None or all(
            previous.get(key) == api.content.get(key)
            for key in ("method", "path", "operation", "provisional")
        ):
            continue
        canonical_path = (item or {}).get("contract_path")
        before, after = _api_contract(previous), _api_contract(api.content)
        reason = (
            "関連するAPI契約に変更があります。呼び出しの利用要求を確認してください。"
        )
        rating: Literal["review", "error"] = "review"
        if canonical_path:
            old = design_value(SimpleNamespace(content=previous), canonical_path)
            new = design_value(api, canonical_path)
            if old != new:
                before, after = _impact_value(old), _impact_value(new)
                if new is MISSING:
                    reason, rating = "契約に対応する項目が見つかりません。", "error"
                else:
                    reason = "利用要求に対応する契約項目が変更されています。"
        path = f"content/actions/{event['id']}/steps/{step['id']}"
        if item:
            path += f"/api_use/items/{item['id']}"
        subject = " / ".join(
            filter(
                None, (event.get("name"), step.get("name"), (item or {}).get("name"))
            )
        )
        yield DesignImpactItem(
            key=_key(f"outbound-api/{api.id}/{base}/{api.version}/{path}"),
            title=api.title,
            target_type="specification",
            target_id=str(api.id),
            target_version=api.version,
            level=rating,
            detail=reason,
            target_paths=[canonical_path] if canonical_path else [],
            change=DesignImpactDifference(
                base_version=base,
                current_version=api.version,
                before=before,
                after=after,
                subject=subject[:300],
                source_path=path,
            ),
        )


def _flatten(value, path="content"):
    """項目がUUIDを持つ場合、順番を除いて差分を比較する。"""
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {
                "mappings",
                "id",
                "x-syncnesto-id",
                "x-syncnesto-property-order",
            }:
                continue
            yield from _flatten(child, f"{path}/{key}")
    elif isinstance(value, list) and all(
        isinstance(item, dict) and item.get("id") for item in value
    ):
        for item in value:
            yield from _flatten(item, f"{path}/{item['id']}")
    else:
        yield path, value


def _key(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _mapping_result(before, source, other, mapping, *, reverse):
    change = mapping_change(before, source, other, mapping, reverse=reverse)
    if change is None:
        return None
    level, detail = change
    return DesignImpactItem(
        key=_key(f"mapping/{mapping['id']}"),
        level=level,
        detail=detail[:500],
        title=other.title,
        target_type="specification",
        target_id=str(other.id),
        target_version=other.version,
    )


def _dependent_designs(db: Session, row: Specification):
    document = Specification.content
    referenced = [{"target_id": row.id}]
    step = [{"specification_id": row.id}]
    conditions = [
        document[key].contains(referenced)
        for key in ("mappings", "constraints", "relationships", "transitions")
    ]
    return db.scalars(
        select(Specification)
        .where(
            Specification.project_id == row.project_id,
            Specification.id != row.id,
            Specification.deleted_at.is_(None),
            or_(
                *conditions,
                document["processing_steps"].contains(step),
                document["actions"].contains([{"steps": step}]),
                document["fields"].contains([{"options_api_id": row.id}]),
                document["shared_layouts"].contains(referenced),
            ),
        )
        .order_by(Specification.id)
        # 本文が大きいため、判定の済んだ設計から順に手放す。
        .execution_options(yield_per=20)
    )


def _reference_impact(source: Specification, other: Specification):
    own = source.content
    content = other.content
    related_keys = ("constraints", "relationships", "transitions", "shared_layouts")
    relations = [
        (item, f"content/{kind}/{item['id']}")
        for kind in related_keys
        for item in content.get(kind, [])
        if item.get("target_id") == source.id and item.get("id")
    ]
    paths = [path for _, path in relations]
    for step in content.get("processing_steps", []):
        if step.get("specification_id") == source.id and step.get("id"):
            paths.append(f"content/processing_steps/{step['id']}/name")
    for action in content.get("actions", []):
        for step in action.get("steps", []):
            if (
                step.get("specification_id") == source.id
                and step.get("id")
                and action.get("id")
            ):
                paths.append(f"content/actions/{action['id']}/steps/{step['id']}")
    for item in content.get("fields", []):
        if item.get("options_api_id") == source.id and item.get("id"):
            paths.append(f"content/fields/{item['id']}/name")
    if not paths:
        return None
    columns = {item["id"] for item in own.get("columns", [])}
    missing = any(
        item.get("kind") == "foreign_key"
        and not set(item.get("target_column_ids", [])) <= columns
        for item, _ in relations
    )
    detail = (
        "外部キーが存在しない参照カラムを指しています。"
        if missing
        else "更新された画面・API・テーブルを処理または図の接続から参照しています。"
    )
    return DesignImpactItem(
        key=_key(f"reference/{other.id}"),
        level="error" if missing else "review",
        title=other.title,
        target_type="specification",
        target_id=str(other.id),
        target_version=other.version,
        detail=detail,
        target_paths=paths,
    )


def _use_impacts(before, source: Specification, other: Specification):
    if source.kind != "api" or other.kind != "screen":
        return
    current = source.content
    prior = before.content
    if all(
        prior.get(key) == current.get(key)
        for key in ("path", "method", "operation", "provisional")
    ):
        return
    for event in other.content.get("actions", []):
        for step in event.get("steps", []):
            if step.get("kind") != "api" or step.get("specification_id") != source.id:
                continue
            use = step.get("api_use") or {}
            for item in use.get("items", []):
                path = item.get("contract_path")
                if not path:
                    detail, level = "利用要求に正式契約の対応先がありません。", "review"
                else:
                    old_value, new_value = (
                        design_value(before, path),
                        design_value(source, path),
                    )
                    if new_value is MISSING:
                        detail, level = (
                            "対応先の項目が新しい契約に見つかりません。",
                            "error",
                        )
                    elif (
                        old_value != new_value
                        or prior.get("path") != current.get("path")
                        or prior.get("method") != current.get("method")
                    ):
                        detail, level = (
                            "対応先の型・制約・契約上の位置を確認してください。",
                            "review",
                        )
                    else:
                        continue
                label = " / ".join(
                    value
                    for value in (event.get("name"), step.get("name"), item.get("name"))
                    if value
                )
                yield DesignImpactItem(
                    key=_key(f"api-use/{item['id']}"),
                    title=other.title,
                    target_type="specification",
                    target_id=str(other.id),
                    target_version=other.version,
                    level=level,
                    detail=f"{label}　{detail}"[:500],
                )


def _screen_database_uses(
    db: Session, row: Specification
) -> list[ScreenDatabaseReference]:
    if row.kind != "screen":
        return []
    api_ids = {
        step["specification_id"]
        for event in row.content.get("actions", [])
        for step in event.get("steps", [])
        if step["kind"] == "api" and step.get("specification_id")
    } | {
        field["options_api_id"]
        for field in row.content.get("fields", [])
        if field.get("options_api_id")
    }
    if not api_ids:
        return []
    scope = (
        Specification.project_id == row.project_id,
        Specification.deleted_at.is_(None),
    )
    api_rows = db.execute(
        select(
            Specification.id,
            Specification.title,
            Specification.content["processing_steps"].label("steps"),
            Specification.content["mappings"].label("mappings"),
        ).where(*scope, Specification.kind == "api", Specification.id.in_(api_ids))
    )
    pairs = {
        (api.id, api.title, target)
        for api in api_rows
        for target in {
            step["specification_id"]
            for step in api.steps or []
            if step["kind"] in {"db_read", "db_write"} and step.get("specification_id")
        }
        | {mapping["target_id"] for mapping in api.mappings or []}
    }
    if not pairs:
        return []
    tables = dict(
        db.execute(
            select(Specification.id, Specification.title).where(
                *scope,
                Specification.kind == "database",
                Specification.id.in_({target for _, _, target in pairs}),
            )
        )
        .tuples()
        .all()
    )
    return [
        ScreenDatabaseReference(
            api_id=api,
            api_title=title,
            database_id=target,
            database_title=tables[target],
        )
        for api, title, target in sorted(pairs)
        if target in tables
    ][:50]


def analyze_impact(
    db: Session,
    project_id: int,
    row: Specification,
    user: User,
    base_version: int | None,
) -> DesignImpactRead:
    """版比較と関連から要確認候補を出す。候補先の現行設計を変更しない。"""
    candidates = select(SpecificationRevision).where(
        SpecificationRevision.specification_id == row.id,
        SpecificationRevision.number < row.version,
    )
    if base_version is not None:
        candidates = candidates.where(SpecificationRevision.number == base_version)
    candidates = candidates.order_by(SpecificationRevision.number.desc()).limit(20)
    past = None
    for revision in db.scalars(candidates):
        if base_version is not None or revision.snapshot.get("content") != row.content:
            past = revision
            break
    if base_version is not None and past is None:
        raise NotFoundError("比較元の設計版が見つかりません")
    result = DesignImpactRead(
        source_version=row.version,
        base_version=past.number if past is not None else None,
        items=[],
        database_uses=_screen_database_uses(db, row),
        related_designs=_screen_references(db, row),
    )
    result.items = [
        DesignImpactItem(
            key=_key(key),
            title=row.title,
            target_type="specification",
            target_id=str(row.id),
            target_version=row.version,
            level=level,
            detail=detail[:500],
        )
        for key, level, detail in shared_changes(db, row)
    ]
    result.items.extend(_outbound_api_impacts(db, row))
    if past is None:
        return _with_decisions(db, row, result)

    before_content = past.snapshot.get("content", {})
    before, after = dict(_flatten(before_content)), dict(_flatten(row.content))
    changes = sorted(
        key for key in before.keys() | after.keys() if before.get(key) != after.get(key)
    )
    if not changes:
        return _with_decisions(db, row, result)
    count = len(changes)
    result.changes = [
        DesignImpactDifference(
            base_version=past.number,
            current_version=row.version,
            before=_impact_value(before.get(path, MISSING)),
            after=_impact_value(after.get(path, MISSING)),
            source_path=path[:300],
        )
        for path in changes[:100]
        if len(path) <= 300
    ]
    entries = result.items
    for target in SPECIFICATIONS.links(db, project_id, row.id, user):
        entries.append(
            DesignImpactItem(
                key=_key(f"{target.target_type}/{target.target_id}"),
                level="review",
                title=target.title,
                target_type=target.target_type,
                target_id=target.target_id,
                container_id=target.container_id,
                detail=f"設計の{count}項目が変更されています",
            )
        )
    for item in SPECIFICATIONS.related(
        db, project_id, "specification", str(row.id), user
    ):
        entries.append(
            DesignImpactItem(
                key=_key(f"related/{item.id}"),
                level="review",
                title=item.title,
                target_type="specification",
                target_id=str(item.id),
                target_version=item.version,
                detail=f"参照している設計の{count}項目が変更されています",
            )
        )
    mappings = row.content.get("mappings", [])
    mapping_targets = {item["target_id"] for item in mappings}
    targets = {
        target.id: target
        for target in db.scalars(
            select(Specification).where(
                Specification.project_id == project_id,
                Specification.id.in_(mapping_targets),
                Specification.deleted_at.is_(None),
            )
        )
    }
    original = SimpleNamespace(content=before_content)
    for mapping in mappings:
        target = targets.get(mapping["target_id"])
        if target is None:
            continue
        impact = _mapping_result(original, row, target, mapping, reverse=False)
        if impact:
            entries.append(impact)
    for dependent in _dependent_designs(db, row):
        entries.extend(_use_impacts(original, row, dependent))
        for mapping in dependent.content.get("mappings", []):
            if mapping["target_id"] == row.id:
                impact = _mapping_result(
                    original, row, dependent, mapping, reverse=True
                )
                if impact:
                    entries.append(impact)
        reference = _reference_impact(row, dependent)
        if reference:
            entries.append(reference)
    return _with_decisions(db, row, result)


def _with_decisions(db: Session, row: Specification, result: DesignImpactRead):
    if not result.items:
        return result
    states = {
        item.key: item.status
        for item in db.scalars(
            select(DesignImpactDecision).where(
                DesignImpactDecision.project_id == row.project_id,
                DesignImpactDecision.specification_id == row.id,
                DesignImpactDecision.source_version == row.version,
            )
        )
    }
    for item in result.items:
        item.status = cast(
            "Literal['confirmed', 'needs_action', 'pending']",
            states.get(item.key, "pending"),
        )
    return result


def save_impact(
    db: Session, project_id: int, design_id: int, data: DesignImpactUpdate, user: User
):
    """競合を防止し、現行の影響候補にだけ判断を記録する。"""
    row = SPECIFICATIONS.get(db, project_id, design_id, lock=True)
    SPECIFICATIONS.check_version(row, data.source_version)
    result = analyze_impact(db, project_id, row, user, None)
    selected = next((item for item in result.items if item.key == data.key), None)
    if selected is None:
        raise NotFoundError("確認対象が見つかりません")
    db.merge(
        DesignImpactDecision(
            project_id=project_id,
            specification_id=design_id,
            source_version=row.version,
            key=data.key,
            status=data.status,
        )
    )
    db.commit()
    selected.status = data.status
    return result
