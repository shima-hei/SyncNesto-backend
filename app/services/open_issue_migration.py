"""未決事項をQ&Aへ移す（未決事項統合の段階2、OI-002）。

移行は利用者の了承を得てから管理スクリプトで行う（Q-04）。この処理は次を守る。

- 移行先のQ&Aは顧客公開にする（ゲストにも従来どおり見えるようにするため）。
- 元の未決事項は書き換えない。承認・変更履歴・レビューコメント・関連付けが
  ``open_issue`` を対象にした過去の記録は、元の行を読み取り専用で残して参照させる。
- Q&A側に ``legacy_open_issue_id`` を持たせ、移行済みの未決事項は一覧・件数・
  承認判定・出力から外し、移行先のQ&Aとして数える。
- 試行（dry-run）は同じ処理を実行してからtransactionを戻す。照合表は本移行と同じ形。
- ロールバックは移行で作ったQ&Aを消し、移行後に変わった内容は元の未決事項へ書き戻す。
  移行後にコメント・関連などが増えたQ&Aは、``force`` を指定しない限り戻さない。
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Integer, Select, String, and_, cast, delete, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError
from app.models.notification import Notification, NotificationTargetType
from app.models.project import Project
from app.models.qa import (
    QA_OPEN_STATUSES,
    QaChangeLog,
    QaComment,
    QaItem,
    QaItemLink,
)
from app.models.requirement import RequirementDocument, RequirementOpenIssue
from app.models.todo import TodoLink
from app.models.user import User, UserType
from app.repositories.comment_mention import CommentMentionRepository
from app.repositories.qa import QA_MIGRATED_EVENT, QaRepository
from app.repositories.requirement_open_issue import unmigrated_open_issue
from app.services.audit_log import AuditLogService

# 仕様（OI-002）の状態対応。未着手→回答待ち、検討中→確認待ち、解決済み→解決済み、
# クローズ→取り下げ。
OPEN_ISSUE_TO_QA_STATUS = {
    "open": "awaiting_answer",
    "in_review": "awaiting_confirmation",
    "resolved": "resolved",
    "closed": "withdrawn",
}
QA_TO_OPEN_ISSUE_STATUS = {qa: issue for issue, qa in OPEN_ISSUE_TO_QA_STATUS.items()}
# 移行先Q&Aの公開範囲。未決事項は要件定義書を見られるゲストにも見えていたため。
MIGRATED_VISIBILITY = "customer"
WITHDRAWN_REASON = "未決事項のクローズから移行しました"
MIGRATION_REASON = "未決事項から移行しました"


@dataclass(frozen=True)
class MigrationScope:
    """移行の対象範囲。指定がなければ全体。"""

    tenant_id: int | None = None
    project_id: int | None = None
    document_id: int | None = None
    # 削除済みの未決事項と、ごみ箱にある要件定義書の未決事項も、削除済みのQ&Aとして
    # 移す。旧テーブルの廃止（OI-003）の前に、全行の対応を作るために使う。
    include_deleted: bool = False

    def apply(self, statement: Select) -> Select:
        if self.tenant_id is not None:
            statement = statement.where(Project.tenant_id == self.tenant_id)
        if self.project_id is not None:
            statement = statement.where(Project.id == self.project_id)
        if self.document_id is not None:
            statement = statement.where(RequirementDocument.id == self.document_id)
        return statement


@dataclass
class MigrationResult:
    """照合表。試行・本移行・ロールバックで同じ形を返す。"""

    mode: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    blocking: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "count": len(self.rows),
            "status_mapping": dict(
                Counter(
                    f"{row['status_from']}->{row['status_to']}" for row in self.rows
                )
            ),
            "warnings": sum(len(row.get("warnings", [])) for row in self.rows),
            "blocking_changes": [row for row in self.blocking if row["changed"]],
            "conflicts": len(self.conflicts),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary(),
            "rows": self.rows,
            "blocking": self.blocking,
            "conflicts": self.conflicts,
        }


class OpenIssueMigration:
    """未決事項からQ&Aへの移行・照合・ロールバック。"""

    def __init__(self) -> None:
        self.qa = QaRepository()
        self.audit = AuditLogService()

    # ---- 事前報告（Q-04） ----

    def report(self, db: Session, scope: MigrationScope) -> dict[str, Any]:
        """移行前の件数と状態の分布、承認を止めなくなる未決事項を返す。何も変えない。"""
        issues = self._candidates(db, scope)
        statuses = Counter(issue.status for issue in issues)
        closed_blocking = [
            self._describe(document, project, issue)
            for issue, document, project in self._with_documents(db, issues)
            if issue.status == "closed"
            and issue.blocks_approval
            and issue.deleted_at is None
            and document.deleted_at is None
        ]
        # 削除済み・ごみ箱の文書の未決事項で、まだ移していないもの。旧テーブルの廃止
        # （OI-003）の前に --include-deleted で移す必要がある。
        everything = self._candidates(
            db,
            MigrationScope(
                tenant_id=scope.tenant_id,
                project_id=scope.project_id,
                document_id=scope.document_id,
                include_deleted=True,
            ),
        )
        return {
            "count": len(issues),
            "statuses": dict(statuses),
            "unknown_statuses": sorted(
                status for status in statuses if status not in OPEN_ISSUE_TO_QA_STATUS
            ),
            "blocks_approval": sum(1 for issue in issues if issue.blocks_approval),
            # 現行の判定は解決済み以外を未解決とするため、クローズも承認を止めている。
            # 移行後は取り下げとなり承認を止めなくなる。
            "closed_blocking_approval": closed_blocking,
            "documents": len({issue.document_id for issue in issues}),
            "deleted_remaining": len(everything) - len(issues)
            if not scope.include_deleted
            else sum(1 for issue in issues if issue.deleted_at is not None),
        }

    # ---- 移行 ----

    def migrate(
        self,
        db: Session,
        scope: MigrationScope,
        *,
        actor_id: int | None,
        dry_run: bool,
    ) -> MigrationResult:
        """対象の未決事項をQ&Aへ移す。``dry_run`` では最後にtransactionを戻す。"""
        result = MigrationResult(mode="dry-run" if dry_run else "apply")
        try:
            issues = self._candidates(db, scope, lock=True)
            unknown = sorted(
                {
                    issue.status
                    for issue in issues
                    if issue.status not in OPEN_ISSUE_TO_QA_STATUS
                }
            )
            if unknown:
                raise BadRequestError(
                    f"対応の決まっていない状態があります：{', '.join(unknown)}"
                )
            before = self._blocking(db, issues)
            eligible = self._eligible_answerers(db, issues)
            for issue, document, project in self._with_documents(db, issues):
                result.rows.append(
                    self._migrate_one(
                        db, issue, document, project, eligible, actor_id=actor_id
                    )
                )
            db.flush()
            result.blocking = self._compare_blocking(db, before)
            self._verify(db, result.rows)
            if dry_run:
                db.rollback()
            else:
                db.commit()
        except Exception:
            db.rollback()
            raise
        return result

    def _migrate_one(
        self,
        db: Session,
        issue: RequirementOpenIssue,
        document: RequirementDocument,
        project: Project,
        eligible: set[tuple[int, int]],
        *,
        actor_id: int | None,
    ) -> dict[str, Any]:
        status = OPEN_ISSUE_TO_QA_STATUS[issue.status]
        warnings: list[str] = []
        answerer_id = issue.assignee_id
        if answerer_id is not None and (project.id, answerer_id) not in eligible:
            warnings.append(
                "担当者が案件の社内メンバーでないため、回答者を未割り当てにしました"
            )
            answerer_id = None
        answered = status in ("awaiting_confirmation", "resolved") and bool(
            issue.resolution
        )
        item = QaItem(
            project_id=project.id,
            qa_code=self.qa.next_code(db, project.id),
            title=issue.title,
            question=issue.description or "",
            status=status,
            # 利用者の決定（2026-12-20）：ゲストにも従来どおり見えるよう顧客公開にする。
            visibility=MIGRATED_VISIBILITY,
            asker_id=issue.created_by,
            answerer_id=answerer_id,
            due_date=issue.due_date,
            answer=issue.resolution,
            answered_by=answerer_id if answered else None,
            answered_at=issue.updated_at if answered else None,
            resolved_by=issue.updated_by if status == "resolved" else None,
            resolved_at=issue.updated_at if status == "resolved" else None,
            withdrawn_by=issue.updated_by if status == "withdrawn" else None,
            withdrawn_at=issue.updated_at if status == "withdrawn" else None,
            withdrawn_reason=WITHDRAWN_REASON if status == "withdrawn" else None,
            requirement_document_id=document.id,
            blocks_approval=issue.blocks_approval,
            impact_scope=issue.impact_scope,
            legacy_open_issue_id=issue.id,
            created_by=issue.created_by,
            updated_by=issue.updated_by,
            created_at=issue.created_at,
            updated_at=issue.updated_at,
            # 削除済み（文書ごとごみ箱にあるものを含む）は削除済みのQ&Aにする。
            deleted_at=issue.deleted_at or document.deleted_at,
        )
        db.add(item)
        db.flush()
        if issue.related_requirement_id is not None:
            db.add(
                QaItemLink(
                    project_id=project.id,
                    qa_item_id=item.id,
                    target_kind="requirement",
                    target_id=str(issue.related_requirement_id),
                    container_id=document.id,
                    created_by=actor_id,
                )
            )
        source = {
            "id": issue.id,
            "issue_code": issue.issue_code,
            "document_id": document.id,
        }
        db.add(
            QaChangeLog(
                qa_item_id=item.id,
                action="created",
                new_value={
                    "qa_code": item.qa_code,
                    "title": item.title,
                    "legacy_open_issue": source,
                },
                reason=MIGRATION_REASON,
                guest_visible=False,
                changed_by=actor_id,
            )
        )
        self.audit.record(
            db,
            event_type=QA_MIGRATED_EVENT,
            tenant_id=project.tenant_id,
            actor_user_id=actor_id,
            project_id=project.id,
            resource_type="qa_item",
            resource_id=item.id,
            metadata={**source, "qa_code": item.qa_code},
            commit=False,
            defer_flush=True,
        )
        return {
            "project_id": project.id,
            "document_id": document.id,
            "document_title": document.title,
            "issue_id": issue.id,
            "issue_code": issue.issue_code,
            "qa_id": item.id,
            "qa_code": item.qa_code,
            "status_from": issue.status,
            "status_to": status,
            "blocks_approval": issue.blocks_approval,
            "warnings": warnings,
        }

    def _verify(self, db: Session, rows: list[dict[str, Any]]) -> None:
        """件数と内容の照合。食い違いがあれば移行を止める。"""
        if not rows:
            return
        issues = {
            issue.id: issue
            for issue in db.scalars(
                select(RequirementOpenIssue).where(
                    RequirementOpenIssue.id.in_([row["issue_id"] for row in rows])
                )
            )
        }
        items = {
            item.legacy_open_issue_id: item
            for item in db.scalars(
                select(QaItem).where(QaItem.legacy_open_issue_id.in_(list(issues)))
            )
        }
        mismatches = []
        for issue_id, issue in issues.items():
            item = items.get(issue_id)
            if item is None or (
                item.title,
                item.question,
                item.answer,
                item.status,
                item.due_date,
                item.impact_scope,
                item.blocks_approval,
                item.requirement_document_id,
            ) != (
                issue.title,
                issue.description or "",
                issue.resolution,
                OPEN_ISSUE_TO_QA_STATUS[issue.status],
                issue.due_date,
                issue.impact_scope,
                issue.blocks_approval,
                issue.document_id,
            ):
                mismatches.append(issue.issue_code)
        if len(items) != len(rows) or mismatches:
            raise RuntimeError(f"照合が一致しません：{mismatches}")

    # ---- ロールバック ----

    def rollback(
        self,
        db: Session,
        scope: MigrationScope,
        *,
        actor_id: int | None,
        force: bool,
        dry_run: bool,
    ) -> MigrationResult:
        """移行で作ったQ&Aを消し、未決事項を移行前の扱いへ戻す。

        移行後に変わった項目（状態・回答など）は元の未決事項へ書き戻す。コメント・
        関連・ToDoなどQ&Aにしかない記録が増えていれば、``force`` がない限り中止する。
        """
        result = MigrationResult(mode="rollback-dry-run" if dry_run else "rollback")
        try:
            pairs = list(
                db.execute(
                    scope.apply(
                        select(QaItem, RequirementOpenIssue)
                        .join(
                            RequirementOpenIssue,
                            RequirementOpenIssue.id == QaItem.legacy_open_issue_id,
                        )
                        .join(
                            RequirementDocument,
                            RequirementDocument.id == RequirementOpenIssue.document_id,
                        )
                        .join(Project, Project.id == RequirementDocument.project_id)
                    )
                    .order_by(QaItem.project_id, QaItem.id)
                    .with_for_update(of=[QaItem, RequirementOpenIssue])
                ).tuples()
            )
            items = [item for item, _ in pairs]
            activity = self._activity(db, items)
            result.conflicts = [
                {
                    "qa_id": item.id,
                    "qa_code": item.qa_code,
                    "issue_code": issue.issue_code,
                    "activity": activity[item.id],
                }
                for item, issue in pairs
                if activity[item.id]
            ]
            if result.conflicts and not force:
                raise BadRequestError(
                    "移行後にQ&Aへ記録が増えています。内容を確認し、"
                    "戻す場合は --force を指定してください"
                )
            now = datetime.now(UTC)
            for item, issue in pairs:
                written_back = self._write_back(item, issue, actor_id, now)
                result.rows.append(
                    {
                        "project_id": item.project_id,
                        "document_id": issue.document_id,
                        "issue_id": issue.id,
                        "issue_code": issue.issue_code,
                        "qa_id": item.id,
                        "qa_code": item.qa_code,
                        "status_from": item.status,
                        "status_to": issue.status,
                        "written_back": written_back,
                        "warnings": [],
                    }
                )
            self._purge(db, [item.id for item in items])
            if dry_run:
                db.rollback()
            else:
                db.commit()
        except Exception:
            db.rollback()
            raise
        return result

    def _write_back(
        self,
        item: QaItem,
        issue: RequirementOpenIssue,
        actor_id: int | None,
        now: datetime,
    ) -> list[str]:
        """移行後にQ&Aで変わった項目だけを未決事項へ戻す。"""
        values = {
            "title": item.title,
            "description": item.question or None,
            "resolution": item.answer,
            "status": QA_TO_OPEN_ISSUE_STATUS[item.status],
            "due_date": item.due_date,
            "impact_scope": item.impact_scope,
            "blocks_approval": item.blocks_approval,
        }
        if item.answerer_id is not None:
            # 移行時に回答者を外した場合（担当者が対象外）は元の担当者を残す。
            values["assignee_id"] = item.answerer_id
        # 別の要件定義書へ付け替えたQ&Aも、元の文書の未決事項として内容だけ戻す。
        changed = [
            name
            for name, value in values.items()
            if getattr(issue, name) != value
            and not (name == "description" and not getattr(issue, name) and not value)
        ]
        if item.deleted_at is not None and issue.deleted_at is None:
            issue.deleted_at = item.deleted_at
            changed.append("deleted_at")
        for name in changed:
            if name != "deleted_at":
                setattr(issue, name, values[name])
        if changed:
            issue.version += 1
            issue.updated_by = actor_id
            issue.updated_at = now
        return changed

    def _activity(self, db: Session, items: list[QaItem]) -> dict[int, list[str]]:
        """移行後にQ&Aだけに増えた記録（戻すと失われるもの）。"""
        ids = [item.id for item in items]
        found: dict[int, list[str]] = {identifier: [] for identifier in ids}
        if not ids:
            return found

        def add(label: str, statement) -> None:
            for identifier, count in db.execute(statement):
                if count:
                    found[identifier].append(f"{label}{count}件")

        add(
            "コメント",
            select(QaComment.qa_item_id, func.count())
            .where(QaComment.qa_item_id.in_(ids))
            .group_by(QaComment.qa_item_id),
        )
        for item in items:
            if item.visibility == "internal":
                # 未決事項には公開範囲がなく、戻すと社内限定の指定が失われる。
                found[item.id].append("社内限定の指定")
        add(
            "履歴",
            select(QaChangeLog.qa_item_id, func.count() - 1)
            .where(QaChangeLog.qa_item_id.in_(ids))
            .group_by(QaChangeLog.qa_item_id),
        )
        migrated_link = and_(
            QaItemLink.target_kind == "requirement",
            QaItemLink.relation_type == "related",
            QaItemLink.target_id
            == cast(RequirementOpenIssue.related_requirement_id, String),
        )
        add(
            "関連",
            select(QaItemLink.qa_item_id, func.count())
            .join(QaItem, QaItem.id == QaItemLink.qa_item_id)
            .join(
                RequirementOpenIssue,
                RequirementOpenIssue.id == QaItem.legacy_open_issue_id,
            )
            .where(QaItemLink.qa_item_id.in_(ids), ~migrated_link)
            .group_by(QaItemLink.qa_item_id),
        )
        add(
            "ToDoの関連",
            select(cast(TodoLink.target_id, Integer), func.count())
            .where(
                TodoLink.target_kind == "qa_item",
                TodoLink.target_id.in_([str(identifier) for identifier in ids]),
            )
            .group_by(TodoLink.target_id),
        )
        return found

    def _purge(self, db: Session, ids: list[int]) -> None:
        if not ids:
            return
        db.execute(
            delete(Notification).where(
                Notification.target_type == NotificationTargetType.QA_ITEM.value,
                Notification.target_id.in_([str(identifier) for identifier in ids]),
            )
        )
        db.execute(
            delete(TodoLink).where(
                TodoLink.target_kind == "qa_item",
                TodoLink.target_id.in_([str(identifier) for identifier in ids]),
            )
        )
        replies = select(QaComment.id).where(
            QaComment.qa_item_id.in_(ids), QaComment.parent_comment_id.is_not(None)
        )
        db.execute(delete(QaComment).where(QaComment.id.in_(replies)))
        db.execute(delete(QaComment).where(QaComment.qa_item_id.in_(ids)))
        db.execute(delete(QaChangeLog).where(QaChangeLog.qa_item_id.in_(ids)))
        db.execute(delete(QaItemLink).where(QaItemLink.qa_item_id.in_(ids)))
        db.execute(delete(QaItem).where(QaItem.id.in_(ids)))
        db.flush()

    # ---- 補助 ----

    def _candidates(
        self, db: Session, scope: MigrationScope, *, lock: bool = False
    ) -> list[RequirementOpenIssue]:
        statement = scope.apply(
            select(RequirementOpenIssue)
            .join(
                RequirementDocument,
                RequirementDocument.id == RequirementOpenIssue.document_id,
            )
            .join(Project, Project.id == RequirementDocument.project_id)
            .where(
                unmigrated_open_issue(),
                *(
                    ()
                    if scope.include_deleted
                    else (
                        RequirementOpenIssue.deleted_at.is_(None),
                        RequirementDocument.deleted_at.is_(None),
                    )
                ),
            )
        ).order_by(
            RequirementDocument.project_id,
            RequirementOpenIssue.document_id,
            RequirementOpenIssue.id,
        )
        if lock:
            statement = statement.with_for_update(of=RequirementOpenIssue)
        return list(db.scalars(statement))

    def _with_documents(self, db: Session, issues: list[RequirementOpenIssue]):
        document_ids = {issue.document_id for issue in issues}
        if not document_ids:
            return []
        documents = {
            document.id: (document, project)
            for document, project in db.execute(
                select(RequirementDocument, Project)
                .join(Project, Project.id == RequirementDocument.project_id)
                .where(RequirementDocument.id.in_(document_ids))
            ).tuples()
        }
        return [(issue, *documents[issue.document_id]) for issue in issues]

    def _describe(
        self,
        document: RequirementDocument,
        project: Project,
        issue: RequirementOpenIssue,
    ) -> dict[str, Any]:
        return {
            "tenant_id": project.tenant_id,
            "project_id": project.id,
            "project_name": project.name,
            "document_id": document.id,
            "document_title": document.title,
            "issue_id": issue.id,
            "issue_code": issue.issue_code,
            "title": issue.title,
        }

    def _eligible_answerers(
        self, db: Session, issues: list[RequirementOpenIssue]
    ) -> set[tuple[int, int]]:
        """(案件ID, ユーザーID) のうち、Q&Aの回答者にできる社内メンバー（Q-03）。"""
        project_ids = {project.id for _, _, project in self._with_documents(db, issues)}
        eligible: set[tuple[int, int]] = set()
        for project_id in project_ids:
            users = (
                CommentMentionRepository()
                .eligible_users(db, project_id, "qa:read")
                .filter(User.user_type == UserType.INTERNAL)
                .with_entities(User.id)
            )
            eligible.update((project_id, user_id) for (user_id,) in users)
        return eligible

    def _blocking(
        self, db: Session, issues: list[RequirementOpenIssue]
    ) -> dict[int, int]:
        """要件定義書ごとの、承認を止めている件数（未決事項とQ&Aの合計）。"""
        document_ids = sorted({issue.document_id for issue in issues})
        return {
            document_id: self._blocking_count(db, document_id)
            for document_id in document_ids
        }

    def _blocking_count(self, db: Session, document_id: int) -> int:
        issues = db.scalar(
            select(func.count()).where(
                RequirementOpenIssue.document_id == document_id,
                RequirementOpenIssue.deleted_at.is_(None),
                RequirementOpenIssue.blocks_approval.is_(True),
                RequirementOpenIssue.status != "resolved",
                unmigrated_open_issue(),
            )
        )
        items = db.scalar(
            select(func.count()).where(
                QaItem.requirement_document_id == document_id,
                QaItem.deleted_at.is_(None),
                QaItem.blocks_approval.is_(True),
                QaItem.status.in_(QA_OPEN_STATUSES),
            )
        )
        return (issues or 0) + (items or 0)

    def _compare_blocking(
        self, db: Session, before: dict[int, int]
    ) -> list[dict[str, Any]]:
        rows = []
        for document_id, count in before.items():
            after = self._blocking_count(db, document_id)
            rows.append(
                {
                    "document_id": document_id,
                    "before": count,
                    "after": after,
                    "changed": count != after,
                }
            )
        return rows


# MCPの互換（OI-002）。open_issueのフィールド名とQ&Aの列の対応。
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


def migrated_qa_item(
    db: Session, issue_id: int, *, lock: bool = False
) -> QaItem | None:
    """移行先のQ&A（削除済みを含む）。移行していなければNone。"""
    statement = select(QaItem).where(QaItem.legacy_open_issue_id == issue_id)
    if lock:
        statement = statement.with_for_update(of=QaItem)
    return db.scalar(statement)


def open_issue_view(
    issue: RequirementOpenIssue, item: QaItem, *, guest: bool = False
) -> dict[str, Any]:
    """移行済みの未決事項を、移行先Q&Aの現在値で未決事項の形に戻して返す。

    IDとコードは元の未決事項のまま、versionはQ&Aのversionを返す。
    ゲスト種別には、Q&Aの表示と同じく社内向けの項目を伏せる。
    """
    return {
        "id": issue.id,
        "document_id": issue.document_id
        if guest
        else item.requirement_document_id or issue.document_id,
        "related_requirement_id": issue.related_requirement_id,
        "issue_code": issue.issue_code,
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
