"""Q&Aのコメント（社内向け・顧客向け）と変更履歴の閲覧。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    QaGuestCommentLimitError,
)
from app.models.qa import QaComment, QaItem
from app.models.user import User, UserType
from app.repositories.qa import QaRepository
from app.schemas.comment_image import CommentImageRead
from app.schemas.comment_mention import CommentMentionOccurrence
from app.schemas.qa import (
    QaChangeLogList,
    QaChangeLogRead,
    QaCommentCreate,
    QaCommentList,
    QaCommentPost,
    QaCommentRead,
    QaCommentUpdate,
)
from app.services.comment_image import bind_comment_images
from app.services.comment_mention import CommentMentionService
from app.services.conflict import raise_if_version_conflict
from app.services.notification import NotificationService
from app.services.qa import QaPresenter, QaService, is_guest

# ゲスト1人が1つの質問に残せる、コメントの件数と本文の合計文字数。
GUEST_COMMENT_LIMIT = 200
GUEST_COMMENT_CHARS_LIMIT = 200_000


class QaCommentService:
    """コメントの公開先と、ゲスト種別に返す範囲を判定する。"""

    def __init__(self) -> None:
        self.repository = QaRepository()
        self.items = QaService()
        self.presenter = QaPresenter()

    def list(
        self, db: Session, user: User, project_id: int, qa_id: int
    ) -> QaCommentList:
        """ゲスト種別には顧客向けコメントだけを返す。"""
        item = self.items.get_visible(db, user, project_id, qa_id)
        comments = self.repository.comments(db, item.id, customer_only=is_guest(user))
        return QaCommentList(items=self._present(db, comments, user))

    def create(
        self,
        db: Session,
        user: User,
        project_id: int,
        qa_id: int,
        data: QaCommentCreate,
    ) -> QaCommentRead:
        # ゲストは投稿数を数えるため、同じ質問への同時投稿を直列化する。
        item = self.items.get_visible(db, user, project_id, qa_id, lock=is_guest(user))
        comment = self.add(
            db,
            user,
            item,
            body=data.body,
            # 返信で公開先を省略した場合は、返信先に合わせる。
            audience=data.audience
            if data.parent_comment_id is None or "audience" in data.model_fields_set
            else None,
            parent_comment_id=data.parent_comment_id,
            mentions=data.mentions,
            image_ids=data.image_ids if isinstance(data, QaCommentPost) else None,
        )
        db.commit()
        return self._present(db, [comment], user)[0]

    def add(
        self,
        db: Session,
        user: User,
        item: QaItem,
        *,
        body: str,
        audience: str | None,
        parent_comment_id: int | None = None,
        mentions: list[CommentMentionOccurrence] | None = None,
        image_ids: list[UUID] | None = None,
    ) -> QaComment:
        """呼び出し元のtransactionでコメントを追加し、メンションを通知する。"""
        if is_guest(user):
            if image_ids:
                raise ForbiddenError(error_messages.QA_IMAGE_FORBIDDEN)
            audience = "customer"
            self._check_guest_usage(db, item, user, body)
        if parent_comment_id is not None:
            parent = self.repository.get_comment(db, item.id, parent_comment_id)
            if parent is None or (is_guest(user) and parent.audience != "customer"):
                raise NotFoundError(error_messages.QA_COMMENT_NOT_FOUND)
            # 返信は親と同じ公開先に限り、指定と違う公開先では保存しない。
            if audience not in (None, parent.audience):
                raise BadRequestError(error_messages.QA_COMMENT_REPLY_AUDIENCE)
            audience = parent.audience
        audience = audience or "internal"
        if audience == "customer" and item.visibility != "customer":
            raise BadRequestError(error_messages.QA_COMMENT_AUDIENCE_INVALID)
        mention_service = CommentMentionService()
        prepared = mention_service.prepare(
            db,
            project_id=item.project_id,
            permission="qa:read",
            body=body,
            mentions=mentions or [],
        )
        self._reject_guest_mentions(db, item, audience, prepared)
        comment = QaComment(
            qa_item_id=item.id,
            parent_comment_id=parent_comment_id,
            audience=audience,
            body=body,
            created_by=user.id,
            updated_by=user.id,
            mention_targets=mention_service.targets(prepared),
        )
        db.add(comment)
        db.flush()
        bind_comment_images(
            db,
            project_id=item.project_id,
            kind="qa",
            images=comment.images,
            actor_id=user.id,
            image_ids=image_ids or [],
        )
        NotificationService().mentions_changed(
            db, project_id=item.project_id, actor_id=user.id, comment=comment
        )
        self.items._log(
            db,
            item,
            user,
            "comment_added",
            new_value={"comment_id": comment.id, "audience": audience},
        )
        return comment

    def update(
        self,
        db: Session,
        user: User,
        project_id: int,
        qa_id: int,
        comment_id: int,
        data: QaCommentUpdate,
    ) -> QaCommentRead:
        """本文は投稿者本人だけが編集できる。"""
        item = self.items.get_visible(db, user, project_id, qa_id)
        comment = self._get(db, user, item, comment_id, lock=True)
        if comment.created_by != user.id:
            raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
        raise_if_version_conflict(
            current_version=comment.version,
            requested_version=data.version,
            current=lambda: self._present(db, [comment], user)[0].model_dump(
                mode="json"
            ),
        )
        if is_guest(user):
            self._check_guest_usage(db, item, user, data.body, exclude_id=comment.id)
        old_mentions = comment.mentions
        mention_service = CommentMentionService()
        prepared = mention_service.prepare(
            db,
            project_id=item.project_id,
            permission="qa:read",
            body=data.body,
            mentions=data.mentions,
            previous=old_mentions,
        )
        self._reject_guest_mentions(db, item, comment.audience, prepared)
        mention_service.replace(comment, prepared)
        comment.body = data.body
        comment.version += 1
        comment.updated_by = user.id
        db.flush()
        NotificationService().mentions_changed(
            db,
            project_id=item.project_id,
            actor_id=user.id,
            comment=comment,
            previous_user_ids={mention["user_id"] for mention in old_mentions},
        )
        db.commit()
        return self._present(db, [comment], user)[0]

    def delete(
        self,
        db: Session,
        user: User,
        project_id: int,
        qa_id: int,
        comment_id: int,
        version: int,
    ) -> None:
        """投稿者本人または qa:manage が削除できる。"""
        item = self.items.get_visible(db, user, project_id, qa_id)
        comment = self._get(db, user, item, comment_id, lock=True)
        if comment.created_by != user.id and not self.items.can_manage(
            db, user, project_id
        ):
            raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
        raise_if_version_conflict(
            current_version=comment.version,
            requested_version=version,
            current=lambda: self._present(db, [comment], user)[0].model_dump(
                mode="json"
            ),
        )
        comment.mention_targets = []
        comment.deleted_at = datetime.now(UTC)
        comment.version += 1
        comment.updated_by = user.id
        self.items._log(
            db, item, user, "comment_deleted", old_value={"comment_id": comment.id}
        )
        db.commit()

    def change_logs(
        self, db: Session, user: User, project_id: int, qa_id: int
    ) -> QaChangeLogList:
        """ゲスト種別には、ゲストへ見せてよい履歴だけを返す。"""
        item = self.items.get_visible(db, user, project_id, qa_id)
        logs = self.repository.change_logs(db, item.id, guest_only=is_guest(user))
        users = self.presenter.users(
            db,
            (log.changed_by for log in logs),
            project_id=project_id,
            guest=is_guest(user),
        )
        return QaChangeLogList(
            items=[
                QaChangeLogRead(
                    id=log.id,
                    action=log.action,
                    field_name=log.field_name,
                    old_value=log.old_value,
                    new_value=log.new_value,
                    reason=log.reason,
                    changed_by=users.get(log.changed_by or 0),
                    created_at=log.created_at,
                )
                for log in logs
            ]
        )

    def _get(
        self, db: Session, user: User, item: QaItem, comment_id: int, *, lock: bool
    ) -> QaComment:
        comment = self.repository.get_comment(db, item.id, comment_id, lock=lock)
        if comment is None or (is_guest(user) and comment.audience != "customer"):
            raise NotFoundError(error_messages.QA_COMMENT_NOT_FOUND)
        return comment

    def _check_guest_usage(
        self,
        db: Session,
        item: QaItem,
        user: User,
        body: str,
        *,
        exclude_id: int | None = None,
    ) -> None:
        """ゲストの大量投稿で、質問のコメントを全員が開けなくなるのを防ぐ。"""
        count, size = self.repository.comment_usage(
            db, item.id, user.id, exclude_id=exclude_id
        )
        if count >= GUEST_COMMENT_LIMIT or size + len(body) > GUEST_COMMENT_CHARS_LIMIT:
            raise QaGuestCommentLimitError()

    def _reject_guest_mentions(
        self,
        db: Session,
        item: QaItem,
        audience: str,
        prepared: dict[int, list[dict]],
    ) -> None:
        """社内向けの内容でゲスト種別をメンションしない（Q-03）。"""
        if not prepared or (item.visibility == "customer" and audience == "customer"):
            return
        guest = db.scalar(
            select(User.id).where(
                User.id.in_(prepared), User.user_type == UserType.GUEST
            )
        )
        if guest is not None:
            raise BadRequestError(error_messages.QA_MENTION_GUEST_FORBIDDEN)

    def _present(
        self, db: Session, comments: list[QaComment], user: User
    ) -> list[QaCommentRead]:
        project_id = (
            db.scalar(
                select(QaItem.project_id).where(QaItem.id == comments[0].qa_item_id)
            )
            if comments
            else None
        )
        users = self.presenter.users(
            db,
            (comment.created_by for comment in comments),
            project_id=project_id,
            guest=is_guest(user),
        )
        return [
            QaCommentRead(
                id=comment.id,
                qa_item_id=comment.qa_item_id,
                parent_comment_id=comment.parent_comment_id,
                audience=comment.audience,  # type: ignore[arg-type]
                body=comment.body,
                mentions=[
                    CommentMentionOccurrence.model_validate(mention)
                    for mention in comment.mentions
                ],
                images=[
                    CommentImageRead.model_validate(image) for image in comment.images
                ],
                is_resolved=comment.is_resolved,
                version=comment.version,
                created_by=users.get(comment.created_by or 0),
                created_at=comment.created_at,
                updated_at=comment.updated_at,
            )
            for comment in comments
        ]
