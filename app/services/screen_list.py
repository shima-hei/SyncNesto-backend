"""画面一覧を関連付きで取得し、複数行を一つのトランザクションで保存する。"""

import re
from collections import defaultdict
from uuid import UUID

from sqlalchemy import cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.models.design_workspace import (
    DesignCollection,
    DesignMembership,
    ScreenListEditReceipt,
)
from app.models.project import Project, ProjectMember
from app.models.requirement import Requirement, RequirementDocument
from app.models.specification import Specification, SpecificationLink
from app.models.tenant import TenantMember
from app.models.user import User
from app.repositories.specification import TARGETS, implementation_condition
from app.schemas.design_workspace import CollectionInput, CollectionRead
from app.schemas.screen_list import (
    ScreenListBatch,
    ScreenListDraft,
    ScreenListDuplicate,
    ScreenListEdit,
    ScreenListGroup,
    ScreenListGroupCreate,
    ScreenListImport,
    ScreenListImportResult,
    ScreenListMember,
    ScreenListQuery,
    ScreenListRead,
    ScreenListReference,
    ScreenListRow,
    ScreenListSaved,
)
from app.schemas.specification import (
    ScreenSpecification,
    SpecificationCreate,
    SpecificationUpdate,
)
from app.services.artifact_release_snapshot import digest
from app.services.design_workspace import (
    SCREEN_UNLINKED_BUTTONS,
    DesignWorkspaceService,
    collection,
    lock_project,
    replace_memberships,
    screen_pending_count,
)
from app.services.screen_duplicate import clone_screen_content
from app.services.specification import SpecificationService
from app.services.storage import StorageService


