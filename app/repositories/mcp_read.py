"""既存の検索/正式関連を上限付きSQLで読む。HTTPと認可はServiceが扱う。"""

from datetime import datetime
from typing import Any, NamedTuple

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.document import DocumentLink, DocumentRevision, ProjectDocument
from app.models.qa import QaChangeLog, QaItem
from app.models.requirement import (
    Requirement,
    RequirementChangeLog,
    RequirementDocument,
    RequirementSection,
    RequirementTargetComment,
)
from app.models.specification import Specification, SpecificationRevision
from app.models.task import Milestone, Task, TaskChangeLog
from app.models.test_design import TestCase, TestDesign, TestItem
from app.models.user import User
from app.repositories.requirement_trace import RequirementTraceRepository
from app.repositories.search import SearchRepository


class ChangePosition(NamedTuple):
    """並び順（日時・種別・記録ID）のうち、読み終えた位置。"""

    at: datetime
    kind: str
    id: int


class McpReadRepository:
    """本文や全関連をPythonへ取り込んでからページ分割しない。"""

    def __init__(self):
        """正式関連と既存の検索条件を共有する。"""
        self.trace = RequirementTraceRepository()
        self.search = SearchRepository()

    def search_items(self, db, project, user_id, data, *, include_objectives=False):
        """既存のtenant/所属/種類別read条件をUNION前に適用する。"""
        rows = self.search.sources(
            project.tenant_id,
            user_id,
            data.query,
            project.id,
            include_objectives=include_objectives,
            include_metadata=True,
        )
        query = select(rows)
        if data.entity_types is not None:
            query = query.where(rows.c.kind.in_(data.entity_types))
        if data.status is not None:
            query = query.where(rows.c.status == data.status)
        return self.page(
            db, query, (rows.c.rank, rows.c.kind, rows.c.id), data.page, data.page_size
        )

    def page(self, db, query, order, page, page_size):
        """同じ絞込条件で件数を求め、結果は指定件数だけ取得する。"""
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = (
            db.execute(
                query.order_by(*order).offset((page - 1) * page_size).limit(page_size)
            )
            .mappings()
            .all()
        )
        return total, rows

    def requirement(self, db: Session, project_id, requirement_id, text_limit):
        """要件/文書/章を一つのSQLで読み、本文はDB側で切り詰める。"""
        section = RequirementSection
        fields = [
            Requirement.id,
            Requirement.requirement_code.label("code"),
            Requirement.title,
            Requirement.status,
            Requirement.version,
            Requirement.updated_at,
            Requirement.document_id,
            RequirementDocument.document_code,
            RequirementDocument.title.label("document_title"),
            RequirementDocument.version.label("document_version"),
            RequirementDocument.updated_at.label("document_updated_at"),
            section.id.label("section_id"),
            section.title.label("section_title"),
            section.version.label("section_version"),
            section.updated_at.label("section_updated_at"),
        ]
        for name in ("description", "acceptance_criteria", "rationale"):
            value = (
                func.left(getattr(Requirement, name), text_limit + 1)
                if text_limit
                else literal(None)
            )
            fields.append(value.label(name))
        return (
            db.execute(
                select(*fields)
                .join(
                    RequirementDocument,
                    RequirementDocument.id == Requirement.document_id,
                )
                .outerjoin(
                    section,
                    and_(
                        section.id == Requirement.section_id,
                        section.document_id == Requirement.document_id,
                    ),
                )
                .where(*self.trace.scope(project_id), Requirement.id == requirement_id)
            )
            .mappings()
            .one_or_none()
        )

    def related(self, db, project_id, requirement_id, kind, page, page_size):
        """両端の案件と削除状態を検査済みの正式関連だけを利用する。"""
        if kind == "documents":
            model = ProjectDocument
            query = (
                select(
                    model.id.label("target_id"),
                    model.title,
                    model.version,
                    model.updated_at,
                    literal(None).label("status"),
                    literal(None).label("code"),
                )
                .join(DocumentLink, DocumentLink.document_id == model.id)
                .where(
                    DocumentLink.requirement_id == requirement_id,
                    model.project_id == project_id,
                    model.deleted_at.is_(None),
                )
            )
            return self.page(db, query, (model.id,), page, page_size)
        trace_kind = "test_items" if kind == "tests" else kind
        model = {"designs": Specification, "tasks": Task, "tests": TestItem}[kind]
        rows = self.trace.related_query(
            project_id, [requirement_id], trace_kind
        ).subquery()
        query = (
            select(
                rows, getattr(model, "updated_at", literal(None)).label("updated_at")
            )
            .join(model, model.id == rows.c.target_id)
            .distinct()
        )
        return self.page(db, query, (rows.c.code, rows.c.target_id), page, page_size)

    def task_counts(self, db, project_id, as_of):
        """既存TaskServiceの期限超過条件を、同案件の有効行へ適用する。"""
        scope = (Task.project_id == project_id, Task.deleted_at.is_(None))
        total, overdue = db.execute(
            select(
                func.count(Task.id),
                func.count(Task.id).filter(
                    Task.due_date < as_of, Task.status.not_in(("done", "cancelled"))
                ),
            ).where(*scope)
        ).one()
        statuses = db.execute(
            select(Task.status, func.count())
            .where(*scope)
            .group_by(Task.status)
            .order_by(Task.status)
            .limit(101)
        ).all()
        return total, overdue, statuses

    def objective(self, db, project_id, document_id):
        """概要向けに必要な出典と2001字だけをDBから読む。"""
        return (
            db.execute(
                select(
                    RequirementDocument.id,
                    RequirementDocument.document_code,
                    RequirementDocument.title,
                    RequirementDocument.version,
                    RequirementDocument.updated_at,
                    *(
                        func.left(
                            getattr(RequirementDocument, f"project_{field}"), 2001
                        ).label(field)
                        for field in ("goal", "scope", "completion_criteria")
                    ),
                ).where(
                    RequirementDocument.id == document_id,
                    RequirementDocument.project_id == project_id,
                    RequirementDocument.deleted_at.is_(None),
                )
            )
            .mappings()
            .one_or_none()
        )

    def milestones(self, db, project_id, limit):
        """説明本文は展開せず、日付順の節目を返す。"""
        query = select(
            Milestone.id.label("target_id"),
            Milestone.title,
            Milestone.status,
            Milestone.version,
            Milestone.updated_at,
            Milestone.target_date,
        ).where(Milestone.project_id == project_id, Milestone.deleted_at.is_(None))
        return self.page(db, query, (Milestone.target_date, Milestone.id), 1, limit)

    def goal_candidates(self, db, project_id, limit):
        """目標が保存された要件定義書。どれが正本かは判断しない。"""
        model = RequirementDocument
        query = select(
            model.id.label("target_id"),
            model.document_code.label("code"),
            model.title,
            model.version,
            model.updated_at,
        ).where(
            model.project_id == project_id,
            model.deleted_at.is_(None),
            func.length(func.trim(func.coalesce(model.project_goal, ""))) > 0,
        )
        return self.page(db, query, (model.id,), 1, limit)

    def review_threads(self, db, document_id, requirement_id):
        """要件への指摘を、返信を除いた単位で返す。本文は読まない。"""
        root, reply = RequirementTargetComment, aliased(RequirementTargetComment)
        replies = (
            select(func.count(reply.id))
            .where(reply.parent_comment_id == root.id, reply.deleted_at.is_(None))
            .correlate(root)
            .scalar_subquery()
        )
        return (
            db.execute(
                select(
                    root.id,
                    root.version,
                    root.target_anchor,
                    root.is_resolved,
                    root.created_at,
                    replies.label("replies"),
                )
                .where(
                    root.document_id == document_id,
                    root.target_type == "requirement_item",
                    root.target_id == requirement_id,
                    root.parent_comment_id.is_(None),
                    root.deleted_at.is_(None),
                )
                .order_by(root.id)
            )
            .mappings()
            .all()
        )

    def test_case(self, db, project_id, case_id):
        """同じ案件の、削除されていない設計書のケースだけを返す。"""
        return db.execute(
            select(TestCase, TestDesign)
            .join(TestDesign, TestDesign.id == TestCase.design_id)
            .where(
                TestCase.id == case_id,
                TestDesign.project_id == project_id,
                TestDesign.deleted_at.is_(None),
            )
        ).one_or_none()

    @staticmethod
    def _change_source(kind: str, project_id: int) -> tuple[Any, Any, list, list]:
        """種別ごとの保存先・日時列・取得列・閲覧範囲。変更前後の値は読まない。"""
        none = literal(None)
        if kind == "task":
            task = TaskChangeLog
            fields = [task.target_type, task.target_id, task.action, task.field_name]
            scope = [task.project_id == project_id]
            return task, task.changed_at, [*fields, none, task.changed_by], scope
        if kind == "requirement":
            log = RequirementChangeLog
            fields = [log.target_type, log.target_id, log.action, log.field_name]
            documents = select(RequirementDocument.id).where(
                RequirementDocument.project_id == project_id,
                RequirementDocument.deleted_at.is_(None),
            )
            scope = [log.document_id.in_(documents)]
            return log, log.changed_at, [*fields, none, log.changed_by], scope
        if kind == "qa":
            qa = QaChangeLog
            fields = [literal("qa_item"), qa.qa_item_id, qa.action, qa.field_name]
            items = select(QaItem.id).where(
                QaItem.project_id == project_id, QaItem.deleted_at.is_(None)
            )
            scope = [qa.qa_item_id.in_(items)]
            return qa, qa.created_at, [*fields, none, qa.changed_by], scope
        owner, revision, parent = (
            (ProjectDocument, DocumentRevision, DocumentRevision.document_id)
            if kind == "document"
            else (
                Specification,
                SpecificationRevision,
                SpecificationRevision.specification_id,
            )
        )
        owners = select(owner.id).where(
            owner.project_id == project_id, owner.deleted_at.is_(None)
        )
        fields = [literal(kind), parent, literal("version_saved"), none]
        return (
            revision,
            revision.created_at,
            [*fields, revision.number, revision.created_by],
            [parent.in_(owners)],
        )

    def changes(
        self,
        db: Session,
        project_id: int,
        kind: str,
        *,
        since: datetime | None,
        until: datetime | None,
        after: ChangePosition | None,
        limit: int,
    ):
        """1種別の記録を新しい順に、指定件数まで返す。"""
        model, at, columns, scope = self._change_source(kind, project_id)
        names = ("target_type", "target_id", "action", "field", "version", "user_id")
        conditions = [*scope]
        if since is not None:
            conditions.append(at >= since)
        if until is not None:
            conditions.append(at < until)
        if after is not None:
            # 同じ日時は、種別・記録IDの降順で続きを決める。
            if kind == after.kind:
                conditions.append(
                    or_(at < after.at, and_(at == after.at, model.id < after.id))
                )
            else:
                same_time = kind < after.kind
                conditions.append(at <= after.at if same_time else at < after.at)
        return (
            db.execute(
                select(
                    model.id.label("change_id"),
                    at.label("changed_at"),
                    *(
                        column.label(name)
                        for name, column in zip(names, columns, strict=True)
                    ),
                )
                .where(*conditions)
                .order_by(at.desc(), model.id.desc())
                .limit(limit)
            )
            .mappings()
            .all()
        )

    def oldest_change(self, db: Session, project_id: int, kind: str):
        """記録が始まる日時。これより前の変更は取得できない。"""
        _, at, _, scope = self._change_source(kind, project_id)
        return db.scalar(select(func.min(at)).where(*scope))

    def user_names(self, db: Session, ids: set[int]) -> dict[int, str]:
        """記録に表示する名前だけを読む。"""
        if not ids:
            return {}
        return {
            user_id: name
            for user_id, name in db.execute(
                select(User.id, User.name).where(User.id.in_(ids))
            )
        }
