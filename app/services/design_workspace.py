"""同一案件の設計対象を図・一覧・概要に組み立てる。"""

import re
from collections import defaultdict
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import case, delete, false, func, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH, aggregate_order_by
from sqlalchemy.orm import Session, load_only
from sqlalchemy.sql.expression import cast as sql_cast

from app.core.exceptions import BadRequestError, NotFoundError
from app.db.like import escape_like
from app.models.design_workspace import (
    DesignCollection,
    DesignImpactDecision,
    DesignMembership,
    DesignPlacement,
    ScreenEdgePlacement,
)
from app.models.project import Project
from app.models.specification import (
    Specification,
    SpecificationComment,
    SpecificationLink,
    SpecificationRevision,
)
from app.models.user import User
from app.repositories import design_workspace_queries
from app.repositories.specification import SUMMARY_COLUMNS, implementation_condition
from app.schemas.design_content import ArtifactKind, ScreenKind
from app.schemas.design_workspace import (
    CollectionInput,
    CollectionKind,
    CollectionRead,
    DesignCount,
    DesignDiagram,
    DesignEdge,
    DesignExplorerKind,
    DesignExplorerNode,
    DesignNode,
    DesignOverview,
    GroupRemovalImpact,
    MembershipUpdate,
    PlacementRead,
    PlacementUpdate,
    ScreenEdgePlacementRead,
    ScreenEdgePlacementUpdate,
)
from app.schemas.specification import SpecificationListItem
from app.services.conflict import raise_if_version_conflict
from app.services.design_mockup import MockupParser
from app.services.specification import SpecificationService

SCREEN_UNLINKED_BUTTONS = (
    '$.artboards[*].components[*] ? (@.kind == "button" && '
    "(!exists(@.event_id) || @.event_id == null))"
)


def screen_pending_count(
    unlinked_buttons: int | None, actions: list[dict] | None
) -> int:
    count = unlinked_buttons or 0
    for action in actions or []:
        steps = action.get("steps") or []
        count += not steps
        for step in steps:
            count += step.get("kind") == "api" and not step.get("specification_id")
            count += sum(
                not item.get("contract_path")
                for item in (step.get("api_use") or {}).get("items", [])
            )
    return count


def lock_project(
    db: Session, project_id: int, *, allow_references: bool = False
) -> None:
    """配置とグループ階層の変更を直列化する。"""
    if (
        db.scalar(
            select(Project.id)
            .where(Project.id == project_id)
            .with_for_update(key_share=allow_references)
        )
        is None
    ):
        raise NotFoundError("案件が見つかりません")


def diagram_view_key(group_id: UUID | None, screen_id: int | None) -> str:
    if group_id is not None and screen_id is not None:
        raise BadRequestError("機能別と画面別の図は同時に指定できません")
    return f"screen:{screen_id}" if screen_id else str(group_id) if group_id else "all"


def collection(
    db: Session, project_id: int, collection_id: UUID, kind: str
) -> DesignCollection:
    """指定した案件・種類のコレクションだけを参照する。"""
    row = db.scalar(
        select(DesignCollection).where(
            DesignCollection.id == collection_id,
            DesignCollection.project_id == project_id,
            DesignCollection.kind == kind,
        )
    )
    if row is None:
        raise NotFoundError("設計グループまたはモデルが見つかりません")
    return row


def replace_memberships(
    db: Session, project_id: int, specification_id: int, group_ids: set[UUID]
) -> None:
    """照合済みの機能グループ所属を同じトランザクションで置き換える。"""
    db.execute(
        delete(DesignMembership).where(
            DesignMembership.project_id == project_id,
            DesignMembership.specification_id == specification_id,
        )
    )
    db.add_all(
        DesignMembership(
            project_id=project_id, specification_id=specification_id, group_id=group_id
        )
        for group_id in group_ids
    )


