"""OpenAPIとDB設計の出力、および選択したOpenAPI操作の取込。"""

from typing import Literal
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError
from app.models.specification import Specification, SpecificationRevision
from app.models.user import User
from app.repositories.specification import check_content_load
from app.schemas.design_content import DatabaseSpecification
from app.schemas.design_workspace import (
    DdlScope,
    FormatExport,
    OpenApiChange,
    OpenApiImport,
    OpenApiResult,
)
from app.schemas.specification import (
    ApiSpecification,
    SpecificationCreate,
    SpecificationRead,
)
from app.services.conflict import raise_if_version_conflict
from app.services.design_ddl import generate_ddl, label
from app.services.design_openapi import (
    METHODS,
    TEMPLATE,
    check_document,
    legacy_operation,
    operations,
    path_metadata,
)
from app.services.design_workspace import (
    DesignWorkspaceService,
    collection,
    lock_project,
)
from app.services.specification import SpecificationService


def format_rows(db: Session, project_id: int, kind: str, collection_id: UUID | None):
    """対象セット・モデルの設計だけを読み出す。"""
    query = (
        select(Specification)
        .where(
            Specification.project_id == project_id,
            Specification.kind == kind,
            Specification.deleted_at.is_(None),
            Specification.content["collection_id"].as_string() == str(collection_id)
            if collection_id is not None
            else Specification.content["collection_id"].as_string().is_(None),
        )
        .order_by(Specification.id)
        .limit(501)
    )
    check_content_load(db, query.with_only_columns(Specification.id))
    return list(db.scalars(query))


def import_specification(
    db: Session, project_id: int, data: OpenApiImport, user: User
) -> OpenApiResult:
    """差分を再計算し、明示選択した操作だけを一括で下書きへ反映する。"""
    parsed = operations(data.document)
    incoming_paths = path_metadata(data.document)
    if data.selections is not None:
        lock_project(db, project_id)
    target = collection(db, project_id, data.collection_id, "api_set")
    saved_paths = path_metadata(target.configuration)
    raise_if_version_conflict(
        current_version=target.version,
        requested_version=data.collection_version,
        current={"version": target.version, "name": target.name},
    )
    rows = format_rows(db, project_id, "api", data.collection_id)
    if len(rows) > 500:
        raise BadRequestError("仕様セットのAPI操作が500件を超えています")
    legacy = {row.id: ApiSpecification.model_validate(row.content) for row in rows}
    by_path = {
        (content.method, content.path): row
        for row in rows
        if (content := legacy[row.id]).path and content.method
    }
    by_name = {
        content.operation["operationId"]: row
        for row in rows
        if (content := legacy[row.id]).operation
        and isinstance(content.operation.get("operationId"), str)
    }
    candidates = {}
    report: list[OpenApiChange] = []
    seen: set[int] = set()
    for method, path, operation in parsed:
        key = f"{method} {path}"
        name = operation.get("summary") or operation.get("operationId") or key
        if not isinstance(name, str):
            raise BadRequestError("OpenAPI summaryは文字列にしてください")
        named = by_name.get(operation.get("operationId"))
        matched = by_path.get((method, path))
        if named is not None and matched is not None and named.id != matched.id:
            raise BadRequestError(
                "operationIdとメソッド・パスが別の既存APIに一致します"
            )
        row = named or matched
        if row is not None and row.id in seen:
            raise BadRequestError("複数の操作が同一の既存APIに一致します")
        candidates[key] = (method, path, operation, row)
        if row is not None:
            seen.add(row.id)
        unchanged = (
            row is not None
            and legacy[row.id].operation == operation
            and (method, path) == (legacy[row.id].method, legacy[row.id].path)
            and incoming_paths.get(path, {}) == saved_paths.get(path, {})
        )
        report.append(
            OpenApiChange(
                key=key,
                action="same" if unchanged else "edit" if row is not None else "add",
                title=name,
                specification_id=row.id if row is not None else None,
                version=row.version if row is not None else 0,
            )
        )
    for row in rows:
        if row.id not in seen and legacy[row.id].path and legacy[row.id].method:
            report.append(
                OpenApiChange(
                    key=f"{legacy[row.id].method} {legacy[row.id].path}",
                    action="retain",
                    title=row.title,
                    specification_id=row.id,
                    version=row.version,
                )
            )
    if data.selections is None:
        return OpenApiResult(changes=report)
    if not data.selections.keys() <= candidates.keys():
        raise BadRequestError("取込候補を確認し直してください")
    service = SpecificationService()
    updated: list[Specification] = []
    for key, expected in data.selections.items():
        method, path, operation, candidate = candidates[key]
        if candidate is None:
            raise_if_version_conflict(
                current_version=0, requested_version=expected, current={}
            )
            content = ApiSpecification.model_validate(
                {
                    "collection_id": target.id,
                    "method": method,
                    "path": path,
                    "operation": operation,
                }
            )
            title = (
                str(
                    operation.get("summary") or operation.get("operationId") or key
                ).strip()[:200]
                or key[:200]
            )
            checked = SpecificationCreate(title=title, content=content)
            row = Specification(
                project_id=project_id,
                kind="api",
                title=checked.title,
                summary="",
                content=content.model_dump(mode="json"),
                status="draft",
                version=1,
                created_by=user.id,
                updated_by=user.id,
            )
            db.add(row)
        else:
            row = service.get(db, project_id, candidate.id, lock=True)
            service.check_version(row, expected)
            content = ApiSpecification.model_validate(
                {
                    **row.content,
                    "method": method,
                    "path": path,
                    "operation": operation,
                }
            )
            SpecificationCreate(title=row.title, summary=row.summary, content=content)
            row.content = content.model_dump(mode="json")
            row.version += 1
            row.status = "draft"
            row.updated_by = user.id
        service.record_revision(db, row, user.id, change_kind="revision")
        updated.append(row)
    input_operation_paths = {path for _, path, _ in parsed}
    selected_paths = {candidates[key][1] for key in data.selections}
    saving_paths = {
        **{
            path: metadata
            for path, metadata in saved_paths.items()
            if path not in selected_paths
        },
        **{
            path: metadata
            for path, metadata in incoming_paths.items()
            if path in selected_paths or path not in input_operation_paths
        },
    }
    target.configuration = {
        key: value for key, value in data.document.items() if key != "paths"
    }
    if saving_paths:
        target.configuration["paths"] = saving_paths
    from app.schemas.design_workspace import CollectionInput

    CollectionInput(
        kind="api_set", name=target.name, configuration=target.configuration
    )
    target.version += 1
    for row in updated:
        service.audit(db, row, user.id, "openapi_imported", commit=False)
    db.commit()
    return OpenApiResult(changes=report, applied=len(updated))