class ScreenListService:
    def __init__(self):
        self.specifications = SpecificationService()
        self.workspace = DesignWorkspaceService()

    @staticmethod
    def members(db: Session, project_id: int) -> list[ScreenListMember]:
        rows = ScreenListService.member_query(db, project_id).all()
        storage = StorageService().for_session(db)
        return [
            ScreenListMember(
                id=row.id,
                name=row.name,
                avatar_url=storage.generate_presigned_url(row.avatar_key)
                if row.avatar_key != settings.default_avatar_key
                else None,
            )
            for row in rows
        ]

    @staticmethod
    def member_query(db: Session, project_id: int, user_ids: set[int] | None = None):
        query = (
            select(
                User.id,
                User.avatar_key,
                func.coalesce(TenantMember.display_name, User.name).label("name"),
            )
            .join(ProjectMember, ProjectMember.user_id == User.id)
            .join(Project, Project.id == ProjectMember.project_id)
            .join(
                TenantMember,
                (TenantMember.user_id == User.id)
                & (TenantMember.tenant_id == Project.tenant_id),
            )
            .where(
                Project.id == project_id,
                ProjectMember.deleted_at.is_(None),
                TenantMember.status == "active",
                User.user_type == "internal",
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(TenantMember.display_name, User.name, User.id)
        )
        if user_ids is not None:
            query = query.where(User.id.in_(user_ids))
        return db.execute(query)

    @staticmethod
    def groups(db: Session, project_id: int, ids: list[int]):
        grouped: dict[int, list[ScreenListGroup]] = defaultdict(list)
        for row in db.execute(
            select(
                DesignMembership.specification_id,
                DesignCollection.id,
                DesignCollection.name,
            )
            .join(
                DesignCollection,
                (DesignCollection.id == DesignMembership.group_id)
                & (DesignCollection.project_id == DesignMembership.project_id),
            )
            .where(
                DesignMembership.project_id == project_id,
                DesignMembership.specification_id.in_(ids),
            )
            .order_by(DesignCollection.name, DesignCollection.id)
        ):
            grouped[row.specification_id].append(
                ScreenListGroup(id=row.id, name=row.name)
            )
        return grouped

    @staticmethod
    def requirements(db: Session, project_id: int, ids: list[int]):
        references: dict[int, list[ScreenListReference]] = defaultdict(list)
        for row in db.execute(
            select(
                SpecificationLink.specification_id,
                Requirement.id,
                Requirement.title,
                Requirement.requirement_code,
                Requirement.document_id,
            )
            .join(Requirement, Requirement.id == SpecificationLink.requirement_id)
            .join(
                RequirementDocument, RequirementDocument.id == Requirement.document_id
            )
            .where(
                SpecificationLink.specification_id.in_(ids),
                RequirementDocument.project_id == project_id,
                RequirementDocument.deleted_at.is_(None),
                Requirement.deleted_at.is_(None),
            )
            .order_by(Requirement.requirement_code, Requirement.id)
        ):
            references[row.specification_id].append(
                ScreenListReference(
                    id=row.id,
                    title=row.title,
                    code=row.requirement_code,
                    container_id=row.document_id,
                )
            )
        return references

    @staticmethod
    def api_references(db: Session, project_id: int, rows):
        """明示リンクと画面イベント・項目のAPI参照を重複なしで返す。"""
        ids = [row.id for row in rows]
        related: dict[int, set[int]] = defaultdict(set)
        source, target = (
            SpecificationLink.specification_id,
            SpecificationLink.related_specification_id,
        )
        for link in db.execute(
            select(source, target).where(
                target.is_not(None), or_(source.in_(ids), target.in_(ids))
            )
        ):
            if link.specification_id in ids:
                related[link.specification_id].add(link.related_specification_id)
            if link.related_specification_id in ids:
                related[link.related_specification_id].add(link.specification_id)
        for row in rows:
            related[row.id].update(row.option_apis or [])
            related[row.id].update(item["target_id"] for item in row.mappings or [])
            related[row.id].update(
                step["specification_id"]
                for action in row.actions or []
                for step in action.get("steps", [])
                if step.get("kind") == "api"
                and step.get("specification_id") is not None
            )
        referenced = set().union(*related.values()) if related else set()
        if not referenced:
            return {}
        summaries = {
            row.id: ScreenListReference(
                id=row.id,
                title=row.title,
                code=f"API-{row.id:04d}",
                provisional=bool(row.provisional),
                method=row.method,
                path=row.path or None,
            )
            for row in db.execute(
                select(
                    Specification.id,
                    Specification.title,
                    Specification.content["provisional"]
                    .as_boolean()
                    .label("provisional"),
                    Specification.content["method"].as_string().label("method"),
                    Specification.content["path"].as_string().label("path"),
                ).where(
                    Specification.project_id == project_id,
                    Specification.deleted_at.is_(None),
                    Specification.kind == "api",
                    Specification.id.in_(referenced),
                )
            )
        }
        return {
            screen_id: [summaries[key] for key in sorted(keys) if key in summaries]
            for screen_id, keys in related.items()
        }

    def listing(
        self,
        db: Session,
        project_id: int,
        filters: ScreenListQuery,
        actor: User,
        *,
        screen_ids: list[int] | None = None,
    ) -> ScreenListRead:
        spec = Specification
        route = func.coalesce(spec.content["route"].as_string(), "")
        subtype = func.coalesce(spec.content["screen_kind"].as_string(), "other")
        name = func.coalesce(TenantMember.display_name, User.name)
        query = (
            select(
                spec.id,
                spec.title,
                spec.status,
                spec.implementation_status,
                spec.implemented_version,
                spec.change_count,
                spec.version,
                spec.updated_at,
                route.label("route"),
                subtype.label("screen_kind"),
                spec.assignee_id,
                name.label("assignee_name"),
                spec.content["actions"].label("actions"),
                spec.content["mappings"].label("mappings"),
                func.jsonb_path_query_array(
                    spec.content,
                    cast("$.fields[*].options_api_id ? (@ != null)", JSONPATH),
                ).label("option_apis"),
                func.coalesce(func.jsonb_array_length(spec.content["fields"]), 0).label(
                    "field_count"
                ),
                func.jsonb_array_length(
                    func.jsonb_path_query_array(
                        spec.content, cast(SCREEN_UNLINKED_BUTTONS, JSONPATH)
                    )
                ).label("unlinked_buttons"),
            )
            .join(Project, Project.id == spec.project_id)
            .outerjoin(User, User.id == spec.assignee_id)
            .outerjoin(
                TenantMember,
                (TenantMember.user_id == spec.assignee_id)
                & (TenantMember.tenant_id == Project.tenant_id),
            )
            .where(
                spec.project_id == project_id,
                spec.kind == "screen",
                spec.deleted_at.is_(None),
            )
        )
        if screen_ids is not None:
            query = query.where(spec.id.in_(screen_ids))
        for group_id in dict.fromkeys((filters.group_id, filters.filter_group_id)):
            if group_id is None:
                continue
            collection(db, project_id, group_id, "group")
            query = query.where(
                exists().where(
                    DesignMembership.project_id == project_id,
                    DesignMembership.specification_id == spec.id,
                    DesignMembership.group_id == group_id,
                )
            )
        if filters.unclassified:
            query = query.where(
                subtype != "layout",
                ~exists().where(
                    DesignMembership.project_id == project_id,
                    DesignMembership.specification_id == spec.id,
                ),
            )
        if filters.q:
            term = filters.q.strip()
            code = re.fullmatch(r"(?:SCR-)?(\d{1,10})", term, re.IGNORECASE)
            screen_id = int(code[1]) if code else 0
            matches = [
                spec.title.icontains(term, autoescape=True),
                route.icontains(term, autoescape=True),
            ]
            if 0 < screen_id <= 2_147_483_647:
                matches.append(spec.id == screen_id)
            query = query.where(or_(*matches))
        if filters.status is not None:
            query = query.where(spec.status == filters.status)
        if filters.implementation is not None:
            query = query.where(implementation_condition(filters.implementation))
        if filters.screen_kind is not None:
            query = query.where(subtype == filters.screen_kind)
        if filters.assignee_id is not None:
            query = query.where(spec.assignee_id == (filters.assignee_id or None))
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        sort = {
            "id": spec.id,
            "title": func.lower(spec.title),
            "status": spec.status,
            "implementation_status": spec.implementation_status,
            "route": route,
            "screen_kind": subtype,
            "assignee": name,
            "updated_at": spec.updated_at,
        }[filters.sort]
        ordered = sort.asc() if filters.direction == "asc" else sort.desc()
        rows = db.execute(
            query.order_by(ordered.nulls_last(), spec.id)
            .offset((filters.page - 1) * filters.page_size)
            .limit(filters.page_size)
        ).all()
        if not rows:
            return ScreenListRead(
                items=[], total=total, page=filters.page, page_size=filters.page_size
            )
        ids = [row.id for row in rows]
        groups = self.groups(db, project_id, ids)
        apis = self.api_references(db, project_id, rows)
        requirements_available = self.specifications.can_read_target(
            db, actor, project_id, "requirement"
        )
        requirements = (
            self.requirements(db, project_id, ids) if requirements_available else {}
        )
        owner_ids = {row.assignee_id for row in rows if row.assignee_id is not None}
        avatars = {}
        if owner_ids:
            owners = self.member_query(db, project_id, owner_ids).all()
            storage = StorageService().for_session(db)
            avatars = {
                owner.id: storage.generate_presigned_url(owner.avatar_key)
                for owner in owners
                if owner.id in owner_ids
                and owner.avatar_key != settings.default_avatar_key
            }
        return ScreenListRead(
            items=[
                ScreenListRow.model_validate(
                    dict(
                        id=row.id,
                        title=row.title,
                        status=row.status,
                        implementation_status=row.implementation_status,
                        implemented_version=row.implemented_version,
                        change_count=row.change_count,
                        version=row.version,
                        updated_at=row.updated_at,
                        route=row.route,
                        screen_kind=row.screen_kind,
                        field_count=row.field_count,
                        pending_count=screen_pending_count(
                            row.unlinked_buttons, row.actions
                        ),
                        groups=groups.get(row.id, []),
                        related_apis=apis.get(row.id, []),
                        related_requirements=requirements.get(row.id, []),
                        related_requirements_available=requirements_available,
                        assignee={
                            "id": row.assignee_id,
                            "name": row.assignee_name,
                            "avatar_url": avatars.get(row.assignee_id),
                        }
                        if row.assignee_id is not None and row.assignee_name is not None
                        else None,
                    )
                )
                for row in rows
            ],
            total=total,
            page=filters.page,
            page_size=filters.page_size,
        )

    def save(
        self,
        db: Session,
        project_id: int,
        actor: User,
        data: ScreenListBatch,
        *,
        commit: bool = True,
        receipt_signature: str | None = None,
    ) -> list[ScreenListSaved]:
        can_update = data.new_group_name is not None or any(
            edit.id is not None for edit in data.edits
        )
        can_create = any(edit.id is None for edit in data.edits)
        required = [
            permission
            for needed, permission in (
                (can_update, "document:update"),
                (can_create, "document:create"),
            )
            if needed
        ]
        self.specifications.check_locked_permissions(db, project_id, actor, *required)
        signature = receipt_signature or digest(
            data.model_dump(mode="json", exclude_unset=True)
        )
        receipt = self.request_receipt(
            db, project_id, actor, data.request_id, signature
        )
        if receipt is not None:
            self.specifications.check_locked_permissions(
                db, project_id, actor, *required
            )
            return [ScreenListSaved.model_validate(row) for row in receipt.result]
        owners = {
            edit.assignee_id for edit in data.edits if edit.assignee_id is not None
        }
        if owners and not owners <= {
            member.id for member in self.member_query(db, project_id, owners)
        }:
            raise BadRequestError(
                "担当者は案件に所属する有効なメンバーから指定してください"
            )
        groups = {group for edit in data.edits for group in edit.group_ids or []}
        if groups and not groups <= {
            row.id for row in self.workspace.collections(db, project_id, "group")
        }:
            raise BadRequestError("機能グループは同じ案件内から選択してください")
        locked: dict[int, Specification] = {}
        for edit in sorted(data.edits, key=lambda item: item.id or 0):
            if edit.id is None or edit.version is None:
                continue
            row = self.specifications.get(db, project_id, edit.id, lock=True)
            if row.kind != "screen":
                raise NotFoundError()
            locked[edit.id] = row
        self.specifications.check_locked_permissions(db, project_id, actor, *required)
        for edit in sorted(data.edits, key=lambda item: item.id or 0):
            if edit.id is not None and edit.version is not None:
                self.specifications.check_version(locked[edit.id], edit.version)
        new_group = None
        if data.new_group_name:
            new_group = self.workspace.save_collection(
                db,
                project_id,
                None,
                CollectionInput(kind="group", name=data.new_group_name),
                commit=False,
            )
        changed = []
        edited: list[ScreenListSaved] = []
        for edit in data.edits:
            row = locked.get(edit.id) if edit.id is not None else None
            content = dict(row.content) if row is not None else {"type": "screen"}
            if edit.route is not None:
                content["route"] = edit.route
            if edit.screen_kind is not None:
                content["screen_kind"] = edit.screen_kind
            screen = ScreenSpecification.model_validate(content)
            if row is None:
                row = self.specifications.stage_create(
                    db,
                    project_id,
                    SpecificationCreate(
                        title=edit.title or "",
                        summary=edit.draft.summary if edit.draft else "",
                        content=edit.draft.content if edit.draft else screen,
                    ),
                    actor,
                    assignee_id=edit.assignee_id,
                )
                action = "created"
            else:
                if "assignee_id" in edit.model_fields_set:
                    row.assignee_id = edit.assignee_id
                self.specifications.stage_update(
                    db,
                    row,
                    SpecificationUpdate(
                        title=edit.title or row.title,
                        summary=row.summary,
                        content=screen,
                        version=row.version,
                    ),
                    actor,
                )
                action = "updated"
            if edit.group_ids is not None:
                group_ids = set(edit.group_ids)
                if new_group is not None:
                    group_ids.add(new_group.id)
                replace_memberships(db, project_id, row.id, group_ids)
            edited.append(
                ScreenListSaved(id=row.id, version=row.version, title=row.title)
            )
            changed.append((row, action))
        db.add(
            ScreenListEditReceipt(
                project_id=project_id,
                actor_id=actor.id,
                request_id=data.request_id,
                request_digest=signature,
                result=[row.model_dump(mode="json") for row in edited],
            )
        )
        db.flush()
        for row, action in changed:
            self.specifications.audit(db, row, actor.id, action, commit=False)
        if commit:
            db.commit()
        return edited

    @staticmethod
    def request_receipt(
        db: Session, project_id: int, actor: User, request_id: UUID, signature: str
    ) -> ScreenListEditReceipt | None:
        lock_project(db, project_id)
        receipt = db.get(ScreenListEditReceipt, (project_id, actor.id, request_id))
        if receipt is not None and receipt.request_digest != signature:
            raise ConflictError()
        return receipt

    def create_group(
        self, db: Session, project_id: int, actor: User, data: ScreenListGroupCreate
    ) -> CollectionRead:
        signature = digest({"screen_list_group": data.model_dump(mode="json")})
        receipt = self.request_receipt(
            db, project_id, actor, data.request_id, signature
        )
        if receipt:
            return CollectionRead.model_validate(receipt.result[0])
        group = self.workspace.save_collection(
            db,
            project_id,
            None,
            CollectionInput(kind="group", name=data.name, parent_id=data.parent_id),
            commit=False,
        )
        result = CollectionRead.model_validate(group)
        db.add(
            ScreenListEditReceipt(
                project_id=project_id,
                actor_id=actor.id,
                request_id=data.request_id,
                request_digest=signature,
                result=[result.model_dump(mode="json")],
            )
        )
        db.commit()
        return result

    def import_screens(
        self,
        db: Session,
        project_id: int,
        actor: User,
        data: ScreenListImport,
        *,
        check_only: bool,
    ) -> ScreenListImportResult:
        if check_only:
            names = {row.title.lower() for row in data.rows}
            routes = {row.route.lower() for row in data.rows if row.route}
            title = func.lower(Specification.title)
            route = func.lower(Specification.content["route"].as_string())
            existing = db.execute(
                select(title, route)
                .where(
                    Specification.project_id == project_id,
                    Specification.kind == "screen",
                    Specification.deleted_at.is_(None),
                    or_(title.in_(names), route.in_(routes)),
                )
                .distinct()
            )
            matching_names, matching_routes = set(), set()
            for name, path in existing:
                if name in names:
                    matching_names.add(name)
                if path in routes:
                    matching_routes.add(path)
            return ScreenListImportResult(
                matching_names=sorted(matching_names),
                matching_routes=sorted(matching_routes),
            )
        edits = [
            ScreenListEdit(
                title=row.title,
                group_ids=row.group_ids,
                assignee_id=row.assignee_id,
                draft=ScreenListDraft(
                    summary=row.summary,
                    content=ScreenSpecification(
                        route=row.route,
                        screen_kind=row.screen_kind,
                    ),
                ),
            )
            for row in data.rows
        ]
        saved = self.save(
            db,
            project_id,
            actor,
            ScreenListBatch(request_id=data.request_id, edits=edits),
            receipt_signature=digest({"screen_import": data.model_dump(mode="json")}),
        )
        return ScreenListImportResult(saved=saved)

    def duplicate(
        self,
        db: Session,
        project_id: int,
        actor: User,
        source_id: int,
        data: ScreenListDuplicate,
    ) -> ScreenListSaved:
        if not self.specifications.can_read_target(
            db, actor, project_id, "specification"
        ):
            raise ForbiddenError()
        signature = digest(
            {"source": source_id, "screen_duplicate": data.model_dump(mode="json")}
        )
        receipt = self.request_receipt(
            db, project_id, actor, data.request_id, signature
        )
        if receipt:
            return ScreenListSaved.model_validate(receipt.result[0])
        source = self.specifications.get(db, project_id, source_id, lock=True)
        self.specifications.check_locked_permissions(
            db, project_id, actor, "document:read", "document:create"
        )
        if source.kind != "screen":
            raise NotFoundError()
        self.specifications.check_version(source, data.source_version)
        links = self.specifications.links(db, project_id, source_id, actor)
        original = ScreenSpecification.model_validate(source.content)
        api_ids: set[int] = set()
        if data.include_api:
            requested = {
                item.options_api_id for item in original.fields if item.options_api_id
            }
            requested.update(
                step.specification_id
                for action in original.actions
                for step in action.steps
                if step.kind == "api" and step.specification_id
            )
            requested.update(item.target_id for item in original.mappings)
            requested.update(
                int(link.target_id)
                for link in links
                if link.target_type == "specification" and link.target_kind == "api"
            )
            if requested:
                api_ids = set(
                    db.scalars(
                        select(Specification.id).where(
                            Specification.project_id == project_id,
                            Specification.kind == "api",
                            Specification.deleted_at.is_(None),
                            Specification.id.in_(requested),
                        )
                    )
                )
        content = clone_screen_content(original, source_id, data, api_ids)
        [result] = self.save(
            db,
            project_id,
            actor,
            ScreenListBatch(
                request_id=data.request_id,
                edits=[
                    ScreenListEdit(
                        title=data.title,
                        assignee_id=data.assignee_id,
                        group_ids=data.group_ids,
                        draft=ScreenListDraft(summary=source.summary, content=content),
                    ),
                ],
            ),
            commit=False,
            receipt_signature=signature,
        )
        for link in links:
            is_api = (
                link.target_type == "specification" and int(link.target_id) in api_ids
            )
            is_relation = data.include_relations and link.target_type in {
                "requirement",
                "task",
                "test_item",
            }
            if is_api or is_relation:
                key = TARGETS[link.target_type][1]
                target = (
                    UUID(link.target_id)
                    if key == "test_item_id"
                    else int(link.target_id)
                )
                db.add(SpecificationLink(specification_id=result.id, **{key: target}))
        db.commit()
        return result
