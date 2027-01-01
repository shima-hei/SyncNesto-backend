"""設計書と関連候補のProject単位の永続化。"""

from uuid import UUID

from sqlalchemy import ColumnElement, Select, String, Text, cast, func, or_, select
from sqlalchemy.orm import Session, defer, load_only

from app.core.exceptions import BadRequestError
from app.db.like import escape_like
from app.models.design_workspace import (
    DesignCollection,
    DesignMembership,
    DesignPlacement,
    ScreenEdgePlacement,
)
from app.models.document import ProjectDocument
from app.models.requirement import Requirement, RequirementDocument
from app.models.specification import (
    Specification,
    SpecificationComment,
    SpecificationLink,
    SpecificationRevision,
)
from app.models.task import Task
from app.models.test_design import TestDesign, TestItem
from app.schemas.specification import SpecificationRead

MAX_CONTENT_LOAD_BYTES = 50_000_000
TARGETS = {
    "requirement": (
        Requirement,
        "requirement_id",
        Requirement.title,
        RequirementDocument,
        Requirement.document_id,
    ),
    "task": (Task, "task_id", Task.title, None, None),
    "test_item": (
        TestItem,
        "test_item_id",
        TestItem.content,
        TestDesign,
        TestItem.design_id,
    ),
    "specification": (
        Specification,
        "related_specification_id",
        Specification.title,
        None,
        None,
    ),
    "document": (ProjectDocument, "document_id", ProjectDocument.title, None, None),
}

SUMMARY_COLUMNS = (
    Specification.id,
    Specification.kind,
    Specification.title,
    Specification.summary,
    Specification.status,
    Specification.implementation_status,
    Specification.implemented_version,
    Specification.change_count,
    Specification.version,
    Specification.updated_at,
)


def implementation_condition(value: str) -> ColumnElement[bool]:
    """実装状態の絞り込み条件。activeは未設定を含む廃止以外とする。"""
    column = Specification.implementation_status
    planned = (column == "implemented") & (Specification.change_count > 0)
    if value == "active":
        return column.is_distinct_from("deprecated")
    if value == "planned":
        return planned
    if value == "needed":
        return or_(column == "not_implemented", planned)
    return column.is_(None) if value == "unset" else column == value


def check_content_load(db: Session, identifiers: Select[tuple[int]]) -> None:
    """本文をまとめて読み込む前に、合計の大きさをDB側で確認する。"""
    total = db.scalar(
        select(func.sum(func.octet_length(cast(Specification.content, Text)))).where(
            Specification.id.in_(identifiers)
        )
    )
    if (total or 0) > MAX_CONTENT_LOAD_BYTES:
        raise BadRequestError(
            "対象の設計が大きすぎます。モデルや仕様セットを分けて操作してください"
        )


def pending_screen_api_counts(
    dependencies: list[dict] | None, actions: list[dict] | None
) -> tuple[int, int]:
    api_versions = {
        item["id"]: item["version"]
        for item in dependencies or []
        if item.get("kind") == "api"
    }
    pending = sum(
        (item.get("api_contract") or {}).get("defined") is False
        for item in dependencies or []
    )
    unmapped = sum(
        not item.get("contract_path")
        or item.get("contract_version")
        != api_versions.get(step.get("specification_id"))
        for action in actions or []
        for step in action.get("steps", [])
        for item in (step.get("api_use") or {}).get("items", [])
    )
    return pending, unmapped