class DesignWorkspaceService:
    """設計書の基礎データを再利用し、設計項目を複製しない。"""

    def __init__(self):
        self.specifications = SpecificationService()

    def collections(
        self, db: Session, project_id: int, kind: CollectionKind | None = None
    ):
        """案件のコレクションを返す。"""
        query = select(DesignCollection).where(
            DesignCollection.project_id == project_id
        )
        if kind is not None:
            query = query.where(DesignCollection.kind == kind)
        else:
            query = query.where(DesignCollection.kind != "screen_audience")
        return list(
            db.scalars(query.order_by(DesignCollection.name, DesignCollection.id)).all()
        )

    def save_collection(
        self,
        db: Session,
        project_id: int,
        identifier: UUID | None,
        data: CollectionInput,
        *,
        commit: bool = True,
    ) -> DesignCollection:
        """版と祖先を確認し、循環しない機能グループを保存する。"""
        lock_project(db, project_id)
        parents = {
            row.id: row.parent_id
            for row in db.execute(
                select(DesignCollection.id, DesignCollection.parent_id).where(
                    DesignCollection.project_id == project_id,
                    DesignCollection.kind == "group",
                )
            )
        }
        if data.parent_id is not None and data.parent_id not in parents:
            raise BadRequestError("親グループは同じ案件内から選択してください")
        parent = data.parent_id
        while parent is not None:
            if parent == identifier:
                raise BadRequestError("グループの親子関係が循環しています")
            parent = parents[parent]

        if identifier is None:
            count = db.scalar(
                select(func.count())
                .select_from(DesignCollection)
                .where(DesignCollection.project_id == project_id)
            )
            if (count or 0) >= 200:
                raise BadRequestError(
                    "グループ・仕様セット・DBモデル・利用者区分は案件ごとに合計200件まで登録できます"
                )
            row = DesignCollection(
                id=uuid4(), project_id=project_id, kind=data.kind, version=0
            )
            db.add(row)
        else:
            row = collection(db, project_id, identifier, data.kind)
        raise_if_version_conflict(
            current_version=row.version,
            requested_version=data.version,
            current=CollectionRead.model_validate(row).model_dump(mode="json")
            if row.version
            else {},
        )
        row.name = data.name
        row.configuration = data.configuration
        row.parent_id = data.parent_id
        row.version += 1
        if commit:
            db.commit()
        else:
            db.flush()
        return row

    def group_removal_impact(
        self, db: Session, project_id: int, group_id: UUID
    ) -> GroupRemovalImpact:
        row = collection(db, project_id, group_id, "group")
        members = db.scalar(
            select(func.count())
            .select_from(DesignMembership)
            .where(
                DesignMembership.project_id == project_id,
                DesignMembership.group_id == group_id,
            )
        )
        children = db.scalar(
            select(func.count())
            .select_from(DesignCollection)
            .where(
                DesignCollection.project_id == project_id,
                DesignCollection.parent_id == group_id,
            )
        )
        return GroupRemovalImpact(
            version=row.version, members=members or 0, children=children or 0
        )

    def remove_empty_group(
        self,
        db: Session,
        project_id: int,
        group_id: UUID,
        version: int,
        *,
        commit: bool = True,
    ) -> None:
        lock_project(db, project_id)
        impact = self.group_removal_impact(db, project_id, group_id)
        raise_if_version_conflict(
            current_version=impact.version,
            requested_version=version,
            current=impact.model_dump(),
        )
        if impact.members or impact.children:
            raise BadRequestError(
                "所属する設計と子グループを整理してから削除してください"
            )
        db.execute(
            delete(DesignPlacement).where(
                DesignPlacement.project_id == project_id,
                DesignPlacement.group_id == group_id,
            )
        )
        db.execute(
            delete(ScreenEdgePlacement).where(
                ScreenEdgePlacement.project_id == project_id,
                ScreenEdgePlacement.view_key == str(group_id),
            )
        )
        db.delete(collection(db, project_id, group_id, "group"))
        if commit:
            db.commit()
        else:
            db.flush()

    def memberships(
        self, db: Session, project_id: int, specification_id: int
    ) -> MembershipUpdate:
        rows = db.execute(
            select(Specification.version, DesignMembership.group_id)
            .outerjoin(
                DesignMembership,
                (DesignMembership.project_id == Specification.project_id)
                & (DesignMembership.specification_id == Specification.id),
            )
            .where(
                Specification.id == specification_id,
                Specification.project_id == project_id,
                Specification.deleted_at.is_(None),
            )
        ).all()
        if not rows:
            raise NotFoundError("設計書が見つかりません")
        return MembershipUpdate(
            version=rows[0].version,
            group_ids={group_id for _, group_id in rows if group_id is not None},
        )

    def save_memberships(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        data: MembershipUpdate,
        user: User,
        *,
        commit: bool = True,
    ):
        """設計書と所属を同じ版として保存する。"""
        lock_project(db, project_id)
        row = self.specifications.lock_for_change(
            db, project_id, specification_id, user
        )
        self.specifications.check_version(row, data.version)
        legal_groups = set(
            db.scalars(
                select(DesignCollection.id).where(
                    DesignCollection.project_id == project_id,
                    DesignCollection.kind == "group",
                )
            )
        )
        if not data.group_ids <= legal_groups:
            raise BadRequestError("機能グループは同じ案件内から選択してください")
        replace_memberships(db, project_id, specification_id, data.group_ids)
        if row.status in {"approved", "in_review"}:
            row.status = "draft"
        row.version += 1
        row.updated_by = user.id
        self.specifications.record_revision(db, row, user.id, content_changed=False)
        db.flush()
        self.specifications.audit(
            db, row, user.id, "memberships_updated", commit=commit
        )
        return row

    def place(
        self, db: Session, project_id: int, data: PlacementUpdate
    ) -> list[PlacementRead]:
        """既存配置を版付きで更新し、設計書や遷移を削除しない。"""
        lock_project(db, project_id)
        if data.group_id is not None:
            collection(db, project_id, data.group_id, "group")
        view_key = diagram_view_key(data.group_id, data.screen_id)
        ids = {item.specification_id for item in data.placements}
        actual = set(
            db.scalars(
                select(Specification.id).where(
                    Specification.id.in_(ids),
                    Specification.project_id == project_id,
                    Specification.deleted_at.is_(None),
                    Specification.kind.in_(
                        ["screen"] if data.screen_id else ["screen", "database"]
                    ),
                )
            )
        )
        if len(ids) != len(data.placements) or ids != actual:
            raise BadRequestError("図に配置できる設計を重複なく選択してください")
        if data.screen_id is not None:
            graph = self.diagram(
                db,
                project_id,
                "screen",
                None,
                "",
                1,
                1,
                include_references=True,
                screen_id=data.screen_id,
            )
            if not ids <= {node.id for node in graph.nodes}:
                raise BadRequestError(
                    "選択した画面の図に配置できる設計を指定してください"
                )

        rows = {
            row.specification_id: row
            for row in db.scalars(
                select(DesignPlacement).where(
                    DesignPlacement.project_id == project_id,
                    DesignPlacement.specification_id.in_(ids),
                    DesignPlacement.view_key == view_key,
                )
            )
        }
        result: list[PlacementRead] = []
        for item in data.placements:
            row = rows.get(item.specification_id)
            current = PlacementRead.model_validate(row) if row is not None else None
            raise_if_version_conflict(
                current_version=current.version if current is not None else 0,
                requested_version=item.version,
                current=current.model_dump(mode="json") if current is not None else {},
            )
            if row is None:
                row = DesignPlacement(
                    project_id=project_id,
                    specification_id=item.specification_id,
                    group_id=data.group_id,
                    view_key=view_key,
                    version=0,
                )
                db.add(row)
            row.x, row.y, row.hidden = item.x, item.y, item.hidden
            row.version += 1
            result.append(PlacementRead.model_validate(row))
        db.commit()
        return result

    def place_screen_edge(
        self,
        db: Session,
        project_id: int,
        data: ScreenEdgePlacementUpdate,
        *,
        commit: bool = True,
    ) -> ScreenEdgePlacementRead:
        """遷移の実体と図のスコープを確認し、経路だけを更新する。"""
        view_key = diagram_view_key(data.group_id, data.screen_id)
        lock_project(db, project_id)
        source = self.specifications.get(db, project_id, data.source_id, lock=True)
        transition = next(
            (
                item
                for item in source.content.get("transitions", [])
                if item["id"] == str(data.transition_id)
            ),
            None,
        )
        if source.kind != "screen" or transition is None:
            raise NotFoundError("画面遷移が見つかりません")
        target = self.specifications.get(db, project_id, transition["target_id"])
        if target.kind != "screen":
            raise NotFoundError("画面遷移が見つかりません")
        endpoint_ids = {source.id, target.id}
        if data.screen_id is not None and data.screen_id not in endpoint_ids:
            raise BadRequestError("この画面の図に含まれる遷移を指定してください")
        if data.group_id is not None:
            collection(db, project_id, data.group_id, "group")
            if not db.scalar(
                select(DesignMembership.specification_id)
                .where(
                    DesignMembership.project_id == project_id,
                    DesignMembership.group_id == data.group_id,
                    DesignMembership.specification_id.in_(endpoint_ids),
                )
                .limit(1)
            ):
                raise BadRequestError("この機能の図に含まれる遷移を指定してください")
        key = (project_id, view_key, source.id, data.transition_id)
        row = db.get(ScreenEdgePlacement, key)
        current = ScreenEdgePlacementRead.model_validate(row) if row else None
        raise_if_version_conflict(
            current_version=current.version if current else 0,
            requested_version=data.version,
            current=current.model_dump(mode="json") if current else {},
        )
        if row is None:
            row = ScreenEdgePlacement(
                project_id=project_id,
                view_key=view_key,
                source_id=source.id,
                transition_id=data.transition_id,
                version=0,
            )
            db.add(row)
        row.route = data.route.model_dump(mode="json") if data.route else None
        row.version += 1
        result = ScreenEdgePlacementRead.model_validate(row)
        if commit:
            db.commit()
        return result

    def overview(
        self, db: Session, project_id: int, can_read_requirements: bool
    ) -> DesignOverview:
        """本文を取得せず、設計状況と次の作業を返す。"""
        active = (
            Specification.project_id == project_id,
            Specification.deleted_at.is_(None),
        )
        records = db.execute(
            select(Specification.kind, Specification.status, func.count())
            .where(*active)
            .group_by(Specification.kind, Specification.status)
        )
        counts = [
            DesignCount(kind=cast(ArtifactKind, kind), status=status, count=count)
            for kind, status, count in records
        ]
        state = case(
            (implementation_condition("planned"), "planned"),
            else_=func.coalesce(Specification.implementation_status, "unset"),
        )
        implementation = db.execute(
            select(Specification.kind, state, func.count())
            .where(*active)
            .group_by(Specification.kind, state)
        )
        needed = self.specifications.list(db, project_id, None, "", 1, 8, "needed")
        recent = self.specifications.list(db, project_id, None, "", 1, 8).items
        pending = db.scalars(
            select(Specification)
            .options(load_only(*SUMMARY_COLUMNS))
            .where(
                *active,
                # 廃止した設計は、対応が必要な作業に含めない。
                implementation_condition("active"),
                Specification.status.in_(["in_review", "changes_requested"]),
            )
            .order_by(Specification.updated_at.desc())
            .limit(15)
        )
        attention = (
            select(Specification)
            .options(load_only(*SUMMARY_COLUMNS))
            .where(*active, implementation_condition("active"))
            .order_by(Specification.updated_at.desc(), Specification.id.desc())
            .limit(8)
        )
        open_comments = (
            select(SpecificationComment.id)
            .where(
                SpecificationComment.specification_id == Specification.id,
                SpecificationComment.is_resolved.is_(False),
            )
            .exists()
        )
        unresolved = db.scalars(attention.where(open_comments)).all()
        screen_attention = attention.where(Specification.kind == "screen")
        undefined = db.scalars(
            screen_attention.where(
                func.jsonb_path_exists(
                    Specification.content,
                    sql_cast(SCREEN_UNLINKED_BUTTONS, JSONPATH),
                )
            )
        ).all()
        unmapped = db.scalars(
            screen_attention.where(
                func.jsonb_path_exists(
                    Specification.content,
                    sql_cast(
                        "$.actions[*].steps[*].api_use.items[*] ? "
                        '(!exists(@.contract_path) || @.contract_path == "")',
                        JSONPATH,
                    ),
                )
            )
        ).all()
        decisions = select(DesignImpactDecision.key).where(
            DesignImpactDecision.project_id == project_id,
            DesignImpactDecision.specification_id == Specification.id,
            DesignImpactDecision.source_version == Specification.version,
        )
        prior_content = (
            select(SpecificationRevision.id)
            .where(
                SpecificationRevision.specification_id == Specification.id,
                SpecificationRevision.number < Specification.version,
                SpecificationRevision.snapshot["content"] != Specification.content,
            )
            .exists()
        )
        links = select(SpecificationLink.id).where(
            or_(
                SpecificationLink.specification_id == Specification.id,
                SpecificationLink.related_specification_id == Specification.id,
            )
        )
        if not can_read_requirements:
            links = links.where(SpecificationLink.requirement_id.is_(None))
        impact = db.scalars(
            attention.where(
                or_(
                    decisions.where(
                        DesignImpactDecision.status == "needs_action"
                    ).exists(),
                    ~decisions.exists()
                    & prior_content
                    & or_(
                        links.exists(),
                        Specification.content["mappings"][0]["target_id"]
                        .as_integer()
                        .is_not(None),
                    ),
                )
            )
        ).all()
        group_counts: dict[str, dict[str, int]] = defaultdict(dict)
        for group_id, kind, count in db.execute(
            select(DesignMembership.group_id, Specification.kind, func.count())
            .join(
                Specification,
                Specification.id == DesignMembership.specification_id,
            )
            .where(*active, DesignMembership.project_id == project_id)
            .group_by(DesignMembership.group_id, Specification.kind)
        ):
            group_counts[str(group_id)][kind] = count
        linked = 0
        if can_read_requirements:
            linked = (
                db.scalar(
                    select(
                        func.count(func.distinct(SpecificationLink.specification_id))
                    )
                    .join(
                        Specification,
                        Specification.id == SpecificationLink.specification_id,
                    )
                    .where(*active, SpecificationLink.requirement_id.is_not(None))
                )
                or 0
            )

        return DesignOverview(
            counts=counts,
            implementation_counts=[
                DesignCount(kind=cast(ArtifactKind, kind), status=status, count=count)
                for kind, status, count in implementation
            ],
            implementation_needed=needed.items,
            recent=recent,
            pending=[SpecificationListItem.model_validate(row) for row in pending],
            unresolved_reviews=[
                SpecificationListItem.model_validate(row) for row in unresolved
            ],
            impact_candidates=[
                SpecificationListItem.model_validate(row) for row in impact
            ],
            undefined_operations=[
                SpecificationListItem.model_validate(row) for row in undefined
            ],
            unmapped_requirements=[
                SpecificationListItem.model_validate(row) for row in unmapped
            ],
            groups=[
                CollectionRead.model_validate(group)
                for group in self.collections(db, project_id, "group")
            ],
            group_counts=group_counts,
            linked_requirements=linked,
        )

    def explorer_nodes(
        self,
        db: Session,
        project_id: int,
        kind: DesignExplorerKind,
        *,
        group_id: UUID | None,
        collection_id: UUID | None,
        unclassified: bool,
        namespace: str,
    ) -> list[DesignExplorerNode]:
        """認可済み案件の分類ツリーを、一覧ページと独立して投影する。"""
        is_api = kind == "api"
        if unclassified and group_id is not None:
            raise BadRequestError("未分類はグループ未指定時に指定してください")
        if namespace and is_api:
            raise BadRequestError("スキーマはDB設計に指定してください")
        group_membership = select(DesignMembership.group_id).where(
            DesignMembership.project_id == project_id,
            DesignMembership.specification_id == Specification.id,
        )
        set_key = Specification.content["collection_id"].as_string()
        subtype = Specification.content["method" if is_api else "namespace"].as_string()
        projection = select(
            Specification.id,
            Specification.title,
            Specification.content["path" if is_api else "physical_name"]
            .as_string()
            .label("identifier"),
            subtype.label("subtype"),
            set_key.label("collection_id"),
            Specification.content["operation"]["tags"].label("tags"),
        ).where(
            Specification.project_id == project_id,
            Specification.kind == kind,
            Specification.deleted_at.is_(None),
        )
        if collection_id is not None:
            collection(
                db, project_id, collection_id, "api_set" if is_api else "db_model"
            )
            projection = projection.where(set_key == str(collection_id))
        if group_id is not None:
            collection(db, project_id, group_id, "group")
            projection = projection.where(
                group_membership.where(DesignMembership.group_id == group_id).exists()
            )
        if unclassified:
            projection = projection.where(~group_membership.exists())
        if namespace:
            projection = projection.where(subtype == namespace)

        scope = projection.subquery()
        # 所属の数だけタグなどを重複して読まないよう、所属はIDの配列で受け取る。
        groups = (
            select(
                func.array_agg(
                    aggregate_order_by(
                        DesignMembership.group_id, DesignMembership.group_id
                    )
                )
            )
            .where(
                DesignMembership.project_id == project_id,
                DesignMembership.specification_id == scope.c.id,
            )
            .scalar_subquery()
        )
        rows = db.execute(select(scope, groups.label("groups")).order_by(scope.c.id))
        return [
            DesignExplorerNode(
                id=row.id,
                kind=kind,
                title=row.title,
                identifier=row.identifier or "",
                subtype=row.subtype or "",
                collection_id=row.collection_id,
                group_ids=row.groups or [],
                tags=[tag for tag in (row.tags or []) if isinstance(tag, str)],
            )
            for row in rows
        ]

    def diagram(
        self,
        db: Session,
        project_id: int,
        kind: ArtifactKind,
        group_id: UUID | None,
        q: str,
        page: int,
        page_size: int,
        *,
        collection_id: UUID | None = None,
        include_references: bool = False,
        namespace: str = "",
        state: str | None = None,
        implementation: str | None = None,
        screen_id: int | None = None,
        screen_kind: ScreenKind | None = None,
        thumbnails: bool = False,
        dictionary_columns: bool = False,
        unclassified: bool = False,
    ) -> DesignDiagram:
        """設計書から画面遷移・外部キーを投影し、配置と統合する。"""
        if dictionary_columns and (
            kind != "database" or include_references or page_size > 20
        ):
            raise BadRequestError(
                "横断辞書はDB設計を20テーブル以下のページで取得してください"
            )
        if unclassified and (group_id is not None or kind == "screen"):
            raise BadRequestError(
                "未分類はグループ未指定のAPI・DB設計に指定してください"
            )
        view_key = diagram_view_key(group_id, screen_id)
        if screen_id is not None and kind != "screen":
            raise BadRequestError("画面別の図には画面設計を指定してください")
        if group_id is not None:
            collection(db, project_id, group_id, "group")
        if collection_id is not None:
            if kind == "screen":
                raise BadRequestError("画面には仕様セット・DBモデルを指定できません")
            collection(
                db,
                project_id,
                collection_id,
                "api_set" if kind == "api" else "db_model",
            )
        projection, summarize_screens = _diagram_projection(
            kind, project_id, group_id, screen_id, thumbnails
        )
        total, rows, include_references = _diagram_page(
            include_references,
            projection,
            screen_id,
            screen_kind,
            kind,
            group_id,
            project_id,
            unclassified,
            collection_id,
            namespace,
            state,
            implementation,
            q,
            db,
            page,
            page_size,
        )
        primary_ids, references, has_more = self._diagram_references(
            rows, include_references, kind, db, projection
        )
        ids = primary_ids | set(references)
        memberships, placements, routes = _diagram_positions(
            db, project_id, ids, view_key, kind
        )
        column_names = (
            {
                row["id"]: {
                    column["id"]: column["physical_name"] or column["name"]
                    for column in row["columns"] or []
                }
                for row in rows
            }
            if kind == "database"
            else {}
        )
        nodes: list[DesignNode] = []
        edges: list[DesignEdge] = []
        for row in rows:
            source = row["id"]
            self._append_diagram_node(
                kind,
                row,
                dictionary_columns,
                nodes,
                memberships,
                source,
                placements,
                summarize_screens,
                thumbnails,
            )
            if kind == "api":
                continue
            for item in self._diagram_relations(row, kind):
                target_id = item.get("target_id")
                if target_id in ids and (
                    source in primary_ids or target_id in primary_ids
                ):
                    logical = "cardinality" in item
                    edges.append(
                        DesignEdge(
                            id=item["id"],
                            source_id=source,
                            target_id=target_id,
                            name=item["name"] or item.get("cardinality") or "",
                            kind="logical"
                            if logical
                            else "transition"
                            if kind == "screen"
                            else "foreign_key",
                            condition=item.get("condition", ""),
                            mode=item.get("mode") if kind == "screen" else None,
                            common=kind == "screen" and row["subtype"] == "layout",
                            event_pending=kind == "screen" and not item.get("event_id"),
                            source_columns=self._relation_column_names(
                                item, "column_ids", column_names.get(source, {})
                            ),
                            target_columns=self._relation_column_names(
                                item,
                                "target_column_ids",
                                column_names.get(target_id, {}),
                            ),
                            route_placement=routes.get((source, UUID(str(item["id"]))))
                            if kind == "screen"
                            else None,
                        )
                    )
        return DesignDiagram(
            kind=kind,
            nodes=nodes,
            edges=edges,
            total=total,
            reference_ids=references,
            has_more_references=has_more,
        )

    @staticmethod
    def _diagram_relations(row, kind: ArtifactKind):
        for item in row["transitions"] or []:
            if kind == "screen" or item["kind"] == "foreign_key":
                yield item
        yield from row["relationships"] or []

    @staticmethod
    def _relation_column_names(item: dict, field: str, names: dict) -> list[str]:
        return [names.get(column_id, "—") for column_id in item.get(field, [])]

    @staticmethod
    def _column_label(item: dict) -> str:
        name = item["physical_name"] or item["name"]
        nullability = "" if item["nullable"] else " · NOT NULL"
        return f"{name}  {item['data_type']}{nullability}"

    def _diagram_references(self, rows, include_references, kind, db, projection):
        """表示対象の参照元と参照先を上限まで追加する。"""
        primary_ids = {row["id"] for row in rows}
        references: list[int] = []
        has_more = False
        if include_references and primary_ids and kind != "api":
            outgoing = {
                item["target_id"]
                for row in rows
                for item in self._diagram_relations(row, kind)
                if item.get("target_id") is not None
            }
            content = Specification.content
            keys = (
                ("transitions",)
                if kind == "screen"
                else ("constraints", "relationships")
            )
            inbound = [
                content[key].contains([{"target_id": identifier}])
                for key in keys
                for identifier in sorted(primary_ids)
            ]
            # 一度に描画する参照を制限し、続きの有無を返す。
            limit = 200
            neighbours = (
                design_workspace_queries.neighbours(
                    db, projection, primary_ids, outgoing, inbound, limit
                )
                .mappings()
                .all()
            )
            has_more = len(neighbours) > limit
            for neighbour in neighbours[:limit]:
                references.append(neighbour["id"])
                rows.append(neighbour)
        return primary_ids, references, has_more

    def _append_diagram_node(
        self,
        kind,
        row,
        dictionary_columns,
        nodes,
        memberships,
        source,
        placements,
        summarize_screens,
        thumbnails,
    ):
        """表示用の列とノードを作る。"""
        column_keys: dict[str, list[str]] = defaultdict(list)
        if kind == "database":
            for constraint in row["transitions"] or []:
                code = {"primary_key": "PK", "foreign_key": "FK"}.get(
                    constraint.get("kind")
                )
                if code:
                    for column_id in constraint.get("column_ids", []):
                        if code not in column_keys[column_id]:
                            column_keys[column_id].append(code)
        dictionary = None
        if dictionary_columns:
            ids_by_kind = {
                "primary_key": set(),
                "foreign_key": set(),
                "not_null": set(),
            }
            for definition in row["transitions"] or []:
                ids_for_kind = ids_by_kind.get(definition["kind"])
                if ids_for_kind is not None:
                    ids_for_kind.update(definition.get("column_ids", []))
            dictionary = {
                "columns": row["columns"] or [],
                "primary_keys": sorted(ids_by_kind["primary_key"]),
                "foreign_keys": sorted(ids_by_kind["foreign_key"]),
                "not_null": sorted(ids_by_kind["not_null"]),
            }
        nodes.append(
            DesignNode.model_validate(
                {
                    **row,
                    "identifier": row["identifier"] or "",
                    "dictionary_columns": dictionary,
                    "subtype": row["subtype"] or "",
                    "group_ids": memberships[source],
                    "placement": placements.get(source),
                    "pending_count": screen_pending_count(
                        row["unlinked_buttons"], row["actions"]
                    )
                    if summarize_screens
                    else 0,
                    "column_count": len(row["columns"] or [])
                    if kind == "database"
                    else None,
                    "foreign_key_count": sum(
                        item.get("kind") == "foreign_key"
                        for item in (row["transitions"] or [])
                    )
                    if kind == "database"
                    else None,
                    "logical_relation_count": len(row["relationships"] or [])
                    if kind == "database"
                    else None,
                    "field_labels": [
                        " · ".join(
                            [
                                self._column_label(item),
                                *column_keys.get(item["id"], []),
                            ]
                        )
                        for item in (row["columns"] or [])[:8]
                    ],
                    "tags": [
                        tag for tag in (row["tags"] or []) if isinstance(tag, str)
                    ][:20],
                    "thumbnail": _screen_thumbnail(row)
                    if kind == "screen" and thumbnails
                    else [],
                    "thumbnail_html": kind == "screen"
                    and thumbnails
                    and (row["thumbnail_ref"] or {}).get("kind") == "html",
                    "thumbnail_image_id": row["thumbnail_ref"]["target_id"]
                    if kind == "screen"
                    and thumbnails
                    and (row["thumbnail_ref"] or {}).get("kind") == "image"
                    else None,
                }
            )
        )


