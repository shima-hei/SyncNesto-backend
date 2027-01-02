"""承認済みの開発用MCP読取。既存UIのMCP拒否ガードは解除しない。"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.exceptions import NotFoundError
from app.repositories.mcp import McpRepository
from app.repositories.mcp_read import McpReadRepository
from app.schemas import mcp_read as s
from app.services.mcp_read_common import can_read, read_page, reference
from app.services.mcp_read_work import (
    read_changes,
    read_test_case,
    read_work_queue,
)
from app.services.review_account import ReviewAccountService

RELATION_PERMISSIONS = {
    "designs": "document:read",
    "tasks": "task:read",
    "tests": "test_plan:read",
    "documents": "document:read",
}


class McpReadService:
    """外側で同意Project・接続資格を検証し、各関連のreadを再確認する。"""

    def __init__(self):
        """既存の業務認可とデータアクセスを再利用する。"""
        self.repository = McpReadRepository()
        self.projects = McpRepository()

    def read(self, db, user, name, data):
        """追加操作の成功結果を公開outputSchemaで検証する。"""
        ReviewAccountService().require_mcp_actor(db, user)
        if name == "search_project_items":
            result = self.search(db, user, data)
        elif name == "get_requirement_context":
            result = self.context(db, user, data)
        elif name == "get_project_brief":
            result = self.brief(db, user, data)
        elif name == "get_test_case":
            result = read_test_case(db, self.repository, data)
        elif name == "get_work_queue":
            result = read_work_queue(db, user, data)
        elif name == "get_project_changes":
            result = read_changes(db, self.repository, user, data)
        else:
            raise NotFoundError()
        return result.model_dump(mode="json")

    def search(self, db, user, data):
        """8種の検索を同じ案件内に固定し、本文全件を返さない。"""
        project = self.projects.project(db, data.project_id)
        if project is None:
            raise NotFoundError()
        total, rows = self.repository.search_items(
            db,
            project,
            user.id,
            data,
            include_objectives=True,
        )
        items = [
            s.SearchMatch(
                entity_type=row["kind"],
                id=row["id"],
                project_id=project.id,
                code=row["code"],
                title=row["title"],
                status=row["status"],
                version=row["version"],
                updated_at=row["updated_at"],
                container_id=row["container_id"],
                excerpt=row["excerpt"],
                classification=row["specification_kind"]
                if row["kind"] == "specification"
                else "unclassified"
                if row["kind"] == "document"
                else None,
                read=reference(row["kind"], project.id, row["id"], row["container_id"]),
            )
            for row in rows
        ]
        warnings = [
            "only_currently_readable_matching_records; hidden_records_not_counted",
            "live_pages_may_change; "
            "ranking=exact_title,title_match,code_match,body_match; ties=type,id",
        ]
        if data.status is not None:
            warnings.append("status_filter_excludes_types_without_stored_status")
        if any(item.read is None for item in items):
            warnings.append("some_types_have_no_mcp_detail_tool; do_not_invent_one")
        if any(item.classification == "unclassified" for item in items):
            warnings.append(
                "documents_have_no_stored_classification; do_not_infer_from_title"
            )
        return s.ProjectSearchRead(
            project_id=project.id,
            items=items,
            pagination=read_page(total, data.page, data.page_size),
            warnings=warnings,
        )

    def context(self, db, user, data):
        """要件本文とIDで結び付いた関連を取得する。"""
        text_limit = {"summary": 0, "standard": 2000, "full": 8000}[data.detail_level]
        row = self.repository.requirement(
            db, data.project_id, data.requirement_id, text_limit
        )
        if row is None:
            raise NotFoundError()
        pid = data.project_id
        entity = s.ReadEntity(
            entity_type="requirement",
            id=str(row["id"]),
            project_id=pid,
            code=row["code"],
            title=row["title"],
            status=row["status"],
            version=row["version"],
            updated_at=row["updated_at"],
            container_id=row["document_id"],
            read=reference("requirement", pid, row["id"]),
        )
        document = s.ReadEntity(
            entity_type="requirement_document",
            id=str(row["document_id"]),
            project_id=pid,
            code=row["document_code"],
            title=row["document_title"],
            version=row["document_version"],
            updated_at=row["document_updated_at"],
            read=reference("requirement_document", pid, row["document_id"]),
        )
        section = (
            s.ReadEntity(
                entity_type="section",
                id=str(row["section_id"]),
                project_id=pid,
                title=row["section_title"],
                version=row["section_version"],
                updated_at=row["section_updated_at"],
                container_id=row["document_id"],
                read=reference("section", pid, row["section_id"]),
            )
            if row["section_id"] is not None
            else None
        )
        content = s.RequirementContent(
            state="loaded" if text_limit else "not_requested"
        )
        if text_limit:
            for field in ("description", "acceptance_criteria", "rationale"):
                value = row[field]
                setattr(
                    content, field, value[:text_limit] if value is not None else None
                )
                if value is not None and len(value) > text_limit:
                    content.truncated_fields.append(field)
        relations = {}
        for kind, permission in RELATION_PERMISSIONS.items():
            if kind not in data.include:
                relations[kind] = s.ReadCollection(state="not_requested")
            elif not can_read(db, user, pid, permission):
                relations[kind] = s.ReadCollection(state="unavailable")
            else:
                total, targets = self.repository.related(
                    db,
                    pid,
                    row["id"],
                    kind,
                    data.relation_page,
                    data.relation_page_size,
                )
                target_kind = {
                    "designs": "specification",
                    "tasks": "task",
                    "tests": "test_item",
                    "documents": "document",
                }[kind]
                items = [
                    s.ReadEntity(
                        entity_type=target_kind,
                        id=str(target["target_id"]),
                        project_id=pid,
                        code=target["code"],
                        title=target["title"],
                        status=target.get("status"),
                        version=target.get("version") if kind != "tests" else None,
                        updated_at=target["updated_at"],
                        classification="unclassified" if kind == "documents" else None,
                        container_id=target.get("design_id"),
                        container_version=target.get("version")
                        if kind == "tests"
                        else None,
                        read=reference(
                            target_kind,
                            pid,
                            target["target_id"],
                            target.get("design_id"),
                        ),
                    )
                    for target in targets
                ]
                relations[kind] = s.ReadCollection(
                    state="loaded",
                    items=items,
                    pagination=read_page(
                        total, data.relation_page, data.relation_page_size
                    ),
                )
        return s.RequirementContextRead(
            entity=entity,
            document=document,
            section=section,
            content=content,
            relations=relations,
            review=s.ReadCollection(
                state="not_requested",
                read=s.ReadReference(
                    tool="list_requirement_comments",
                    arguments={
                        "project_id": pid,
                        "target_type": "requirement_item",
                        "target_id": row["id"],
                    },
                ),
            ),
            review_summary=self.review_summary(db, row)
            if "review" in data.include
            else s.ReviewSummary(state="not_requested"),
            warnings=[
                "current_records_not_fixed_approval_or_requirement_verdict",
                "relations_use_saved_foreign_keys_not_identifiers_in_prose",
                "direct_links_only; child_and_transitive_links_not_expanded",
                "live_read_not_atomic_snapshot",
            ],
        )

    def review_summary(self, db, requirement):
        """本文やスレッド全体を展開せず、未解決の指摘の所在だけを返す。"""
        rows = self.repository.review_threads(
            db, requirement["document_id"], requirement["id"]
        )
        open_rows = [row for row in rows if not row["is_resolved"]]
        threads = []
        fields: dict[str, int] = {}
        for row in open_rows:
            anchor = row["target_anchor"] or {}
            field, version = anchor.get("field"), anchor.get("target_version")
            field = field[:100] if isinstance(field, str) else None
            fields[field or "unspecified"] = fields.get(field or "unspecified", 0) + 1
            if len(threads) < 20:
                threads.append(
                    s.ReviewThread(
                        comment_id=row["id"],
                        version=row["version"],
                        field=field,
                        target_version=version if type(version) is int else None,
                        replies=row["replies"],
                        created_at=row["created_at"],
                    )
                )
        return s.ReviewSummary(
            state="loaded",
            unresolved=len(open_rows),
            resolved=len(rows) - len(open_rows),
            unresolved_by_field=fields,
            threads=threads,
            threads_truncated=len(open_rows) > len(threads),
            basis="root_comments_on_this_requirement_item; replies_counted_separately; "
            "resolved=stored_flag_on_root; deleted_excluded; "
            "document_and_section_comments_not_included; "
            "target_version=requirement_version_when_commented",
        )

    def unselected_objectives(self, db, project):
        """目標がないこととは区別し、選べる文書を示す。自動では選ばない。"""
        total, rows = self.repository.goal_candidates(db, project.id, 5)
        return s.ObjectiveContext(
            state="loaded",
            source_state="unselected",
            source_version=project.goal_source_version,
            next_action="ask_user_to_select_goal_source",
            guidance="目標の正本にする要件定義書が選ばれていません。目標がないという意味ではありません。"
            "案件の概要画面にある目標のカードで、利用者が要件定義書を選びます。"
            "候補から自動で選ばず、利用者に確認してください。",
            candidates=s.ReadCollection(
                state="loaded",
                items=[
                    s.ReadEntity(
                        entity_type="requirement_document",
                        id=str(row["target_id"]),
                        project_id=project.id,
                        code=row["code"],
                        title=row["title"],
                        version=row["version"],
                        updated_at=row["updated_at"],
                        read=reference(
                            "requirement_document", project.id, row["target_id"]
                        ),
                    )
                    for row in rows
                ],
                pagination=read_page(total, 1, 5),
            ),
        )

    def objectives(self, db, user, project):
        """同意済み案件の、選択された同案件文書だけを既存read権限で読む。"""
        if not can_read(db, user, project.id, "requirement:read"):
            return s.ObjectiveContext(state="unavailable")
        if project.goal_document_id is None:
            return self.unselected_objectives(db, project)
        document = self.repository.objective(db, project.id, project.goal_document_id)
        if document is None:
            return s.ObjectiveContext(
                state="loaded",
                source_state="unavailable",
                source_version=project.goal_source_version,
                next_action="ask_user_to_select_goal_source",
                guidance="選ばれていた要件定義書を読めません。"
                "案件の概要画面にある目標のカードで、利用者が選び直します。",
            )
        values, truncated = {}, []
        for name in ("goal", "scope", "completion_criteria"):
            value = document[name]
            values[name] = value[:2000] if value is not None else None
            if value is not None and len(value) > 2000:
                truncated.append(name)
        goal_missing = not (values["goal"] or "").strip()
        return s.ObjectiveContext(
            state="loaded",
            source_state="selected",
            next_action="ask_user_to_set_goal" if goal_missing else None,
            guidance="正本の要件定義書は選ばれていますが、目標が入力されていません。"
            if goal_missing
            else None,
            source_version=project.goal_source_version,
            document=s.ReadEntity(
                entity_type="requirement_document",
                id=str(document["id"]),
                project_id=project.id,
                code=document["document_code"],
                title=document["title"],
                version=document["version"],
                updated_at=document["updated_at"],
                read=reference("requirement_document", project.id, document["id"]),
            ),
            **values,
            truncated_fields=truncated,
        )

    def brief(self, db, user, data):
        """存在しない工程・未集計の承認を推測で埋めない。"""
        project = self.projects.project(db, data.project_id)
        if project is None:
            raise NotFoundError()
        objectives = (
            self.objectives(db, user, project)
            if "objectives" in data.include
            else s.ObjectiveContext(state="not_requested")
        )
        tasks = s.TaskCounts(state="not_requested")
        milestones = s.ReadCollection(state="not_requested")
        if "tasks" in data.include or "milestones" in data.include:
            allowed = can_read(db, user, project.id, "task:read")
            if "tasks" in data.include:
                if not allowed:
                    tasks = s.TaskCounts(state="unavailable")
                else:
                    zone = ZoneInfo(data.timezone) if data.timezone else UTC
                    as_of = data.as_of_date or datetime.now(zone).date()
                    source = (
                        "caller"
                        if data.as_of_date
                        else "timezone"
                        if data.timezone
                        else "default_utc"
                    )
                    total, overdue, statuses = self.repository.task_counts(
                        db, project.id, as_of
                    )
                    tasks = s.TaskCounts(
                        state="loaded",
                        total=total,
                        by_status=dict(statuses[:100]),
                        statuses_truncated=len(statuses) > 100,
                        overdue=overdue,
                        as_of_date=as_of,
                        date_source=source,
                        timezone=None if data.as_of_date else data.timezone or "UTC",
                        basis="non_deleted_tasks_in_project; "
                        "includes_parent_and_child_rows; "
                        "stored_status; overdue=due_date<as_of_date "
                        "AND status NOT IN(done,cancelled); date="
                        + ("caller" if data.as_of_date else data.timezone or "UTC"),
                    )
            if "milestones" in data.include:
                if not allowed:
                    milestones = s.ReadCollection(state="unavailable")
                else:
                    total, rows = self.repository.milestones(db, project.id, data.limit)
                    milestones = s.ReadCollection(
                        state="loaded",
                        items=[
                            s.ReadEntity(
                                entity_type="milestone",
                                id=str(row["target_id"]),
                                project_id=project.id,
                                title=row["title"],
                                status=row["status"],
                                version=row["version"],
                                updated_at=row["updated_at"],
                                target_date=row["target_date"],
                            )
                            for row in rows
                        ],
                        pagination=read_page(total, 1, data.limit),
                    )
        description = project.description
        return s.ProjectBriefRead(
            entity=s.ReadEntity(
                entity_type="project",
                id=str(project.id),
                project_id=project.id,
                code=project.project_code,
                title=project.name,
                status=project.status,
                version=project.version,
                updated_at=project.updated_at,
            ),
            description=description[:2000] if description is not None else None,
            description_truncated=description is not None and len(description) > 2000,
            objectives=objectives,
            tasks=tasks,
            milestones=milestones,
            warnings=[
                "current_phase_not_stored; no_phase_inferred_from_names",
                "reviews_approvals_and_change_history_not_aggregated",
                "live_read_not_atomic_snapshot",
            ],
        )
