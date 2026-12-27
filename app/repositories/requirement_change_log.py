"""要件定義Repositoryを定義するモジュール。"""

from datetime import datetime

from sqlalchemy import ColumnElement, String, and_, cast, false, func, or_
from sqlalchemy.orm import Query, Session

from app.models.qa import QaItem
from app.models.requirement import (
    RequirementChangeLog,
)
from app.repositories.requirement_open_issue import guest_hidden_open_issue_ids


def of_guest_hidden_open_issue() -> ColumnElement[bool]:
    """ゲスト種別に見せない未決事項と、そのコメントの履歴。

    コメントの履歴は、保存時の値に含まれるコメント先で判定する。
    """
    hidden = guest_hidden_open_issue_ids()
    codes = hidden.with_only_columns(cast(QaItem.legacy_open_issue_id, String))
    comments = [
        func.coalesce(
            and_(
                value["target_type"].as_string() == "open_issue",
                value["target_id"].as_string().in_(codes),
            ),
            false(),
        )
        for value in (RequirementChangeLog.old_value, RequirementChangeLog.new_value)
    ]
    return or_(
        and_(
            RequirementChangeLog.target_type == "open_issue",
            RequirementChangeLog.target_id.in_(hidden),
        ),
        and_(RequirementChangeLog.target_type == "comment", or_(*comments)),
    )


class RequirementChangeLogRepository:
    """RequirementChangeLogテーブルへのデータアクセス処理を提供する。"""

    def create(
        self,
        db: Session,
        *,
        target_type: str,
        target_id: int,
        action: str,
        document_id: int | None = None,
        field_name: str | None = None,
        old_value: dict | None = None,
        new_value: dict | None = None,
        reason: str | None = None,
        changed_by: int | None = None,
        commit: bool = True,
    ) -> RequirementChangeLog:
        """要件定義変更履歴を作成する。"""
        change_log = RequirementChangeLog(
            document_id=document_id,
            target_type=target_type,
            target_id=target_id,
            action=action,
            field_name=field_name,
            old_value=old_value,
            new_value=new_value,
            reason=reason,
            changed_by=changed_by,
        )
        db.add(change_log)
        db.commit() if commit else db.flush()
        db.refresh(change_log)
        return change_log

    def _visible(self, db: Session) -> Query[RequirementChangeLog]:
        """ゲスト種別の閲覧者には、移行先のQ&Aが見えない未決事項の履歴を返さない。"""
        query = db.query(RequirementChangeLog)
        if db.info.get("viewer_is_guest"):
            query = query.filter(~of_guest_hidden_open_issue())
        return query

    def list_paginated(
        self,
        db: Session,
        *,
        page: int,
        page_size: int,
        document_ids: list[int] | None = None,
        document_id: int | None = None,
        target_type: str | None = None,
        target_id: int | None = None,
        action: str | None = None,
        changed_by: int | None = None,
        changed_at_from: datetime | None = None,
        changed_at_to: datetime | None = None,
    ) -> tuple[list[RequirementChangeLog], int]:
        """要件定義変更履歴一覧をページング付きで取得する。"""
        query = self._visible(db)
        if document_ids is not None:
            query = query.filter(RequirementChangeLog.document_id.in_(document_ids))
        if document_id is not None:
            query = query.filter(RequirementChangeLog.document_id == document_id)
        if target_type is not None:
            query = query.filter(RequirementChangeLog.target_type == target_type)
        if target_id is not None:
            query = query.filter(RequirementChangeLog.target_id == target_id)
        if action is not None:
            query = query.filter(RequirementChangeLog.action == action)
        if changed_by is not None:
            query = query.filter(RequirementChangeLog.changed_by == changed_by)
        if changed_at_from is not None:
            query = query.filter(RequirementChangeLog.changed_at >= changed_at_from)
        if changed_at_to is not None:
            query = query.filter(RequirementChangeLog.changed_at <= changed_at_to)

        total = query.count()
        change_logs = (
            query.order_by(RequirementChangeLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return change_logs, total

    def list_by_document(
        self,
        db: Session,
        document_id: int,
    ) -> list[RequirementChangeLog]:
        """指定要件定義書の変更履歴一覧を取得する。"""
        return (
            self._visible(db)
            .filter(RequirementChangeLog.document_id == document_id)
            .order_by(RequirementChangeLog.id)
            .all()
        )