# 縮小図の枠は横100・縦60。長い画面を潰さず、上端からこの比率の範囲だけを写す。
THUMBNAIL_RATIO = 0.6
THUMBNAIL_LAYERS = 80


def _screen_thumbnail(row) -> list[dict]:
    """代表ワイヤーフレームの上部を縮約する。HTMLは対応するワイヤーを優先する。"""
    boards = row["thumbnail_boards"] or []
    reference = row["thumbnail_ref"] or {}
    if reference.get("kind") == "html":
        state = row["thumbnail_state"]
        same = [board for board in boards if board.get("state_id") == state]
        board = next(
            (item for item in same if item.get("name") == row["thumbnail_name"]),
            same[0] if same else None,
        )
        layers = _board_thumbnail(board) if board else []
        return layers or _markup_thumbnail(row["thumbnail_markup"] or "")
    if reference:
        boards = [
            board
            for board in boards
            if reference.get("kind") == "wireframe"
            and board.get("id") == reference.get("target_id")
        ]
    return _board_thumbnail(boards[0]) if boards else []


def _markup_thumbnail(markup: str) -> list[dict]:
    """対応するワイヤーがないHTMLを、主な要素の並びとして示す。"""
    parser = MockupParser()
    parser.feed(markup)
    parser.close()
    tags = re.findall(
        r"<(h[1-6]|header|nav|p|img|table|button|input|select|textarea)\b",
        "".join(parser.output),
    )[:7]
    return [
        dict(
            x=0.08,
            y=0.07 + index * 0.13,
            width=0.5 if tag in {"h1", "h2", "button"} else 0.84,
            height=0.08,
            kind="heading" if tag.startswith("h") else tag,
        )
        for index, tag in enumerate(tags)
    ]