def _project_openapi(db: Session, project_id: int, *, inspect: bool) -> FormatExport:
    """互換な仕様セットのみを1つの文書として出力する。"""
    collections = DesignWorkspaceService().collections(db, project_id, "api_set")
    combined: dict = {}
    warnings: list[str] = []
    for entry in [None, *collections]:
        result = export_openapi(
            db, project_id, entry.id if entry else None, None, None, inspect=True
        )
        document = result.document or {}
        paths = document.get("paths", {})
        warnings.extend(result.warnings)
        root = {
            key: value
            for key, value in document.items()
            if key not in {"info", "paths", "components"}
        }
        components = document.get("components", {})
        if not isinstance(components, dict):
            raise BadRequestError("共通定義をオブジェクトで指定してください")
        if not paths and not components:
            continue
        if not combined:
            combined = {
                **root,
                "info": {"title": "案件のAPI設計", "version": "0.1.0"},
                "paths": {},
                "components": {},
            }
        elif root != {
            key: value
            for key, value in combined.items()
            if key not in {"info", "paths", "components"}
        }:
            raise BadRequestError(
                "仕様セット間のOpenAPI版または共通設定が異なります。セットごとに出力してください"
            )
        for path, definition in paths.items():
            target = combined["paths"].setdefault(path, {})
            if not isinstance(definition, dict) or not isinstance(target, dict):
                if target != {} and target != definition:
                    raise BadRequestError(
                        f"仕様セット間で同じパスの設定が競合します（{path}）"
                    )
                combined["paths"][path] = definition
                continue
            for key, value in definition.items():
                if key in target and (key in METHODS or target[key] != value):
                    raise BadRequestError(
                        f"仕様セット間でパス・操作が競合します（{key} {path}）"
                    )
                target[key] = value
        for category, definitions in components.items():
            if category.startswith("x-"):
                previous = combined["components"].setdefault(category, definitions)
                if previous != definitions:
                    raise BadRequestError(
                        f"仕様セット間で共通定義の拡張が競合します（{category}）"
                    )
                continue
            if not isinstance(definitions, dict):
                raise BadRequestError("共通定義の分類をオブジェクトで指定してください")
            target = combined["components"].setdefault(category, {})
            for name, definition in definitions.items():
                if name in target and target[name] != definition:
                    raise BadRequestError(
                        f"仕様セット間で共通定義が競合します（{category}/{name}）"
                    )
                target[name] = definition
    if not combined:
        combined = {
            "openapi": "3.1.1",
            "info": {"title": "案件のAPI設計", "version": "0.1.0"},
            "paths": {},
        }
    operation_ids: set[str] = set()
    path_templates: set[str] = set()
    for path, methods in combined["paths"].items():
        if not path.startswith("/"):
            continue
        template = TEMPLATE.sub("{}", path)
        if template in path_templates:
            raise BadRequestError(f"仕様セット間で同じ構造のパスが競合します（{path}）")
        path_templates.add(template)
        for method, operation in methods.items():
            if method not in METHODS or not isinstance(operation, dict):
                continue
            operation_id = operation.get("operationId")
            if isinstance(operation_id, str):
                if operation_id in operation_ids:
                    raise BadRequestError(
                        f"仕様セット間で操作IDが重複しています（{operation_id}）"
                    )
                operation_ids.add(operation_id)
    check_document(combined, require_resolved_refs=not inspect)
    return FormatExport(document=combined, warnings=warnings)


