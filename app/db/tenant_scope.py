"""検証済みContextに基づくORMの取得・更新と参照先の組織境界。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

from sqlalchemy import (
    ColumnElement,
    and_,
    event,
    func,
    inspect,
    or_,
    select,
    tuple_,
)
from sqlalchemy.orm import LoaderCriteriaOption, Session, with_loader_criteria

from app.core.exceptions import ForbiddenError
from app.db.base import Base

_request_scope_options: ContextVar[
    dict[tuple[int, int | None], tuple[LoaderCriteriaOption, ...]] | None
] = ContextVar("request_scope_options", default=None)

# 所有関係は一箇所で定義する。認証Identityへの参照は所有関係に含めない。
OWNERS = {
    "project_task_types": [("project_id", "projects", "id")],
    "project_phases": [("project_id", "projects", "id")],
    "project_calendar_events": [("project_id", "projects", "id")],
    "project_schedule_assumptions": [("project_id", "projects", "id")],
    "project_schedule_assumption_tasks": [
        ("assumption_id", "project_schedule_assumptions", "id"),
        ("task_id", "tasks", "id"),
    ],
    "project_phase_events": [
        ("project_id", "projects", "id"),
        ("phase_id", "project_phases", "id"),
    ],
    "requirement_document_creation_receipts": [("project_id", "projects", "id")],
    "requirement_workflow_requests": [("project_id", "projects", "id")],
    "requirement_workflow_participants": [
        ("request_id", "requirement_workflow_requests", "id")
    ],
    "requirement_workflow_guest_bindings": [
        ("request_id", "requirement_workflow_requests", "id")
    ],
    "requirement_review_confirmations": [
        ("request_id", "requirement_workflow_requests", "id")
    ],
    "requirement_review_threads": [
        ("request_id", "requirement_workflow_requests", "id")
    ],
    "requirement_review_thread_events": [
        ("thread_id", "requirement_review_threads", "id")
    ],
    "requirement_verification_requests": [
        ("plan_id", "requirement_verification_plans", "id")
    ],
    "requirement_verification_events": [
        ("request_id", "requirement_verification_requests", "id")
    ],
    "requirement_verification_evidence_sets": [
        ("plan_id", "requirement_verification_plans", "id")
    ],
    "requirement_verification_evidence_objects": [
        ("set_id", "requirement_verification_evidence_sets", "id")
    ],
    "requirement_verification_plans": [("project_id", "projects", "id")],
    "requirement_verification_plan_revisions": [
        ("plan_id", "requirement_verification_plans", "id")
    ],
    "project_goal_source_events": [("project_id", "projects", "id")],
    "notification_email_deliveries": [("notification_id", "notifications", "id")],
    "notification_email_attempts": [
        ("delivery_id", "notification_email_deliveries", "id")
    ],
    "fixed_approval_guest_bindings": [("project_id", "projects", "id")],
    "project_guest_invitations": [("project_id", "projects", "id")],
    "project_guest_invitation_checks": [("project_id", "projects", "id")],
    "project_guest_invitation_events": [("project_id", "projects", "id")],
    "project_guest_participations": [("project_id", "projects", "id")],
    "artifact_publication_grants": [("project_id", "projects", "id")],
    "artifact_publication_events": [("project_id", "projects", "id")],
    "artifact_publications": [("project_id", "projects", "id")],
    "artifact_publication_nodes": [("publication_id", "artifact_publications", "id")],
    "shared_publication_comments": [("publication_id", "artifact_publications", "id")],
    "shared_publication_comment_files": [
        ("publication_id", "artifact_publications", "id")
    ],
    "shared_publication_comment_mentions": [
        ("publication_id", "artifact_publications", "id")
    ],
    "guest_project_profiles": [("project_id", "projects", "id")],
    "fixed_approval_requests": [("project_id", "projects", "id")],
    "fixed_approval_events": [("approval_id", "fixed_approval_requests", "id")],
    "fixed_approval_requirement_bases": [
        ("approval_id", "fixed_approval_requests", "id")
    ],
    "legacy_approval_imports": [("project_id", "projects", "id")],
    "artifact_preservations": [("release_id", "artifact_releases", "id")],
    "artifact_preservation_objects": [
        ("preservation_id", "artifact_preservations", "id")
    ],
    "artifact_releases": [("project_id", "projects", "id")],
    "artifact_release_nodes": [("release_id", "artifact_releases", "id")],
    "mcp_connections": [],
    "mcp_authorization_requests": [("connection_id", "mcp_connections", "id")],
    "mcp_credentials": [("connection_id", "mcp_connections", "id")],
    "mcp_operation_receipts": [("connection_id", "mcp_connections", "id")],
    "project_documents": [("project_id", "projects", "id")],
    "design_impact_decisions": [
        ("project_id", "projects", "id"),
        ("specification_id", "specifications", "id"),
    ],
    "design_collections": [("project_id", "projects", "id")],
    "design_review_requests": [("project_id", "projects", "id")],
    "design_review_request_targets": [("project_id", "projects", "id")],
    "wireframe_part_revisions": [("project_id", "projects", "id")],
    "design_memberships": [
        ("project_id", "projects", "id"),
        ("specification_id", "specifications", "id"),
        ("group_id", "design_collections", "id"),
    ],
    "design_placements": [
        ("project_id", "projects", "id"),
        ("specification_id", "specifications", "id"),
    ],
    "screen_edge_placements": [
        ("project_id", "projects", "id"),
        ("source_id", "specifications", "id"),
    ],
    "specifications": [("project_id", "projects", "id")],
    "screen_list_edit_receipts": [("project_id", "projects", "id")],
    "specification_revisions": [("specification_id", "specifications", "id")],
    "specification_comments": [
        ("specification_id", "specifications", "id"),
        ("diagram_project_id", "projects", "id"),
    ],
    "specification_links": [("specification_id", "specifications", "id")],
    "document_revisions": [("document_id", "project_documents", "id")],
    "document_attachments": [("document_id", "project_documents", "id")],
    "comment_images": [("project_id", "projects", "id")],
    "document_links": [("document_id", "project_documents", "id")],
    "project_members": [("project_id", "projects", "id")],
    "requirement_documents": [("project_id", "projects", "id")],
    "tasks": [("project_id", "projects", "id")],
    "task_gantt_orders": [("task_id", "tasks", "id")],
    "task_estimate_revisions": [("task_id", "tasks", "id")],
    "task_estimate_baselines": [
        ("estimate_revision_id", "task_estimate_revisions", "id")
    ],
    "boards": [("project_id", "projects", "id")],
    "milestones": [("project_id", "projects", "id")],
    "task_change_logs": [("project_id", "projects", "id")],
    "test_designs": [("project_id", "projects", "id")],
    "board_columns": [("board_id", "boards", "id")],
    "task_comments": [("task_id", "tasks", "id")],
    "task_dependencies": [
        ("predecessor_task_id", "tasks", "id"),
        ("successor_task_id", "tasks", "id"),
    ],
    "requirement_task_relations": [
        ("requirement_id", "requirements", "id"),
        ("task_id", "tasks", "id"),
    ],
    "requirement_test_items": [
        ("requirement_id", "requirements", "id"),
        ("item_id", "test_items", "id"),
    ],
    "test_case_issues": [("case_id", "test_cases", "id"), ("task_id", "tasks", "id")],
    "test_executions": [("case_id", "test_cases", "id")],
    "test_evidence": [("execution_id", "test_executions", "id")],
    "test_design_comment_changes": [("comment_id", "test_design_comments", "id")],
    "qa_categories": [("project_id", "projects", "id")],
    "qa_items": [("project_id", "projects", "id")],
    "qa_item_links": [("qa_item_id", "qa_items", "id")],
    "qa_comments": [("qa_item_id", "qa_items", "id")],
    "qa_change_logs": [("qa_item_id", "qa_items", "id")],
    "todos": [("project_id", "projects", "id")],
    "todo_links": [("todo_id", "todos", "id")],
}
for name in (
    "requirement_sections",
    "requirements",
    "requirement_open_issues",
    "requirement_approvals",
    "requirement_change_logs",
    "requirement_target_comments",
    "requirement_relations",
):
    OWNERS[name] = [("document_id", "requirement_documents", "id")]
for name in (
    "requirement_revisions",
    "requirement_details",
    "requirement_links",
    "requirement_reviews",
    "requirement_comments",
):
    OWNERS[name] = [("requirement_id", "requirements", "id")]
for name in (
    "test_pattern_tables",
    "test_items",
    "test_factors",
    "test_factor_levels",
    "test_patterns",
    "test_pattern_values",
    "test_expected_values",
    "test_pattern_expected_values",
    "test_item_patterns",
    "test_design_columns",
    "test_design_layouts",
    "test_cases",
    "test_design_comments",
):
    OWNERS[name] = [("design_id", "test_designs", "id")]
MENTION_OWNERS = {
    "requirement_comment_id": "requirement_comments",
    "requirement_target_comment_id": "requirement_target_comments",
    "task_comment_id": "task_comments",
    "test_design_comment_id": "test_design_comments",
    "qa_comment_id": "qa_comments",
}


def ownership_filter(name: str, tenant_id: int, user_id: int | None = None):
    """テーブルから組織までの所有経路をSQL式で返す。"""
    return _build_filter(name, tenant_id, user_id, {})


def _build_filter(
    name: str,
    tenant_id: int,
    user_id: int | None,
    conditions: dict[tuple[str, int, int | None], ColumnElement[bool]],
) -> ColumnElement[bool]:
    """同じ組み立ての中で、所有経路の共通部分だけを共有する。"""

    def parent_filter(parent: str) -> ColumnElement[bool]:
        key = (parent, tenant_id, user_id)
        if key not in conditions:
            conditions[key] = _build_filter(parent, tenant_id, user_id, conditions)
        return conditions[key]

    table = Base.metadata.tables[name]
    if name == "mcp_connections":
        condition = table.c.tenant_id == tenant_id
        return (
            and_(condition, table.c.user_id == user_id)
            if user_id is not None
            else condition
        )
    if name == "projects":
        condition = table.c.tenant_id == tenant_id
        if user_id is not None:
            members = Base.metadata.tables["project_members"]
            condition = and_(
                condition,
                table.c.id.in_(
                    select(members.c.project_id).where(
                        members.c.user_id == user_id, members.c.deleted_at.is_(None)
                    )
                ),
            )
        return condition
    if name in {"notifications", "drafts", "audit_logs"}:
        condition = table.c.tenant_id == tenant_id
        if user_id is not None and name != "audit_logs":
            owner = "recipient_user_id" if name == "notifications" else "owner_user_id"
            condition = and_(condition, table.c[owner] == user_id)
        return condition
    parents = OWNERS.get(name, [])
    if name == "comment_mentions":
        return or_(
            *(
                table.c[column].in_(
                    select(Base.metadata.tables[parent].c.id).where(
                        parent_filter(parent)
                    )
                )
                for column, parent in MENTION_OWNERS.items()
            )
        )
    join_conditions = or_ if name == "specification_comments" else and_
    return join_conditions(
        *(
            table.c[column].in_(
                select(Base.metadata.tables[parent].c[key]).where(parent_filter(parent))
            )
            for column, parent, key in parents
        )
    )


@lru_cache(maxsize=1)
def scoped_models() -> tuple[type, ...]:
    """全モデル登録後に組織配下モデルを確定する。"""
    names = set(OWNERS) | {
        "projects",
        "notifications",
        "drafts",
        "audit_logs",
        "comment_mentions",
    }
    return tuple(
        mapper.class_
        for mapper in Base.registry.mappers
        if mapper.class_.__tablename__ in names
    )


@contextmanager
def reuse_tenant_scope_options() -> Iterator[None]:
    """同じMCP要求のDBセッションで、SQL条件の定義だけを再利用する。"""
    token = _request_scope_options.set({})
    try:
        yield
    finally:
        _request_scope_options.reset(token)


def _build_scope_options(
    tenant_id: int, user_id: int | None
) -> tuple[LoaderCriteriaOption, ...]:
    """DBが現在の組織・案件所属を照合するSQL条件を組み立てる。"""
    options = []
    # この呼び出しで生成するSQL式に限定し、所属や認可の結果は保持しない。
    conditions: dict[tuple[str, int, int | None], ColumnElement[bool]] = {}
    for model in scoped_models():
        name = model.__tablename__
        # 組織管理の案件一覧には組織権限を使い、内容はProject所属を要求する。
        scoped_user = (
            None if name in {"projects", "project_members", "audit_logs"} else user_id
        )
        options.append(
            with_loader_criteria(
                model,
                _build_filter(name, tenant_id, scoped_user, conditions),
                include_aliases=True,
            )
        )
    return tuple(options)


@event.listens_for(Session, "do_orm_execute")
def scope_orm_statement(state) -> None:
    """取得とORM一括更新にも同じ組織条件を適用する。"""
    tenant_id = state.session.info.get("tenant_id")
    if tenant_id is None or not (state.is_select or state.is_update or state.is_delete):
        return
    user_id = state.session.info.get("tenant_user_id")
    context = (tenant_id, user_id)
    cached = state.session.info.get("tenant_scope_options")
    if cached is not None and cached[0] == context:
        state.statement = state.statement.options(*cached[1])
        return
    request_options = _request_scope_options.get()
    options = request_options.get(context) if request_options is not None else None
    if options is None:
        options = _build_scope_options(tenant_id, user_id)
        if request_options is not None:
            request_options[context] = options
    state.session.info["tenant_scope_options"] = (context, options)
    state.statement = state.statement.options(*options)


@event.listens_for(Session, "before_flush")
def validate_tenant_writes(db: Session, flush_context, instances) -> None:
    """所属の書き換えと別組織への参照をcommit前に拒否する。"""
    tenant_id = db.info.get("tenant_id")
    if tenant_id is None:
        return
    models = scoped_models()
    references: dict[tuple[str, str], set] = {}
    existing: dict[str, set[tuple]] = {}
    identity_references: set[int] = set()
    guest_identities: set[int] = set()
    # 顧客公開のQ&Aの回答者だけは、その案件に参加中の招待ゲストも許す（QA-007、Q-02）。
    participant_references: set[tuple[int, int]] = set()
    new_rows = db.new
    pending_by_table: dict[str, list] = {}
    for row in new_rows:
        pending_by_table.setdefault(row.__table__.name, []).append(row)
    pending_values: dict[tuple[str, str], set] = {}
    for row in new_rows | db.dirty | db.deleted:
        if not isinstance(row, models):
            continue
        name = row.__tablename__
        identity = inspect(row).identity
        if identity is not None:
            existing.setdefault(name, set()).add(identity)
        if hasattr(row, "tenant_id"):
            previous = inspect(row).attrs.tenant_id.history.deleted
            if previous and previous[0] != tenant_id:
                raise ForbiddenError()
            if row.tenant_id is None and row in new_rows:
                row.tenant_id = tenant_id
                pending_values.pop((row.__table__.name, "tenant_id"), None)
            if row.tenant_id != tenant_id:
                raise ForbiddenError()
        # 参照先の所属を、ORMのidentity mapや取得済みデータに依存せず確認する。
        for column in row.__table__.c:
            value = getattr(row, column.name)
            if value is None:
                continue
            for fk in column.foreign_keys:
                # MATCH SIMPLEと同じく、任意の複合参照が未設定なら検証対象外。
                if any(
                    getattr(row, part.parent.name) is None
                    for part in fk.constraint.elements
                ):
                    continue
                parent = fk.column.table.name
                if parent == "users" and (
                    row in new_rows
                    or inspect(row).attrs[column.name].history.has_changes()
                ):
                    # 共通Identityへの新しい業務参照も、現在組織内に限定する。
                    if (
                        name == "project_guest_participations"
                        and column.name == "user_id"
                    ):
                        guest_identities.add(value)
                    elif name == "qa_items" and column.name == "answerer_id":
                        participant_references.add((row.project_id, value))
                    else:
                        identity_references.add(value)
                if parent not in OWNERS and parent not in {
                    "projects",
                    "comment_mentions",
                }:
                    continue
                if parent == name and value == getattr(row, "id", None):
                    continue
                key = (parent, fk.column.name)
                if key not in pending_values:
                    pending_values[key] = {
                        getattr(pending, fk.column.name)
                        for pending in pending_by_table.get(parent, ())
                    }
                if value not in pending_values[key]:
                    references.setdefault(key, set()).add(value)
    for name, identities in existing.items():
        table = Base.metadata.tables[name]
        keys = list(table.primary_key.columns)
        allowed = set(
            db.connection()
            .execute(
                select(*keys).where(
                    tuple_(*keys).in_(identities), ownership_filter(name, tenant_id)
                )
            )
            .tuples()
        )
        if allowed != identities:
            raise ForbiddenError()
    for (parent, key), values in references.items():
        column = Base.metadata.tables[parent].c[key]
        allowed = set(
            db.connection()
            .execute(
                select(column).where(
                    column.in_(values), ownership_filter(parent, tenant_id)
                )
            )
            .scalars()
        )
        if allowed != values:
            raise ForbiddenError()
    if guest_identities:
        users = Base.metadata.tables["users"]
        memberships = Base.metadata.tables["tenant_members"]
        allowed_guests = set(
            db.connection()
            .execute(
                select(users.c.id).where(
                    users.c.id.in_(guest_identities),
                    users.c.is_active.is_(True),
                    users.c.deleted_at.is_(None),
                    ~users.c.id.in_(
                        select(memberships.c.user_id).where(
                            memberships.c.tenant_id == tenant_id,
                            memberships.c.status == "active",
                        )
                    ),
                )
            )
            .scalars()
        )
        if allowed_guests != guest_identities:
            raise ForbiddenError()
    if participant_references:
        participants = _current_guest_participants(
            db, tenant_id, participant_references
        )
        # 参加中のゲストでなければ、通常どおり組織メンバーであることを要求する。
        identity_references |= {
            user for pair in participant_references - participants for _, user in [pair]
        }
    if identity_references:
        users = Base.metadata.tables["users"]
        memberships = Base.metadata.tables["tenant_members"]
        allowed_identities = set(
            db.connection()
            .execute(
                select(users.c.id)
                .join(memberships, memberships.c.user_id == users.c.id)
                .where(
                    users.c.id.in_(identity_references),
                    users.c.is_active.is_(True),
                    users.c.deleted_at.is_(None),
                    memberships.c.tenant_id == tenant_id,
                    memberships.c.status == "active",
                )
            )
            .scalars()
        )
        if allowed_identities != identity_references:
            raise ForbiddenError()


def _current_guest_participants(
    db: Session, tenant_id: int, pairs: set[tuple[int, int]]
) -> set[tuple[int, int]]:
    """同じ組織の案件に、現在有効な参加（期限内・失効なし・組織外）を持つ組だけ返す。"""
    parts, projects, users, memberships = (
        Base.metadata.tables[name]
        for name in (
            "project_guest_participations",
            "projects",
            "users",
            "tenant_members",
        )
    )
    return set(
        db.connection()
        .execute(
            select(parts.c.project_id, parts.c.user_id)
            .join(projects, projects.c.id == parts.c.project_id)
            .join(users, users.c.id == parts.c.user_id)
            .where(
                tuple_(parts.c.project_id, parts.c.user_id).in_(pairs),
                projects.c.tenant_id == tenant_id,
                projects.c.deleted_at.is_(None),
                parts.c.status == "active",
                parts.c.expires_at > func.clock_timestamp(),
                users.c.is_active.is_(True),
                users.c.deleted_at.is_(None),
                ~users.c.id.in_(
                    select(memberships.c.user_id).where(
                        memberships.c.tenant_id == tenant_id,
                        memberships.c.status == "active",
                    )
                ),
            )
        )
        .tuples()
    )