def _board_thumbnail(board: dict) -> list[dict]:
    """自由配置の入れ子は親の位置を足す。自動配置の子は位置が決まらないため省く。"""
    frame_width = board.get("width", 1024)
    frame_height = frame_width * THUMBNAIL_RATIO
    children: dict[str | None, list[dict]] = {}
    for item in board.get("components", []):
        if not item.get("hidden"):
            children.setdefault(item.get("parent_id"), []).append(item)
    result = []

    def place(parent: str | None, left: float, top: float, free: bool) -> None:
        for index, item in enumerate(children.get(parent, [])):
            if len(result) >= THUMBNAIL_LAYERS:
                return
            x = left + (item.get("x", 0) if free else 10)
            y = top + (item.get("y", 0) if free else 10 + index * 60)
            if x >= frame_width or y >= frame_height:
                continue
            result.append(
                dict(
                    x=round(x / frame_width, 3),
                    y=round(y / frame_height, 3),
                    width=round(
                        min(item.get("width", 160), frame_width - x) / frame_width, 3
                    ),
                    height=round(
                        min(item.get("height", 40), frame_height - y) / frame_height, 3
                    ),
                    kind=item.get("kind", "text"),
                )
            )
            if item.get("id") and item.get("layout", "free") == "free":
                place(item["id"], x, y, True)

    place(None, 0, 0, board.get("layout", "free") == "free")
    return result


