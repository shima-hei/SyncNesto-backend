"""要件定義Repositoryを定義するモジュール。"""

from datetime import UTC, date, datetime

from sqlalchemy import ColumnElement, Select, exists, or_, select, text, true
from sqlalchemy.orm import Session

from app.models.qa import QaItem
from app.models.requirement import (
    RequirementOpenIssue,
)
from app.schemas.requirement import (
    RequirementOpenIssueCreate,
    RequirementOpenIssueUpdate,
)


def unmigrated_open_issue() -> ColumnElement[bool]:
    """Q&Aへ移行していない未決事項だけを残す条件（OI-002）。

    移行済みの未決事項は過去の記録として読み取り専用で残し、一覧・件数・承認判定・
    出力では移行先のQ&Aとして数える。移行先のQ&Aを削除しても元の未決事項は戻さない。
    """
    return ~exists().where(QaItem.legacy_open_issue_id == RequirementOpenIssue.id)


def guest_hidden_open_issue_ids() -> Select[tuple[int | None]]:
    """移行先のQ&Aが社内限定か削除済みで、ゲスト種別に見せない未決事項のID。"""
    return select(QaItem.legacy_open_issue_id).where(
        QaItem.legacy_open_issue_id.is_not(None),
        or_(QaItem.visibility != "customer", QaItem.deleted_at.is_not(None)),
    )


def visible_open_issue(db: Session) -> ColumnElement[bool]:
    """ゲスト種別の閲覧者には、移行先のQ&Aと同じ公開範囲を適用する。"""
    if not db.info.get("viewer_is_guest"):
        return true()
    return RequirementOpenIssue.id.not_in(guest_hidden_open_issue_ids())