class SpecificationRepository:
    """本文の更新と関連の変更は親行をロックして直列化する。"""

    def get(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        *,
        lock: bool = False,
        include_content: bool = True,
    ):
        query = select(Specification).where(
            Specification.id == specification_id,
            Specification.project_id == project_id,
            Specification.deleted_at.is_(None),
        )
        if not include_content:
            query = query.options(defer(Specification.content, raiseload=True))
        return db.scalar(query.with_for_update() if lock else query)

    def list(
        self,
        db: Session,
        project_id: int,
        kind: str | None,
        q: str,
        page: int,
        page_size: int,
        implementation: str | None = None,
    ):
        query = select(Specification).where(
            Specification.project_id == project_id, Specification.deleted_at.is_(None)
        )
        if implementation:
            query = query.where(implementation_condition(implementation))
        if kind:
            query = query.where(Specification.kind == kind)
        if q:
            escaped = escape_like(q)
            query = query.where(
                or_(
                    Specification.title.ilike(f"%{escaped}%", escape="\\"),
                    Specification.summary.ilike(f"%{escaped}%", escape="\\"),
                )
            )
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = db.scalars(
            query.options(load_only(*SUMMARY_COLUMNS))
            .order_by(Specification.updated_at.desc(), Specification.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return rows, total

    def lock_many(
        self, db: Session, project_id: int, specification_ids: set[int]
    ) -> dict[int, Specification]:
        """ID順にロックし、同時の一括変更が互いを待ち続けないようにする。"""
        rows = db.scalars(
            select(Specification)
            .options(load_only(*SUMMARY_COLUMNS, Specification.project_id))
            .where(
                Specification.project_id == project_id,
                Specification.id.in_(specification_ids),
                Specification.deleted_at.is_(None),
            )
            .order_by(Specification.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
        return {row.id: row for row in rows}

    def revision(
        self,
        db: Session,
        row: Specification,
        actor_id: int,
        *,
        reviewed: dict | None = None,
        pending_api_acknowledged: bool = False,
        change_kind: str | None = None,
    ):
        """本文の版を追加し、承認ではレビュー版の参照を固定する。"""
        db.flush()
        snapshot = SpecificationRead.model_validate(row).model_dump(
            mode="json",
            exclude={
                "implementation_status",
                "implemented_version",
                "implemented_at",
                "change_count",
            },
        )
        if (
            pending_api_acknowledged
            and reviewed is not None
            and any(
                pending_screen_api_counts(
                    reviewed.get("dependencies"),
                    reviewed.get("content", {}).get("actions"),
                )
            )
        ):
            snapshot["pending_api_acknowledged"] = True
        if reviewed is not None:
            for key in (
                "groups",
                "placements",
                "collection",
                "dependencies",
                "edge_placements",
            ):
                if key in reviewed:
                    snapshot[key] = reviewed[key]
        elif row.status in {"in_review", "approved"}:
            groups = db.execute(
                select(DesignCollection.id, DesignCollection.name)
                .join(
                    DesignMembership,
                    DesignCollection.id == DesignMembership.group_id,
                )
                .where(
                    DesignMembership.project_id == row.project_id,
                    DesignMembership.specification_id == row.id,
                )
            )
            snapshot["groups"] = [
                {"id": str(identifier), "name": name} for identifier, name in groups
            ]
            dependencies = self.design_dependencies(db, row)
            placements = self._fixed_placements(
                db, row.project_id, [row.id, *(item["id"] for item in dependencies)]
            )
            snapshot["placements"] = placements.get(row.id, [])
            snapshot["dependencies"] = [
                {**item, "placements": placements.get(item["id"], [])}
                for item in dependencies
            ]
            if row.kind == "screen":
                transition_ids = [
                    UUID(item["id"]) for item in row.content.get("transitions", [])
                ]
                saved_routes = (
                    db.scalars(
                        select(ScreenEdgePlacement)
                        .where(
                            ScreenEdgePlacement.project_id == row.project_id,
                            ScreenEdgePlacement.source_id == row.id,
                            ScreenEdgePlacement.transition_id.in_(transition_ids),
                        )
                        .order_by(
                            ScreenEdgePlacement.view_key,
                            ScreenEdgePlacement.transition_id,
                        )
                    )
                    if transition_ids
                    else []
                )
                snapshot["edge_placements"] = [
                    {
                        "view": value.view_key,
                        "id": str(value.transition_id),
                        "route": value.route,
                        "version": value.version,
                    }
                    for value in saved_routes
                    if value.route is not None
                ]
            collection_id = row.content.get("collection_id")
            if collection_id is not None:
                collection = db.scalar(
                    select(DesignCollection).where(
                        DesignCollection.project_id == row.project_id,
                        DesignCollection.id == UUID(collection_id),
                    )
                )
                if collection is not None:
                    snapshot["collection"] = {
                        "id": str(collection.id),
                        "version": collection.version,
                        "name": collection.name,
                        "configuration": collection.configuration,
                    }
        db.add(
            SpecificationRevision(
                specification_id=row.id,
                number=row.version,
                change_kind=change_kind,
                snapshot=snapshot,
                created_by=actor_id,
            )
        )

    def design_dependencies(self, db: Session, row: Specification) -> list[dict]:
        """本文と関連表にある設計参照の版を、同じ案件から取得する。"""
        content = row.content
        targets = {
            item["target_id"]
            for key in ("transitions", "constraints", "relationships", "mappings")
            for item in content.get(key, [])
            if item.get("target_id") is not None
        }
        targets.update(
            step["specification_id"]
            for flow in (
                content.get("processing_steps", []),
                *(event.get("steps", []) for event in content.get("actions", [])),
            )
            for step in flow
            if step.get("specification_id") is not None
        )
        targets.update(
            item["options_api_id"]
            for item in content.get("fields", [])
            if item.get("options_api_id") is not None
        )
        pins = {
            item["target_id"]: item["version"]
            for item in content.get("shared_layouts", [])
        }
        targets.update(pins)
        links = select(SpecificationLink.related_specification_id).where(
            SpecificationLink.specification_id == row.id,
            SpecificationLink.related_specification_id.is_not(None),
        )
        table = Specification
        candidates = db.execute(
            select(
                table.id,
                table.version,
                table.kind,
                table.title,
                table.content["route"].as_string().label("route"),
                table.content["path"].as_string().label("path"),
                table.content["method"].as_string().label("method"),
                table.content["operation"]["operationId"]
                .as_string()
                .label("operation_id"),
                table.content["operation"]
                .as_string()
                .is_not(None)
                .label("has_operation"),
                table.content["provisional"].as_boolean().label("provisional"),
                table.content["physical_name"].as_string().label("physical_name"),
            )
            .where(
                table.project_id == row.project_id,
                table.deleted_at.is_(None),
                table.id != row.id,
                or_(table.id.in_(targets), table.id.in_(links)),
            )
            .order_by(table.id)
        )
        return [
            {
                "id": item.id,
                "version": pins.get(item.id, item.version),
                "kind": item.kind,
                "title": item.title,
                "identifier": item.route or item.path or item.physical_name or "",
                **(
                    {
                        "api_contract": {
                            "method": item.method,
                            "path": item.path,
                            "operation_id": item.operation_id,
                            "defined": bool(
                                item.method
                                and item.path
                                and (item.has_operation or not item.provisional)
                            ),
                        }
                    }
                    if item.kind == "api" and row.kind == "screen"
                    else {}
                ),
            }
            for item in candidates
        ]

    def _fixed_placements(
        self, db: Session, project_id: int, ids: list[int]
    ) -> dict[int, list[dict]]:
        placements: dict[int, list[dict]] = {}
        for value in db.scalars(
            select(DesignPlacement)
            .where(
                DesignPlacement.project_id == project_id,
                DesignPlacement.specification_id.in_(ids),
            )
            .order_by(DesignPlacement.view_key)
        ):
            placements.setdefault(value.specification_id, []).append(
                dict(view=value.view_key, x=value.x, y=value.y, hidden=value.hidden)
            )
        return placements

    def revisions(self, db: Session, specification_id: int):
        return db.scalars(
            select(SpecificationRevision)
            .options(
                load_only(
                    SpecificationRevision.number,
                    SpecificationRevision.change_kind,
                    SpecificationRevision.created_by,
                    SpecificationRevision.created_at,
                )
            )
            .where(SpecificationRevision.specification_id == specification_id)
            .order_by(SpecificationRevision.number.desc())
            .limit(100)
        ).all()

    def comments(
        self,
        db: Session,
        specification_id: int,
        page: int = 1,
        page_size: int | None = None,
    ):
        query = (
            select(SpecificationComment)
            .where(SpecificationComment.specification_id == specification_id)
            .order_by(SpecificationComment.created_at, SpecificationComment.id)
        )
        if page_size is not None:
            query = query.offset((page - 1) * page_size).limit(page_size)
        return db.scalars(query).all()

    def comment_count(
        self, db: Session, specification_id: int, *, roots_only: bool = False
    ) -> int:
        """投稿数の検証で指摘本文を転送しない。"""
        query = (
            select(func.count())
            .select_from(SpecificationComment)
            .where(SpecificationComment.specification_id == specification_id)
        )
        if roots_only:
            query = query.where(SpecificationComment.parent_id.is_(None))
        return db.scalar(query) or 0

    def has_unresolved_comments(self, db: Session, specification_id: int) -> bool:
        """承認可否に必要な存在だけを調べる。"""
        return (
            db.scalar(
                select(SpecificationComment.id)
                .where(
                    SpecificationComment.specification_id == specification_id,
                    SpecificationComment.is_resolved.is_(False),
                )
                .limit(1)
            )
            is not None
        )

    def comment(self, db: Session, specification_id: int, comment_id: int):
        """親設計書に所属する指摘1件だけを取得する。"""
        return db.scalar(
            select(SpecificationComment).where(
                SpecificationComment.specification_id == specification_id,
                SpecificationComment.id == comment_id,
            )
        )

    def revision_number(self, db: Session, specification_id: int, number: int):
        return db.scalar(
            select(SpecificationRevision).where(
                SpecificationRevision.specification_id == specification_id,
                SpecificationRevision.number == number,
            )
        )

    def latest_revision_numbers(
        self, db: Session, specification_ids: set[int]
    ) -> dict[int, int]:
        """ごみ箱からの復元では版だけが進むため、本文を持つ最新の版を調べる。"""
        rows = db.execute(
            select(
                SpecificationRevision.specification_id,
                func.max(SpecificationRevision.number),
            )
            .where(SpecificationRevision.specification_id.in_(specification_ids))
            .group_by(SpecificationRevision.specification_id)
        )
        return {identifier: number for identifier, number in rows}

    def target_query(self, project_id: int, kind: str):
        model, _, title, parent, parent_key = TARGETS[kind]
        query = select(
            model.id.label("id"),
            title.label("title"),
            (parent_key if parent is not None else model.id).label("container_id"),
        ).where(model.deleted_at.is_(None))
        if parent is not None:
            query = query.join(parent, parent_key == parent.id).where(
                parent.project_id == project_id, parent.deleted_at.is_(None)
            )
        else:
            query = query.where(model.project_id == project_id)
        if kind == "test_item":
            query = query.where(TestItem.is_spacer.is_(False))
        if kind == "specification":
            query = query.add_columns(Specification.kind.label("target_kind"))
        return query

    def target(self, db: Session, project_id: int, kind: str, target_id: str):
        model = TARGETS[kind][0]
        try:
            identifier = UUID(target_id) if kind == "test_item" else int(target_id)
            if isinstance(identifier, int) and not 0 < identifier <= 2147483647:
                return None
        except ValueError:
            return None
        return (
            db.execute(
                self.target_query(project_id, kind).where(model.id == identifier)
            )
            .mappings()
            .first()
        )

    def candidates(
        self,
        db: Session,
        project_id: int,
        kind: str,
        q: str,
        artifact_kind: str | None = None,
    ):
        model, _, title, _, _ = TARGETS[kind]
        query = self.target_query(project_id, kind)
        if kind == "specification" and artifact_kind:
            query = query.where(Specification.kind == artifact_kind)
        if q:
            escaped = escape_like(q)
            query = query.where(
                or_(
                    title.ilike(f"%{escaped}%", escape="\\"),
                    cast(model.id, String) == q,
                )
            )
        return db.execute(query.order_by(model.id).limit(50)).mappings().all()

    def links(self, db: Session, specification_id: int):
        return db.scalars(
            select(SpecificationLink).where(
                SpecificationLink.specification_id == specification_id
            )
        ).all()

    def related(self, db: Session, project_id: int, kind: str, target_id: str):
        column = getattr(SpecificationLink, TARGETS[kind][1])
        identifier = UUID(target_id) if kind == "test_item" else int(target_id)
        return db.scalars(
            select(Specification)
            .options(load_only(*SUMMARY_COLUMNS))
            .join(
                SpecificationLink,
                SpecificationLink.specification_id == Specification.id,
            )
            .where(
                Specification.project_id == project_id,
                Specification.deleted_at.is_(None),
                column == identifier,
            )
            .distinct()
            .order_by(Specification.id)
            .limit(100)
        ).all()