def _diagram_projection(kind, project_id, group_id, screen_id, thumbnails):
    """図の種類に必要な列を選ぶ。"""
    projection = select(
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
        Specification.content["collection_id"].as_string().label("collection_id"),
        Specification.content[
            {"screen": "route", "api": "path", "database": "physical_name"}[kind]
        ]
        .as_string()
        .label("identifier"),
        Specification.content[
            {"screen": "screen_kind", "api": "method", "database": "namespace"}[kind]
        ]
        .as_string()
        .label("subtype"),
        Specification.content["transitions"].label("transitions")
        if kind == "screen"
        else Specification.content["constraints"].label("transitions"),
        Specification.content["relationships"].label("relationships"),
        Specification.content["columns"].label("columns"),
        Specification.content["operation"]["tags"].label("tags"),
    ).where(
        Specification.project_id == project_id,
        Specification.deleted_at.is_(None),
        Specification.kind == kind,
    )
    summarize_screens = kind == "screen" and group_id is None and screen_id is None
    if summarize_screens:
        projection = projection.add_columns(
            Specification.content["actions"].label("actions"),
            func.jsonb_array_length(
                func.jsonb_path_query_array(
                    Specification.content,
                    sql_cast(SCREEN_UNLINKED_BUTTONS, JSONPATH),
                )
            ).label("unlinked_buttons"),
        )
    if kind == "screen" and thumbnails:
        reference = Specification.content["representative_preview"]
        mockup = func.jsonb_path_query_first(
            Specification.content,
            sql_cast("$.mockups[*] ? (@.id == $target)", JSONPATH),
            func.jsonb_build_object("target", reference["target_id"]),
        )
        projection = projection.add_columns(
            Specification.content["artboards"].label("thumbnail_boards"),
            reference.label("thumbnail_ref"),
            func.jsonb_extract_path_text(mockup, "state_id").label("thumbnail_state"),
            func.jsonb_extract_path_text(mockup, "name").label("thumbnail_name"),
            case(
                (
                    reference["kind"].as_string() == "html",
                    # 埋め込み画像だけで上限を使い切らないよう、中身を除いてから切る。
                    func.left(
                        func.regexp_replace(
                            func.jsonb_extract_path_text(mockup, "html"),
                            'src="data:[^"]*"',
                            "",
                            "g",
                        ),
                        2048,
                    ),
                )
            ).label("thumbnail_markup"),
        )
    return projection, summarize_screens


