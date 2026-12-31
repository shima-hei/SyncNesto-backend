"""Q&Aの登録・編集・状態遷移・関連・タスク化/ToDo化の業務ルール。"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    DuplicateResourceError,
    ForbiddenError,
    NotFoundError,
    QaGuestQuestionLimitError,
)
from app.models.notification import NotificationTargetType, NotificationType
from app.models.project import Project
from app.models.qa import QA_OPEN_STATUSES, QaCategory, QaChangeLog, QaItem, QaItemLink
from app.models.requirement import RequirementDocument
from app.models.todo import Todo, TodoLink
from app.models.user import User, UserType
from app.repositories.comment_mention import CommentMentionRepository
from app.repositories.guest_name import mark_guest_names
from app.repositories.qa import QaListFilters, QaRepository
from app.repositories.search import SearchRepository
from app.schemas.qa import (
    QaAccept,
    QaAnswer,
    QaCategoryRead,
    QaItemCreate,
    QaItemList,
    QaItemRead,
    QaItemUpdate,
    QaLinkCreate,
    QaLinkList,
    QaLinkRead,
    QaReopen,
    QaRequirementCreate,
    QaRequirementCreated,
    QaRequirementDocumentRead,
    QaReturn,
    QaReverseLinkList,
    QaSummary,
    QaTaskCreate,
    QaTaskCreated,
    QaTodoCreate,
    QaUserRead,
    QaWithdraw,
)
from app.schemas.requirement import RequirementCreate
from app.schemas.smart_link import SmartLinkRead, SmartLinkReference
from app.schemas.task import TaskCreate
from app.schemas.todo import TodoRead
from app.services.audit_log import AuditLogService
from app.services.authorization import AuthorizationService
from app.services.body_image import (
    image_references,
    retain_body_images,
    without_body_images,
)
from app.services.conflict import raise_if_version_conflict
from app.services.notification import NotificationService
from app.services.qa_guest_notice import QaGuestAccess
from app.services.review_account import in_review_work_sample

QUESTION_FIELDS = ("title", "question", "answerer_id", "due_date", "category_id")
LOGGED_FIELDS = (*QUESTION_FIELDS, "visibility", "answer")
# 未決事項の役割（OI-001）。社内向けの設定で、ゲストには返さない。
REQUIREMENT_FIELDS = ("requirement_document_id", "blocks_approval", "impact_scope")
NON_NULL_FIELDS = {"title", "question", "visibility", "blocks_approval"}
# 顧客公開の質問で、ゲストへ見せてよい履歴の操作。
GUEST_VISIBLE_ACTIONS = {
    "created",
    "status_changed",
    "answered",
    "accepted",
    "returned",
    "withdrawn",
    "reopened",
}
GUEST_VISIBLE_FIELDS = {"title", "question", "answer", "due_date", "answerer_id"}


# ゲスト1人が案件に残せる、解決していない質問の件数と質問内容の合計文字数。
GUEST_QUESTION_LIMIT = 100
GUEST_QUESTION_CHARS_LIMIT = 300_000


def is_guest(user: User) -> bool:
    """ゲスト種別のユーザーは、案件メンバーでも顧客公開の内容だけを扱う。"""
    return user.user_type == UserType.GUEST and not in_review_work_sample(user)


def now() -> datetime:
    return datetime.now(UTC)


class QaPresenter:
    """ユーザー・分類を一括で読み込み、行ごとの追加SQLを避ける。"""

    def users(
        self,
        db: Session,
        ids: Iterable[int | None],
        *,
        project_id: int | None = None,
        guest: bool = False,
    ) -> dict[int, QaUserRead]:
        """案件を指定した場合は、招待ゲストの氏名にゲストの印を付ける。"""
        wanted = {identifier for identifier in ids if identifier is not None}
        if not wanted:
            return {}
        names = {
            user.id: user.name
            for user in db.scalars(select(User).where(User.id.in_(wanted)))
        }
        if project_id is not None:
            names = mark_guest_names(db, project_id, names, show_label=not guest)
        return {
            identifier: QaUserRead(id=identifier, name=name)
            for identifier, name in names.items()
        }

    def items(
        self, db: Session, items: list[QaItem], *, guest: bool = False
    ) -> list[QaItemRead]:
        users = self.users(
            db,
            (
                identifier
                for item in items
                for identifier in (
                    item.asker_id,
                    item.answerer_id,
                    item.answered_by,
                    item.resolved_by,
                )
            ),
            project_id=items[0].project_id if items else None,
            guest=guest,
        )
        category_ids = {item.category_id for item in items if item.category_id}
        categories = (
            {
                category.id: QaCategoryRead.model_validate(category)
                for category in db.scalars(
                    select(QaCategory).where(
                        QaCategory.id.in_(category_ids),
                        QaCategory.deleted_at.is_(None),
                    )
                )
            }
            if category_ids
            else {}
        )
        document_ids = {
            item.requirement_document_id
            for item in items
            if item.requirement_document_id and not guest
        }
        documents = (
            {
                document.id: QaRequirementDocumentRead(
                    id=document.id, title=document.title
                )
                for document in db.scalars(
                    select(RequirementDocument).where(
                        RequirementDocument.id.in_(document_ids),
                        RequirementDocument.deleted_at.is_(None),
                    )
                )
            }
            if document_ids
            else {}
        )
        today = date.today()
        return [
            QaItemRead(
                id=item.id,
                project_id=item.project_id,
                qa_code=item.qa_code,
                title=item.title,
                question=item.question,
                status=item.status,  # type: ignore[arg-type]
                visibility=item.visibility,  # type: ignore[arg-type]
                asker=users.get(item.asker_id or 0),
                answerer=users.get(item.answerer_id or 0),
                due_date=item.due_date,
                is_overdue=item.due_date is not None
                and item.due_date < today
                and item.status in QA_OPEN_STATUSES,
                category=categories.get(item.category_id or 0),
                answer=item.answer,
                answered_by=users.get(item.answered_by or 0),
                answered_at=item.answered_at,
                resolved_by=users.get(item.resolved_by or 0),
                resolved_at=item.resolved_at,
                withdrawn_reason=item.withdrawn_reason,
                withdrawn_at=item.withdrawn_at,
                requirement_document_id=None if guest else item.requirement_document_id,
                requirement_document=documents.get(item.requirement_document_id or 0),
                blocks_approval=False if guest else item.blocks_approval,
                impact_scope=None if guest else item.impact_scope,
                legacy_open_issue_id=None if guest else item.legacy_open_issue_id,
                legacy_open_issue_code=None if guest else item.legacy_open_issue_code,
                version=item.version,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            for item in items
        ]

    def item(self, db: Session, item: QaItem, *, guest: bool = False) -> QaItemRead:
        return self.items(db, [item], guest=guest)[0]


class QaService:
    """権限確認済みの案件内でQ&Aを扱う。対象ごとの関与はここで判定する。"""

    def __init__(self) -> None:
        self.repository = QaRepository()
        self.presenter = QaPresenter()
        self.authorization = AuthorizationService()
        self.audit = AuditLogService()

    # ---- 読み取り ----

    def can_manage(self, db: Session, user: User, project_id: int) -> bool:
        return self.authorization.has_project_permission(
            db, user=user, project_id=project_id, permission_code="qa:manage"
        )

    def get_visible(
        self, db: Session, user: User, project_id: int, qa_id: int, *, lock=False
    ) -> QaItem:
        """ゲスト種別には社内限定の質問を存在しないものとして扱う。"""
        item = self.repository.get(db, project_id, qa_id, lock=lock)
        if item is None or (is_guest(user) and item.visibility != "customer"):
            raise NotFoundError(error_messages.QA_ITEM_NOT_FOUND)
        return item

    def list(
        self,
        db: Session,
        user: User,
        project_id: int,
        filters: QaListFilters,
        *,
        sort: str,
        page: int,
        page_size: int,
    ) -> QaItemList:
        filters = self._scope_filters(user, filters)
        rows, total = self.repository.page(
            db,
            project_id,
            filters,
            sort=sort,
            page=page,
            page_size=page_size,
            today=date.today(),
        )
        return QaItemList(
            items=self.presenter.items(db, rows, guest=is_guest(user)),
            total=total,
            page=page,
            page_size=page_size,
        )

    def summary(
        self, db: Session, user: User, project_id: int, filters: QaListFilters
    ) -> QaSummary:
        filters = self._scope_filters(user, filters)
        return QaSummary(
            **self.repository.summary(db, project_id, filters, date.today())
        )

    def read(self, db: Session, user: User, project_id: int, qa_id: int) -> QaItemRead:
        return self.presenter.item(
            db, self.get_visible(db, user, project_id, qa_id), guest=is_guest(user)
        )

    def _scope_filters(self, user: User, filters: QaListFilters) -> QaListFilters:
        if not is_guest(user):
            return filters
        return QaListFilters(**{**filters.__dict__, "customer_only": True})

    # ---- 登録・編集・削除 ----

    def create(
        self,
        db: Session,
        user: User,
        project_id: int,
        data: QaItemCreate,
        *,
        commit: bool = True,
    ) -> QaItemRead:
        """件名だけでも登録できる。ゲスト種別の質問は顧客公開に固定する。

        CSV取り込みは複数件を1つのtransactionで確定するため ``commit=False`` で呼ぶ。
        """
        visibility = data.visibility
        answerer_id = data.answerer_id
        category_id = data.category_id
        if is_guest(user):
            visibility, answerer_id, category_id = "customer", None, None
        elif visibility != "internal" and not self.can_manage(db, user, project_id):
            raise ForbiddenError(error_messages.QA_VISIBILITY_FORBIDDEN)
        self._validate_answerer(db, project_id, answerer_id, visibility)
        self._validate_category(db, project_id, category_id)
        reference = None
        if data.link is not None and not is_guest(user):
            reference = self._reference(
                project_id, data.link.kind, data.link.id, data.link.container_id
            )
            if not self._readable(db, user, [reference]):
                raise BadRequestError(error_messages.QA_LINK_TARGET_INVALID)
        requirement = {
            field: getattr(data, field)
            for field in REQUIREMENT_FIELDS
            if getattr(data, field) not in (None, False)
        }
        if requirement:
            self._validate_requirement(
                db,
                user,
                project_id,
                data.requirement_document_id,
                data.blocks_approval,
            )
        # 採番のロックを取ってから数え、同時の登録で上限を超えないようにする。
        qa_code = self.repository.next_code(db, project_id)
        if is_guest(user):
            self._check_guest_questions(db, user, project_id, data.question)
        self._retain_images(db, user, project_id, data.question)
        item = QaItem(
            project_id=project_id,
            qa_code=qa_code,
            title=data.title,
            question=data.question,
            visibility=visibility,
            asker_id=user.id,
            answerer_id=answerer_id,
            due_date=data.due_date,
            category_id=category_id,
            requirement_document_id=data.requirement_document_id,
            blocks_approval=data.blocks_approval,
            impact_scope=data.impact_scope,
            created_by=user.id,
            updated_by=user.id,
        )
        db.add(item)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise DuplicateResourceError(error_messages.QA_CODE_ALREADY_EXISTS) from exc
        self._log(
            db,
            item,
            user,
            "created",
            new_value={"qa_code": item.qa_code, "title": item.title},
        )
        if reference is not None:
            db.add(
                QaItemLink(
                    project_id=project_id,
                    qa_item_id=item.id,
                    target_kind=reference.kind,
                    target_id=reference.id,
                    container_id=reference.container_id,
                    created_by=user.id,
                )
            )
            self._log(
                db,
                item,
                user,
                "link_added",
                new_value={"kind": reference.kind, "id": reference.id},
            )
        self._notify_assigned(db, item, user, previous=None)
        self.audit.record(
            db,
            event_type="qa_item.created",
            actor_user_id=user.id,
            project_id=project_id,
            resource_type="qa_item",
            resource_id=item.id,
            metadata={"qa_code": item.qa_code, "visibility": item.visibility},
            commit=False,
        )
        if commit:
            db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    def update(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaItemUpdate
    ) -> QaItemRead:
        """質問の項目は質問者、回答は確認待ちの回答者、公開範囲は管理者が変える。"""
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        if is_guest(user) and set(REQUIREMENT_FIELDS) & data.model_fields_set:
            # 値の比較より先に拒否し、応答の違いから社内の設定を推測させない。
            raise ForbiddenError(error_messages.QA_REQUIREMENT_FORBIDDEN)
        changes = {
            field: getattr(data, field)
            for field in data.model_fields_set
            if field != "version"
            and getattr(item, field) != getattr(data, field)
            and not (field in NON_NULL_FIELDS and getattr(data, field) is None)
        }
        if (
            "requirement_document_id" in changes
            and changes["requirement_document_id"] is None
            and item.blocks_approval
            and "blocks_approval" not in changes
        ):
            # 要件定義書を外すと承認前解決の設定も外す。
            changes["blocks_approval"] = False
        if not changes:
            return self.presenter.item(db, item, guest=is_guest(user))
        manage = self.can_manage(db, user, project_id)
        if not manage:
            if set(changes) & set(QUESTION_FIELDS) and item.asker_id != user.id:
                raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
            if "visibility" in changes or (
                is_guest(user) and {"answerer_id", "category_id"} & set(changes)
            ):
                raise ForbiddenError(error_messages.QA_VISIBILITY_FORBIDDEN)
            if "answer" in changes and item.answerer_id != user.id:
                raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
        if "answer" in changes and item.status != "awaiting_confirmation":
            raise ConflictError(error_messages.QA_TRANSITION_INVALID)
        if "answer" in changes and not (changes["answer"] or "").strip():
            raise BadRequestError(error_messages.QA_TRANSITION_INVALID)
        if is_guest(user) and "question" in changes:
            self._check_guest_questions(
                db, user, project_id, changes["question"] or "", exclude_id=item.id
            )
        visibility = changes.get("visibility", item.visibility)
        answerer_id = changes.get("answerer_id", item.answerer_id)
        if {"visibility", "answerer_id"} & set(changes):
            self._validate_answerer(db, project_id, answerer_id, visibility)
        if "category_id" in changes:
            self._validate_category(db, project_id, changes["category_id"])
        if set(REQUIREMENT_FIELDS) & set(changes):
            self._validate_requirement(
                db,
                user,
                project_id,
                changes.get("requirement_document_id", item.requirement_document_id),
                changes.get("blocks_approval", item.blocks_approval),
                document_changed="requirement_document_id" in changes
                or changes.get("blocks_approval") is True,
            )
        for field in ("question", "answer"):
            if field in changes:
                self._retain_images(
                    db, user, project_id, changes[field], getattr(item, field)
                )
        previous_blocks = item.blocks_approval
        previous_answerer = item.answerer_id
        previous_visibility = item.visibility
        # 公開への変更は最後、社内限定への変更は最初に記録する。
        # 同時に変えた項目の、社内限定の間の値も履歴で見せない。
        ordered = sorted(
            changes.items(),
            key=lambda change: (
                (change[0] == "visibility") == (visibility == "customer")
            ),
        )
        for field, value in ordered:
            self._log(
                db,
                item,
                user,
                "updated",
                field_name=field,
                old_value=_json(getattr(item, field)),
                new_value=_json(value),
            )
            setattr(item, field, value)
        if "answer" in changes:
            # 書き換えた内容が、元の回答者の発言として残らないようにする。
            item.answered_by = user.id
            item.answered_at = now()
        item.version += 1
        item.updated_by = user.id
        db.flush()
        if "answerer_id" in changes:
            self._notify_assigned(db, item, user, previous=previous_answerer)
        if item.blocks_approval != previous_blocks:
            # 正式承認の判定に影響するため監査ログに残す。
            self.audit.record(
                db,
                event_type="qa_item.approval_requirement_changed",
                actor_user_id=user.id,
                project_id=project_id,
                resource_type="qa_item",
                resource_id=item.id,
                metadata={
                    "qa_code": item.qa_code,
                    "requirement_document_id": item.requirement_document_id,
                    "blocks_approval": item.blocks_approval,
                },
                commit=False,
            )
        if "visibility" in changes:
            self.audit.record(
                db,
                event_type="qa_item.visibility_changed",
                actor_user_id=user.id,
                project_id=project_id,
                resource_type="qa_item",
                resource_id=item.id,
                metadata={
                    "qa_code": item.qa_code,
                    "from": previous_visibility,
                    "to": item.visibility,
                },
                commit=False,
            )
        db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    def delete(
        self, db: Session, user: User, project_id: int, qa_id: int, version: int
    ) -> None:
        """qa:manageだけがごみ箱へ移せる。"""
        if not self.can_manage(db, user, project_id):
            raise ForbiddenError()
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, version)
        item.deleted_at = now()
        item.version += 1
        item.updated_by = user.id
        self._log(db, item, user, "deleted")
        self.audit.record(
            db,
            event_type="qa_item.deleted",
            actor_user_id=user.id,
            project_id=project_id,
            resource_type="qa_item",
            resource_id=item.id,
            metadata={"qa_code": item.qa_code},
            commit=False,
        )
        db.commit()

    # ---- 状態遷移（QA-002） ----

    def answer(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaAnswer
    ) -> QaItemRead:
        """回答者本人、未割当なら社内メンバー、または管理者が回答する。"""
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_status(item, "awaiting_answer")
        manage = self.can_manage(db, user, project_id)
        if item.answerer_id is None:
            if is_guest(user):
                raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
            self._log(
                db,
                item,
                user,
                "updated",
                field_name="answerer_id",
                old_value=None,
                new_value=user.id,
            )
            item.answerer_id = user.id
        elif item.answerer_id != user.id and not manage:
            raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
        self._retain_images(db, user, project_id, data.answer, item.answer)
        self._log(
            db,
            item,
            user,
            "answered",
            field_name="answer",
            old_value=item.answer,
            new_value=data.answer,
        )
        item.answer = data.answer
        item.answered_by = user.id
        item.answered_at = now()
        self._transition(db, item, user, "awaiting_confirmation")
        self._notify(
            db,
            item,
            user,
            NotificationType.QA_ANSWERED,
            {item.asker_id},
        )
        db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    def accept(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaAccept
    ) -> QaItemRead:
        """質問者が了承する。管理者の代理解決は理由を必須にする。"""
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_status(item, "awaiting_confirmation")
        proxy = self._require_asker_or_manage(db, user, item)
        reason = (data.reason or "").strip() or None
        if proxy and reason is None:
            raise BadRequestError(error_messages.QA_PROXY_REASON_REQUIRED)
        item.resolved_by = user.id
        item.resolved_at = now()
        self._transition(db, item, user, "resolved", action="accepted", reason=reason)
        self._notify(
            db,
            item,
            user,
            NotificationType.QA_RESOLVED,
            {item.asker_id, item.answerer_id},
        )
        db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    def return_to_answerer(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaReturn
    ) -> QaItemRead:
        """差し戻し・追加質問の内容は、質問の公開範囲に合わせたコメントで残す。"""
        from app.services.qa_comment import QaCommentService

        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_status(item, "awaiting_confirmation")
        self._require_asker_or_manage(db, user, item)
        comment = QaCommentService().add(
            db,
            user,
            item,
            body=data.comment,
            audience="customer" if item.visibility == "customer" else "internal",
        )
        self._transition(
            db,
            item,
            user,
            "awaiting_answer",
            action="returned",
            new_extra={"comment_id": comment.id},
        )
        self._notify(db, item, user, NotificationType.QA_RETURNED, {item.answerer_id})
        db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    def withdraw(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaWithdraw
    ) -> QaItemRead:
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_status(item, *QA_OPEN_STATUSES)
        self._require_asker_or_manage(db, user, item)
        item.withdrawn_by = user.id
        item.withdrawn_at = now()
        item.withdrawn_reason = data.reason
        self._transition(
            db, item, user, "withdrawn", action="withdrawn", reason=data.reason
        )
        db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    def reopen(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaReopen
    ) -> QaItemRead:
        """解決済み・取り下げを回答待ちへ戻す。回答内容は残す。"""
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_status(item, "resolved", "withdrawn")
        self._require_asker_or_manage(db, user, item)
        item.resolved_by = item.resolved_at = None
        item.withdrawn_by = item.withdrawn_at = item.withdrawn_reason = None
        self._transition(
            db,
            item,
            user,
            "awaiting_answer",
            action="reopened",
            reason=(data.reason or "").strip() or None,
        )
        db.commit()
        return self.presenter.item(db, item, guest=is_guest(user))

    # ---- 関連（QA-005） ----

    def links(self, db: Session, user: User, project_id: int, qa_id: int) -> QaLinkList:
        """閲覧者が閲覧できる対象だけを返す。ゲスト種別には返さない。"""
        item = self.get_visible(db, user, project_id, qa_id)
        if is_guest(user):
            return QaLinkList(items=[])
        links = self.repository.links(db, item.id)
        resolved = self._resolve(db, user, project_id, links)
        return QaLinkList(
            items=[
                QaLinkRead(
                    id=link.id,
                    relation_type=link.relation_type,  # type: ignore[arg-type]
                    target=resolved[(link.target_kind, link.target_id)],
                    created_at=link.created_at,
                )
                for link in links
                if (link.target_kind, link.target_id) in resolved
            ]
        )

    def add_link(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaLinkCreate
    ) -> QaLinkList:
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._require_involved(db, user, item)
        reference = self._reference(project_id, data.kind, data.id, data.container_id)
        if not self._readable(db, user, [reference]):
            raise BadRequestError(error_messages.QA_LINK_TARGET_INVALID)
        link = QaItemLink(
            project_id=project_id,
            qa_item_id=item.id,
            target_kind=reference.kind,
            target_id=reference.id,
            container_id=reference.container_id,
            created_by=user.id,
        )
        db.add(link)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise DuplicateResourceError(error_messages.QA_LINK_EXISTS) from exc
        self._log(
            db,
            item,
            user,
            "link_added",
            new_value={"kind": link.target_kind, "id": link.target_id},
        )
        db.commit()
        return self.links(db, user, project_id, qa_id)

    def remove_link(
        self, db: Session, user: User, project_id: int, qa_id: int, link_id: int
    ) -> None:
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._require_involved(db, user, item)
        link = db.scalar(
            select(QaItemLink).where(
                QaItemLink.id == link_id, QaItemLink.qa_item_id == item.id
            )
        )
        if link is None:
            raise NotFoundError(error_messages.QA_LINK_NOT_FOUND)
        self._log(
            db,
            item,
            user,
            "link_removed",
            old_value={"kind": link.target_kind, "id": link.target_id},
        )
        db.delete(link)
        db.commit()

    def reverse_links(
        self,
        db: Session,
        user: User,
        project_id: int,
        target_kind: str,
        target_id: str,
    ) -> QaReverseLinkList:
        """対象から関連Q&Aと未解決件数を返す。ゲスト種別には返さない。"""
        if is_guest(user):
            return QaReverseLinkList(items=[], unresolved_count=0)
        items = self.repository.reverse(
            db, project_id, target_kind, target_id, customer_only=False
        )
        return QaReverseLinkList(
            items=self.presenter.items(db, items),
            unresolved_count=sum(item.status in QA_OPEN_STATUSES for item in items),
        )

    # ---- タスク化・ToDo化（QA-006） ----

    def create_task(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaTaskCreate
    ) -> QaTaskCreated:
        """タスクの起票と関連付けを1つのtransactionで確定する。"""
        from app.services.task import TaskService

        self._require_permission(db, user, project_id, "task:create")
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_involved(db, user, item)
        assignee_id = data.assignee_id
        if assignee_id is None and item.answerer_id is not None:
            if self._internal_member(db, project_id, item.answerer_id, "task:read"):
                assignee_id = item.answerer_id
        elif assignee_id is not None and not self._internal_member(
            db, project_id, assignee_id, "task:read"
        ):
            raise BadRequestError(error_messages.TODO_ASSIGNEE_INVALID)
        task = TaskService().create_task(
            db,
            project_id=project_id,
            task_in=TaskCreate(
                title=data.title or item.title,
                description=_task_description(item),
                task_type=data.task_type,
                assignee_id=assignee_id,
                reporter_id=user.id,
                due_date=data.due_date or item.due_date,
            ),
            actor_id=user.id,
            commit=False,
        )
        db.add(
            QaItemLink(
                project_id=project_id,
                qa_item_id=item.id,
                target_kind="task",
                target_id=str(task.id),
                relation_type="task_created",
                created_by=user.id,
            )
        )
        self._log(
            db,
            item,
            user,
            "task_created",
            new_value={"task_id": task.id, "task_code": task.task_code},
        )
        db.commit()
        return QaTaskCreated(
            task_id=task.id,
            task_code=task.task_code,
            item=self.presenter.item(db, item, guest=is_guest(user)),
        )

    def create_todo(
        self, db: Session, user: User, project_id: int, qa_id: int, data: QaTodoCreate
    ) -> TodoRead:
        """回答の催促などのため、Q&Aに関連付いたToDoを作る。"""
        from app.services.todo import TodoService

        self._require_permission(db, user, project_id, "todo:create")
        if is_guest(user):
            raise ForbiddenError()
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        todo_service = TodoService()
        assignee_id = data.assignee_id or user.id
        todo_service.validate_assignee(db, project_id, assignee_id)
        todo = Todo(
            project_id=project_id,
            title=data.title or f"{item.qa_code} {item.title}"[:255],
            assignee_id=assignee_id,
            due_date=data.due_date,
            created_by=user.id,
            updated_by=user.id,
        )
        db.add(todo)
        db.flush()
        db.add(
            TodoLink(
                project_id=project_id,
                todo_id=todo.id,
                target_kind="qa_item",
                target_id=str(item.id),
                relation_type="from_qa",
                created_by=user.id,
            )
        )
        self._log(db, item, user, "todo_created", new_value={"todo_id": todo.id})
        db.commit()
        return todo_service.presenter.todo(db, todo)

    def create_requirement(
        self,
        db: Session,
        user: User,
        project_id: int,
        qa_id: int,
        data: QaRequirementCreate,
    ) -> QaRequirementCreated:
        """要件定義書に紐付いたQ&Aから要件を作り、同じtransactionで関連付ける。"""
        from app.services.requirement_item import RequirementService

        self._require_permission(db, user, project_id, "requirement:create")
        if is_guest(user):
            raise ForbiddenError()
        item = self.get_visible(db, user, project_id, qa_id, lock=True)
        self._check_version(db, user, item, data.version)
        self._require_involved(db, user, item)
        if item.requirement_document_id is None:
            raise BadRequestError(error_messages.QA_REQUIREMENT_DOCUMENT_REQUIRED)
        requirement = RequirementService().create_requirement(
            db,
            project_id=project_id,
            requirement_in=RequirementCreate(
                document_id=item.requirement_document_id,
                section_id=data.section_id,
                requirement_type=data.requirement_type,
                category=data.category,
                title=data.title or item.title,
                description=data.description or _task_description(item),
                rationale=data.rationale,
                acceptance_criteria=data.acceptance_criteria,
                priority=data.priority,
                status=data.status,
                source=data.source or item.qa_code,
                owner_id=data.owner_id,
            ),
            actor_id=user.id,
            commit=False,
            can_approve=self.authorization.has_project_permission(
                db,
                user=user,
                project_id=project_id,
                permission_code="requirement:approve",
            ),
        )
        db.add(
            QaItemLink(
                project_id=project_id,
                qa_item_id=item.id,
                target_kind="requirement",
                target_id=str(requirement.id),
                container_id=requirement.document_id,
                relation_type="requirement_created",
                created_by=user.id,
            )
        )
        self._log(
            db,
            item,
            user,
            "requirement_created",
            new_value={
                "requirement_id": requirement.id,
                "requirement_code": requirement.requirement_code,
            },
        )
        db.commit()
        return QaRequirementCreated(
            requirement_id=requirement.id,
            requirement_code=requirement.requirement_code,
            document_id=requirement.document_id,
            item=self.presenter.item(db, item, guest=False),
        )

    # ---- 共通 ----

    def _check_version(
        self, db: Session, user: User, item: QaItem, version: int
    ) -> None:
        raise_if_version_conflict(
            current_version=item.version,
            requested_version=version,
            current=lambda: self.presenter.item(
                db, item, guest=is_guest(user)
            ).model_dump(mode="json"),
        )

    def _require_status(self, item: QaItem, *statuses: str) -> None:
        if item.status not in statuses:
            raise ConflictError(error_messages.QA_TRANSITION_INVALID)

    def _require_asker_or_manage(self, db: Session, user: User, item: QaItem) -> bool:
        """質問者本人ならFalse、管理者の代理ならTrueを返す。"""
        if item.asker_id == user.id:
            return False
        if self.can_manage(db, user, item.project_id):
            return True
        raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)

    def _require_involved(self, db: Session, user: User, item: QaItem) -> None:
        if is_guest(user):
            raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
        if user.id in {item.asker_id, item.answerer_id}:
            return
        if not self.can_manage(db, user, item.project_id):
            raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)

    def _require_permission(
        self, db: Session, user: User, project_id: int, permission: str
    ) -> None:
        if not self.authorization.has_project_permission(
            db, user=user, project_id=project_id, permission_code=permission
        ):
            raise ForbiddenError()

    def _internal_member(
        self, db: Session, project_id: int, user_id: int, permission: str
    ) -> bool:
        return (
            CommentMentionRepository()
            .eligible_users(db, project_id, permission)
            .filter(User.id == user_id, User.user_type == UserType.INTERNAL)
            .first()
            is not None
        )

    def _validate_answerer(
        self, db: Session, project_id: int, answerer_id: int | None, visibility: str
    ) -> None:
        """社内限定の質問ではゲスト種別を回答者にしない（Q-03）。

        顧客公開の質問では、案件メンバーに加えて参加中の招待ゲストも回答者にできる。
        """
        if answerer_id is None:
            return
        if visibility == "customer" and QaGuestAccess().is_participant(
            db, project_id, answerer_id
        ):
            return
        query = (
            CommentMentionRepository()
            .eligible_users(db, project_id, "qa:read")
            .filter(User.id == answerer_id)
        )
        candidate = query.first()
        if candidate is None or (
            visibility != "customer"
            and candidate.user_type != UserType.INTERNAL
            and not in_review_work_sample(candidate, project_id)
        ):
            raise BadRequestError(error_messages.QA_ANSWERER_INVALID)

    def _validate_category(
        self, db: Session, project_id: int, category_id: int | None
    ) -> None:
        if category_id is not None and (
            self.repository.get_category(db, project_id, category_id) is None
        ):
            raise BadRequestError(error_messages.QA_CATEGORY_NOT_FOUND)

    def _retain_images(
        self,
        db: Session,
        user: User,
        project_id: int,
        value: str | None,
        previous: str | None = None,
    ) -> None:
        """新しく挿入した画像だけを、保存と同じtransactionで確定する。

        未決事項から移した質問には別の用途の画像が残るため、元からある参照は
        検証しない。ゲスト種別は画像を追加できず、IDを指定した参照も拒否する。
        """
        added = image_references(value) - image_references(previous)
        if added and is_guest(user):
            raise ForbiddenError(error_messages.QA_IMAGE_FORBIDDEN)
        retain_body_images(db, project_id, "qa", user.id, additional_references=added)

    def _check_guest_questions(
        self,
        db: Session,
        user: User,
        project_id: int,
        question: str,
        *,
        exclude_id: int | None = None,
    ) -> None:
        """ゲストの大量登録で、全員の一覧と出力が使えなくなるのを防ぐ。"""
        count, size = self.repository.guest_question_usage(
            db, project_id, user.id, exclude_id=exclude_id
        )
        if (
            count >= GUEST_QUESTION_LIMIT
            or size + len(question) > GUEST_QUESTION_CHARS_LIMIT
        ):
            raise QaGuestQuestionLimitError()

    def _validate_requirement(
        self,
        db: Session,
        user: User,
        project_id: int,
        document_id: int | None,
        blocks_approval: bool,
        *,
        document_changed: bool = True,
    ) -> None:
        """未決事項の役割は要件を編集できる社内メンバーだけが設定する（OI-001）。"""
        if is_guest(user) or not self.authorization.has_project_permission(
            db, user=user, project_id=project_id, permission_code="requirement:update"
        ):
            raise ForbiddenError(error_messages.QA_REQUIREMENT_FORBIDDEN)
        if blocks_approval and document_id is None:
            raise BadRequestError(error_messages.QA_BLOCKS_APPROVAL_REQUIRES_DOCUMENT)
        if document_id is not None and document_changed:
            document = db.scalar(
                select(RequirementDocument.id).where(
                    RequirementDocument.id == document_id,
                    RequirementDocument.project_id == project_id,
                    RequirementDocument.deleted_at.is_(None),
                )
            )
            if document is None:
                raise BadRequestError(error_messages.QA_REQUIREMENT_DOCUMENT_NOT_FOUND)

    def _transition(
        self,
        db: Session,
        item: QaItem,
        user: User,
        status: str,
        *,
        action: str = "status_changed",
        reason: str | None = None,
        new_extra: dict | None = None,
    ) -> None:
        self._log(
            db,
            item,
            user,
            action,
            field_name="status",
            old_value=item.status,
            new_value=status if new_extra is None else {"status": status, **new_extra},
            reason=reason,
        )
        item.status = status
        item.version += 1
        item.updated_by = user.id
        db.flush()

    def _log(
        self,
        db: Session,
        item: QaItem,
        user: User,
        action: str,
        *,
        field_name: str | None = None,
        old_value=None,
        new_value=None,
        reason: str | None = None,
    ) -> None:
        # 社内限定の間の記録は、あとで顧客公開に変えてもゲストへ見せない。
        guest_visible = item.visibility == "customer" and (
            action in GUEST_VISIBLE_ACTIONS
            or (action == "updated" and field_name in GUEST_VISIBLE_FIELDS)
        )
        db.add(
            QaChangeLog(
                qa_item_id=item.id,
                action=action,
                field_name=field_name,
                old_value=old_value,
                new_value=new_value,
                reason=reason,
                guest_visible=guest_visible,
                changed_by=user.id,
            )
        )

    def remind_due(self, db: Session, item: QaItem) -> None:
        """回答希望日が近い質問を、回答者へ同じ希望日につき一度だけ知らせる。"""
        if item.due_date is None:
            return
        self._notify(
            db,
            item,
            None,
            NotificationType.QA_DUE,
            {item.answerer_id},
            version=int(f"{item.due_date:%Y%m%d}"),
            excerpt=f"回答希望日：{item.due_date:%Y/%m/%d}",
        )

    def _notify(
        self,
        db: Session,
        item: QaItem,
        actor: User | None,
        kind: NotificationType,
        recipients: set[int | None],
        *,
        version: int | None = None,
        excerpt: str | None = None,
    ) -> None:
        """社内限定の質問はゲスト種別へ通知しない。本人の操作は通知しない。

        ``version`` は同じ出来事を重ねて通知しないための番号。省略時は質問の版。
        """
        actor_id = actor.id if actor else None
        version = item.version if version is None else version
        recipient_ids = {identifier for identifier in recipients if identifier}
        if item.visibility != "customer" and recipient_ids:
            recipient_ids = set(
                db.scalars(
                    select(User.id).where(
                        User.id.in_(recipient_ids),
                        User.user_type == UserType.INTERNAL,
                    )
                )
            )
        with _internal_recipients_scope(db, item.project_id):
            NotificationService().emit(
                db,
                recipient_ids=recipient_ids,
                actor_id=actor_id,
                project_id=item.project_id,
                kind=kind,
                target_type=NotificationTargetType.QA_ITEM,
                target_id=item.id,
                version=version,
                target_title=f"{item.qa_code} {item.title}",
                context={"qa_item_id": item.id},
                excerpt=excerpt,
            )
        # 招待ゲストは案件メンバーではないため、共有通知で届ける。
        QaGuestAccess().notify(db, item, actor_id, kind, recipient_ids, version=version)

    def _notify_assigned(
        self, db: Session, item: QaItem, actor: User, *, previous: int | None
    ) -> None:
        if item.answerer_id is None or item.answerer_id == previous:
            return
        self._notify(db, item, actor, NotificationType.ASSIGNED, {item.answerer_id})

    def _reference(
        self, project_id: int, kind: str, identifier: str, container_id: int | None
    ) -> SmartLinkReference:
        try:
            return SmartLinkReference(
                kind=kind,  # type: ignore[arg-type]
                id=identifier,
                project_id=project_id,
                container_id=container_id,
            )
        except ValidationError as exc:
            raise BadRequestError(error_messages.QA_LINK_TARGET_INVALID) from exc

    def _readable(
        self, db: Session, user: User, references: list[SmartLinkReference]
    ) -> dict[tuple[str, str], SmartLinkRead]:
        """スマートリンクと同じ照合（組織・所属・閲覧権限・削除）で解決する。"""
        if not references:
            return {}
        rows = SearchRepository().resolve_links(
            db,
            tenant_id=db.info["tenant_id"],
            user_id=user.id,
            references=references,
            preview=False,
        )
        return {
            (row["kind"], str(row["id"])): SmartLinkRead.model_validate(row)
            for row in rows
        }

    def _resolve(
        self,
        db: Session,
        user: User,
        project_id: int,
        links: list[QaItemLink] | list[TodoLink],
    ) -> dict[tuple[str, str], SmartLinkRead]:
        references = []
        for link in links:
            if link.target_kind == "qa_item":
                continue
            try:
                references.append(
                    SmartLinkReference(
                        kind=link.target_kind,  # type: ignore[arg-type]
                        id=link.target_id,
                        project_id=project_id,
                        container_id=link.container_id,
                    )
                )
            except ValidationError:
                continue
        return self._readable(db, user, references)


@contextmanager
def _internal_recipients_scope(db: Session, project_id: int) -> Iterator[None]:
    """招待ゲストの共有経路では、社内の宛先判定だけ案件の組織で行う。

    共有経路のsessionは組織を持たないため、通知の宛先（組織の有効メンバー）を
    判定する間だけ案件の組織を設定する。ゲストの書き込みは先にflushして、
    組織内の参照検証の対象にしない。
    """
    if db.info.get("tenant_id") is not None:
        yield
        return
    db.flush()
    db.info["tenant_id"] = db.scalar(
        select(Project.tenant_id).where(Project.id == project_id)
    )
    try:
        yield
    finally:
        db.info.pop("tenant_id", None)
        db.info.pop("tenant_scope_options", None)


def _json(value):
    """変更履歴のJSONに入れられる値へ変換する。"""
    if isinstance(value, date):
        return value.isoformat()
    return value


def _task_description(item: QaItem) -> str:
    """タスクの説明へQ&Aの質問と回答を引き継ぐ。"""
    parts = [f"{item.qa_code} {item.title}", "", "■ 質問", item.question or "（なし）"]
    if item.answer:
        parts += ["", "■ 回答", item.answer]
    return without_body_images("\n".join(parts), item.qa_code)