def export_openapi(
    db: Session,
    project_id: int,
    collection_id: UUID | None,
    design_id: int | None,
    revision: int | None,
    *,
    scope: Literal["project"] | None = None,
    inspect: bool = False,
) -> FormatExport:
    """下書きの仕様セット、または指定された1操作の固定版を出力する。"""
    if scope == "project":
        if any(value is not None for value in (design_id, collection_id, revision)):
            raise BadRequestError(
                "案件全体の出力と個別の設計・版は同時に指定できません"
            )
        return _project_openapi(db, project_id, inspect=inspect)
    if revision is not None and design_id is None:
        raise BadRequestError("固定版の出力には設計IDを指定してください")
    rows: list[tuple[str, dict]] = []
    document: dict = {}
    specifications = SpecificationService()
    if design_id is not None:
        if revision is not None:
            fixed = specifications.revision(
                db, project_id, design_id, revision
            ).snapshot
            rows.append((fixed["title"], fixed["content"]))
            document = dict(fixed.get("collection", {}).get("configuration", {}))
        else:
            row = specifications.get(db, project_id, design_id)
            rows.append((row.title, row.content))
            if row.content.get("collection_id"):
                collection_id = UUID(row.content["collection_id"])
    else:
        loaded = format_rows(db, project_id, "api", collection_id)
        if len(loaded) > 500:
            raise BadRequestError("一度に出力できるAPI操作は500件までです")
        rows.extend((row.title, row.content) for row in loaded)
    if collection_id is not None and revision is None:
        target = collection(db, project_id, collection_id, "api_set")
        document = dict(target.configuration)
    document.setdefault("openapi", "3.1.1")
    document.setdefault("info", {"title": "API設計", "version": "0.1.0"})
    shared = path_metadata(document)
    emitted_paths = {raw.get("path") for _, raw in rows}
    document["paths"] = {
        path: metadata if path.startswith("x-") else dict(metadata)
        for path, metadata in shared.items()
        if design_id is None or path.startswith("x-") or path in emitted_paths
    }
    warnings = []
    for title, raw in rows:
        if raw["type"] != "api":
            raise BadRequestError("API設計を指定してください")
        content = ApiSpecification.model_validate(raw)
        if content.provisional and content.operation is None:
            warnings.append(f"{title}: 正式契約が未定義のため出力から除外")
            continue
        if not content.path.strip() or content.method is None:
            warnings.append(f"{title}: メソッドまたはパスが未確定のため出力から除外")
            continue
        path = document["paths"].setdefault(content.path, {})
        method = content.method.lower()
        if method in path:
            raise BadRequestError(
                f"メソッドとパスが重複しています（{content.method} {content.path}）"
            )
        path[method] = {
            **(
                content.operation
                if content.operation is not None
                else legacy_operation(content)
            )
        }
        path[method].setdefault("summary", title)
    check_document(document, require_resolved_refs=not inspect)
    return FormatExport(document=document, warnings=warnings)


def _foreign_key_targets(tables):
    return {
        constraint.target_id
        for table in tables.values()
        for constraint in table.constraints
        if constraint.kind == "foreign_key" and constraint.target_id is not None
    }