class RequirementOpenIssueRepository:
    """RequirementOpenIssueテーブルへのデータアクセス処理を提供する。"""

    def migrated_qa_items(self, db: Session, issue_ids: list[int]) -> dict[int, QaItem]:
        """未決事項IDごとの移行先Q&A（削除済みを含む）。"""
        if not issue_ids:
            return {}
        return {
            item.legacy_open_issue_id: item
            for item in db.scalars(
                select(QaItem).where(QaItem.legacy_open_issue_id.in_(issue_ids))
            )
            if item.legacy_open_issue_id is not None
        }

    def create(
        self,
        db: Session,
        *,
        issue_in: RequirementOpenIssueCreate,
        actor_id: int | None = None,
        commit: bool = True,
    ) -> RequirementOpenIssue:
        """未決事項を作成する。"""
        issue = RequirementOpenIssue(
            document_id=issue_in.document_id,
            related_requirement_id=issue_in.related_requirement_id,
            issue_code=issue_in.issue_code,
            title=issue_in.title,
            description=issue_in.description,
            impact_scope=issue_in.impact_scope,
            assignee_id=issue_in.assignee_id,
            due_date=issue_in.due_date,
            status=issue_in.status,
            resolution=issue_in.resolution,
            blocks_approval=issue_in.blocks_approval,
            created_by=actor_id,
            updated_by=actor_id,
        )
        db.add(issue)
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(issue)
        return issue

    def get_by_id(self, db: Session, issue_id: int) -> RequirementOpenIssue | None:
        """idに一致する未決事項を取得する。"""
        return (
            db.query(RequirementOpenIssue)
            .filter(
                RequirementOpenIssue.id == issue_id,
                RequirementOpenIssue.deleted_at.is_(None),
                visible_open_issue(db),
            )
            .first()
        )

    def list_by_ids(
        self,
        db: Session,
        issue_ids: list[int],
    ) -> list[RequirementOpenIssue]:
        """id一覧に一致する未決事項一覧を取得する。"""
        if not issue_ids:
            return []

        return (
            db.query(RequirementOpenIssue)
            .filter(
                RequirementOpenIssue.id.in_(issue_ids),
                RequirementOpenIssue.deleted_at.is_(None),
                visible_open_issue(db),
            )
            .order_by(RequirementOpenIssue.id)
            .all()
        )

    def get_by_document_issue_code(
        self,
        db: Session,
        *,
        document_id: int,
        issue_code: str,
    ) -> RequirementOpenIssue | None:
        """document_id/issue_codeに一致する未決事項を取得する。"""
        return (
            db.query(RequirementOpenIssue)
            .filter(
                RequirementOpenIssue.document_id == document_id,
                RequirementOpenIssue.issue_code == issue_code,
                RequirementOpenIssue.deleted_at.is_(None),
            )
            .first()
        )

    def get_max_auto_issue_number(self, db: Session, document_id: int) -> int:
        """要件定義書内の自動採番未決事項ID最大番号を取得する。

        Args:
            db: DBセッション。
            document_id: 採番対象の要件定義書ID。

        Returns:
            `ISSUE-001` 形式の最大番号。存在しない場合は0。
        """
        result = db.execute(
            text(
                """
                SELECT COALESCE(
                    MAX(CAST(substring(issue_code from '^ISSUE-(\\d+)$') AS INTEGER)),
                    0
                )
                FROM requirement_open_issues
                WHERE document_id = :document_id
                  AND issue_code ~ '^ISSUE-[0-9]+$'
                """
            ),
            {"document_id": document_id},
        ).scalar_one()
        return int(result)

    def list_paginated(
        self,
        db: Session,
        *,
        document_ids: list[int],
        page: int,
        page_size: int,
        q: str | None = None,
        status: str | None = None,
        resolved: bool | None = None,
        assignee_id: int | None = None,
        due_date_from: date | None = None,
        due_date_to: date | None = None,
        related_requirement_id: int | None = None,
    ) -> tuple[list[RequirementOpenIssue], int]:
        """指定要件定義書群の未決事項一覧をページング付きで取得する。"""
        query = db.query(RequirementOpenIssue).filter(
            RequirementOpenIssue.document_id.in_(document_ids),
            RequirementOpenIssue.deleted_at.is_(None),
            unmigrated_open_issue(),
        )
        if q:
            like_pattern = f"%{q}%"
            query = query.filter(
                or_(
                    RequirementOpenIssue.issue_code.ilike(like_pattern),
                    RequirementOpenIssue.title.ilike(like_pattern),
                    RequirementOpenIssue.description.ilike(like_pattern),
                )
            )
        if status is not None:
            query = query.filter(RequirementOpenIssue.status == status)
        if resolved is not None:
            is_resolved = RequirementOpenIssue.status == "resolved"
            query = query.filter(is_resolved if resolved else ~is_resolved)
        if assignee_id is not None:
            query = query.filter(RequirementOpenIssue.assignee_id == assignee_id)
        if due_date_from is not None:
            query = query.filter(RequirementOpenIssue.due_date >= due_date_from)
        if due_date_to is not None:
            query = query.filter(RequirementOpenIssue.due_date <= due_date_to)
        if related_requirement_id is not None:
            query = query.filter(
                RequirementOpenIssue.related_requirement_id == related_requirement_id
            )

        total = query.count()
        issues = (
            query.order_by(RequirementOpenIssue.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return issues, total

    def list_by_document(
        self,
        db: Session,
        document_id: int,
    ) -> list[RequirementOpenIssue]:
        """指定要件定義書の未決事項一覧を取得する。"""
        return (
            db.query(RequirementOpenIssue)
            .filter(
                RequirementOpenIssue.document_id == document_id,
                RequirementOpenIssue.deleted_at.is_(None),
                unmigrated_open_issue(),
            )
            .order_by(RequirementOpenIssue.id)
            .all()
        )

    def update(
        self,
        db: Session,
        *,
        issue: RequirementOpenIssue,
        issue_in: RequirementOpenIssueUpdate,
        actor_id: int | None = None,
        commit: bool = True,
    ) -> RequirementOpenIssue:
        """未決事項を更新する。"""
        if issue_in.blocks_approval is not None:
            issue.blocks_approval = issue_in.blocks_approval
        for field in (
            "related_requirement_id",
            "title",
            "description",
            "impact_scope",
            "assignee_id",
            "due_date",
            "status",
            "resolution",
        ):
            if field in issue_in.model_fields_set:
                setattr(issue, field, getattr(issue_in, field))
        if actor_id is not None:
            issue.updated_by = actor_id
        issue.version += 1

        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(issue)
        return issue

    def mark_promoted(
        self,
        db: Session,
        *,
        issue: RequirementOpenIssue,
        requirement_id: int,
        resolution: str | None,
        actor_id: int | None = None,
    ) -> RequirementOpenIssue:
        """未決事項を要件へ昇格済みにする。"""
        issue.related_requirement_id = requirement_id
        issue.status = "resolved"
        if resolution is not None:
            issue.resolution = resolution
        if actor_id is not None:
            issue.updated_by = actor_id
        issue.version += 1

        db.commit()
        db.refresh(issue)
        return issue

    def soft_delete(
        self,
        db: Session,
        *,
        issue: RequirementOpenIssue,
        actor_id: int | None = None,
    ) -> RequirementOpenIssue:
        """未決事項を論理削除する。"""
        issue.deleted_at = datetime.now(UTC)
        if actor_id is not None:
            issue.updated_by = actor_id
        db.commit()
        db.refresh(issue)
        return issue
