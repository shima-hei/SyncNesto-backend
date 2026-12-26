"""廃止した未決事項（requirement_open_issues）を、移行先のQ&Aから引く（OI-003）。

承認・変更履歴・レビューコメント・関連付け・通知・MCPで ``open_issue`` を対象にした
過去の記録は書き換えない。旧IDは ``qa_items.legacy_open_issue_id`` に、表示に必要な
元のコードと要件定義書IDは ``legacy_open_issue_code``・``legacy_document_id`` に残す。
旧IDを対象にした新しい記録（コメント・関連・承認）は受け付けない。
"""

from typing import Any

from sqlalchemy import ColumnElement, and_, select, true
from sqlalchemy.orm import Session

from app.models.qa import QaItem, QaItemLink

# 未決事項の状態とQ&Aの状態の対応（OI-002）。MCPのopen_issue互換で使う。
OPEN_ISSUE_TO_QA_STATUS = {
    "open": "awaiting_answer",
    "in_review": "awaiting_confirmation",
    "resolved": "resolved",
    "closed": "withdrawn",
}
QA_TO_OPEN_ISSUE_STATUS = {qa: issue for issue, qa in OPEN_ISSUE_TO_QA_STATUS.items()}

# MCPの互換。open_issueのフィールド名とQ&Aの列の対応。
OPEN_ISSUE_FIELD_TO_QA = {
    "title": "title",
    "description": "question",
    "resolution": "answer",
}
OPEN_ISSUE_FIELD_LABELS = {
    "title": "件名",
    "description": "質問内容",
    "resolution": "回答内容",
}


def _visible(db: Session) -> ColumnElement[bool]:
    """ゲスト種別の閲覧者には、Q&Aと同じ公開範囲を適用する。"""
    if not db.info.get("viewer_is_guest"):
        return true()
    return and_(QaItem.visibility == "customer", QaItem.deleted_at.is_(None))


def legacy_qa_item(db: Session, issue_id: int, *, lock: bool = False) -> QaItem | None:
    """旧未決事項IDの移行先Q&A（削除済みを含む）。"""
    statement = select(QaItem).where(
        QaItem.legacy_open_issue_id == issue_id, _visible(db)
    )
    if lock:
        statement = statement.with_for_update(of=QaItem)
    return db.scalar(statement)


def legacy_qa_items(db: Session, issue_ids: list[int]) -> dict[int, QaItem]:
    """旧未決事項IDごとの移行先Q&A（削除済みを含む）。"""
    if not issue_ids:
        return {}
    return {
        item.legacy_open_issue_id: item
        for item in db.scalars(
            select(QaItem).where(
                QaItem.legacy_open_issue_id.in_(issue_ids), _visible(db)
            )
        )
        if item.legacy_open_issue_id is not None
    }


def related_requirement_id(db: Session, item: QaItem) -> int | None:
    """移行時に関連付けた要件（元の未決事項の関連要件）。"""
    target_id = db.scalar(
        select(QaItemLink.target_id)
        .where(
            QaItemLink.qa_item_id == item.id,
            QaItemLink.target_kind == "requirement",
            QaItemLink.container_id == item.legacy_document_id,
        )
        .order_by(QaItemLink.id)
        .limit(1)
    )
    return int(target_id) if target_id and target_id.isdigit() else None


def open_issue_view(
    db: Session, item: QaItem, *, guest: bool = False
) -> dict[str, Any]:
    """移行先Q&Aの現在値を、MCPのopen_issueの形で返す。

    IDとコードは元の未決事項のまま、versionはQ&Aのversionを返す。
    ゲスト種別には、Q&Aの表示と同じく社内向けの項目を伏せる。
    """
    return {
        "id": item.legacy_open_issue_id,
        "document_id": item.legacy_document_id
        if guest
        else item.requirement_document_id or item.legacy_document_id,
        "related_requirement_id": related_requirement_id(db, item),
        "issue_code": item.legacy_open_issue_code,
        "title": item.title,
        "description": item.question or None,
        "impact_scope": None if guest else item.impact_scope,
        "assignee_id": item.answerer_id,
        "due_date": item.due_date,
        "status": QA_TO_OPEN_ISSUE_STATUS[item.status],
        "resolution": item.answer,
        "blocks_approval": False if guest else item.blocks_approval,
        "version": item.version,
        "created_by": item.created_by,
        "updated_by": item.updated_by,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "migrated_qa_id": item.id,
        "migrated_qa_code": item.qa_code,
    }