def _read_ddl_tables(db, project_id, identifiers):
    if not identifiers:
        return {}
    query = (
        select(Specification)
        .where(
            Specification.project_id == project_id,
            Specification.kind == "database",
            Specification.deleted_at.is_(None),
            Specification.id.in_(identifiers),
        )
        .order_by(Specification.id)
    )
    check_content_load(db, query.with_only_columns(Specification.id))
    return {
        row.id: DatabaseSpecification.model_validate(row.content)
        for row in db.scalars(query)
    }


def export_ddl(
    db: Session,
    project_id: int,
    collection_id: UUID | None,
    design_id: int | None,
    revision: int | None,
    scope: DdlScope | None = None,
) -> FormatExport:
    """保存済みのDB定義から指定範囲を出力する。"""
    external_tables = {}
    if revision is not None:
        if design_id is None:
            raise BadRequestError("固定版の出力には設計IDを指定してください")
        if scope not in (None, "table"):
            raise BadRequestError("固定版の出力範囲はこのテーブルのみです")
        snapshot = (
            SpecificationService()
            .revision(db, project_id, design_id, revision)
            .snapshot
        )
        data = snapshot["content"]
        if data["type"] != "database":
            raise BadRequestError("DB設計を指定してください")
        tables = {design_id: DatabaseSpecification.model_validate(data)}
        referenced_ids = _foreign_key_targets(tables)
        pins = [
            (item["id"], item["version"])
            for item in snapshot.get("dependencies", [])
            if item["kind"] == "database" and item["id"] in referenced_ids
        ]
        if pins:
            stored = SpecificationRevision
            external_tables = {
                identifier: DatabaseSpecification.model_validate(content)
                for identifier, content in db.execute(
                    select(stored.specification_id, stored.snapshot["content"])
                    .join(Specification, Specification.id == stored.specification_id)
                    .where(
                        Specification.project_id == project_id,
                        tuple_(stored.specification_id, stored.number).in_(pins),
                    )
                )
            }
    else:
        if design_id is not None:
            row = SpecificationService().get(db, project_id, design_id)
            data = SpecificationRead.model_validate(row).content
            if not isinstance(data, DatabaseSpecification):
                raise BadRequestError("DB設計を指定してください")
            collection_id = data.collection_id
            tables = {design_id: data}
        elif scope in ("table", "dependencies"):
            raise BadRequestError("この範囲の出力には設計IDを指定してください")

        if collection_id is not None:
            target = collection(db, project_id, collection_id, "db_model")
            if target.configuration.get("product", "PostgreSQL") != "PostgreSQL":
                raise BadRequestError("DDLの出力対象はPostgreSQLです")

        if scope in (None, "model"):
            rows = format_rows(db, project_id, "database", collection_id)
            if len(rows) > 500:
                raise BadRequestError("一度に出力できるテーブルは500件までです")
            tables = {
                row.id: DatabaseSpecification.model_validate(row.content)
                for row in rows
            }
        if scope == "dependencies":
            visited = set(tables)
            frontier = _foreign_key_targets(tables) - visited
            while frontier:
                visited.update(frontier)
                if len(visited) > 500:
                    raise BadRequestError("一度に出力できるテーブルは500件までです")
                next_tables = _read_ddl_tables(db, project_id, frontier)
                for item_collection in {
                    table.collection_id
                    for table in next_tables.values()
                    if table.collection_id is not None
                    and table.collection_id != collection_id
                }:
                    target = collection(db, project_id, item_collection, "db_model")
                    if (
                        target.configuration.get("product", "PostgreSQL")
                        != "PostgreSQL"
                    ):
                        raise BadRequestError("PostgreSQL以外のモデルに依存しています")
                tables.update(next_tables)
                frontier = _foreign_key_targets(next_tables) - visited
        elif scope in ("table", "model"):
            external_tables = _read_ddl_tables(
                db, project_id, _foreign_key_targets(tables) - tables.keys()
            )

    sql, warnings = generate_ddl(tables, external_tables=external_tables)
    return FormatExport(
        sql=sql,
        warnings=warnings,
        table_count=(len(tables) if sql else 0) if scope is not None else None,
        prerequisites=(
            sorted(
                {
                    label(table)
                    for key, table in external_tables.items()
                    if key not in tables
                }
            )
            if scope is not None and sql
            else []
        ),
    )