def _diagram_page(
    include_references,
    projection,
    screen_id,
    screen_kind,
    kind,
    group_id,
    project_id,
    unclassified,
    collection_id,
    namespace,
    state,
    implementation,
    q,
    db,
    page,
    page_size,
):
    """指定範囲を検索して総数と表示行を取得する。"""
    requested = projection
    if screen_id is not None:
        requested = requested.where(Specification.id == screen_id)
        include_references = True
    if screen_kind is not None:
        if kind != "screen":
            raise BadRequestError("画面種別は画面設計に指定してください")
        requested = requested.where(
            Specification.content["screen_kind"].as_string() == screen_kind
        )
    if group_id is not None:
        requested = requested.where(
            Specification.id.in_(
                select(DesignMembership.specification_id).where(
                    DesignMembership.project_id == project_id,
                    DesignMembership.group_id == group_id,
                )
            )
        )
    if unclassified:
        requested = requested.where(
            ~select(DesignMembership.specification_id)
            .where(
                DesignMembership.project_id == project_id,
                DesignMembership.specification_id == Specification.id,
            )
            .exists()
        )
    if collection_id is not None:
        requested = requested.where(
            Specification.content["collection_id"].as_string() == str(collection_id)
        )
    if namespace:
        if kind != "database":
            raise BadRequestError("スキーマはDB設計に指定してください")
        requested = requested.where(
            Specification.content["namespace"].as_string() == namespace
        )
    if state is not None:
        requested = requested.where(Specification.status == state)
    if implementation is not None:
        requested = requested.where(implementation_condition(implementation))
    if q:
        escaped = escape_like(q)
        pattern = f"%{escaped}%"
        code_prefix = {"api": "API", "screen": "SCR", "database": "DB"}[kind]
        code = re.fullmatch(rf"{code_prefix}-([0-9]{{1,10}})", q.strip(), re.IGNORECASE)
        identifier = projection.selected_columns["identifier"].element
        subtype = projection.selected_columns["subtype"].element
        requested = requested.where(
            or_(
                Specification.title.ilike(pattern, escape="\\"),
                Specification.summary.ilike(pattern, escape="\\"),
                identifier.ilike(pattern, escape="\\"),
                func.concat_ws(" ", subtype, identifier).ilike(pattern, escape="\\"),
                Specification.id == int(code.group(1))
                if code and int(code.group(1)) <= 2_147_483_647
                else false(),
            )
        )
    total = design_workspace_queries.count_rows(db, requested) or 0
    rows = list(
        design_workspace_queries.page(db, requested, page, page_size).mappings().all()
    )
    return total, rows, include_references


def _diagram_positions(db, project_id, ids, view_key, kind):
    """所属と配置を取得する。"""
    memberships: dict[int, list[UUID]] = defaultdict(list)
    for spec_id, member_group in design_workspace_queries.memberships(
        db, project_id, ids
    ):
        memberships[spec_id].append(member_group)
    placements = {
        row.specification_id: PlacementRead.model_validate(row)
        for row in design_workspace_queries.placements(db, project_id, ids, view_key)
    }
    routes = {}
    if kind == "screen" and ids:
        routes = {
            (
                row.source_id,
                row.transition_id,
            ): ScreenEdgePlacementRead.model_validate(row)
            for row in design_workspace_queries.routes(db, project_id, view_key, ids)
        }
    return memberships, placements, routes
