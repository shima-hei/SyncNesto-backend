"""Q&Aの画像を、質問の公開範囲とコメントの公開先に合わせて見せる。"""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.comment_image import CommentImage
from app.models.qa import QaComment, QaItem
from app.models.user import User
from app.services.body_image import image_references
from app.services.design_mockup import BODY_IMAGE_PREFIX
from app.services.qa import QaService, is_guest


def guest_can_view_body_image(db: Session, image: CommentImage) -> bool:
    """ゲスト種別には、顧客公開の質問・回答に今も載っているQ&A画像だけを見せる。"""
    if image.kind != "body_qa":
        return True
    reference = f"{BODY_IMAGE_PREFIX}{image.id}"
    items = db.scalars(
        select(QaItem).where(
            QaItem.project_id == image.project_id,
            QaItem.visibility == "customer",
            QaItem.deleted_at.is_(None),
            or_(
                QaItem.question.contains(reference, autoescape=True),
                QaItem.answer.contains(reference, autoescape=True),
            ),
        )
    )
    return any(
        image.id in image_references(item.question, item.answer) for item in items
    )


def authorize_comment_image(
    db: Session, user: User, project_id: int, image: CommentImage
) -> None:
    """コメントを読める人だけに画像を見せる。社内向けはゲスト種別へ返さない。"""
    comment = db.get(QaComment, image.qa_comment_id)
    if comment is None or comment.deleted_at is not None:
        raise NotFoundError()
    QaService().get_visible(db, user, project_id, comment.qa_item_id)
    if is_guest(user) and comment.audience != "customer":
        raise NotFoundError()


def guest_image(db: Session, item: QaItem, image_id: UUID) -> CommentImage:
    """招待ゲストが開いている顧客公開の質問に属する画像を返す。"""
    if image_id in image_references(item.question, item.answer):
        condition = (CommentImage.kind == "body_qa") & (
            CommentImage.retained_at.is_not(None)
        )
    else:
        condition = CommentImage.qa_comment_id.in_(
            select(QaComment.id).where(
                QaComment.qa_item_id == item.id,
                QaComment.audience == "customer",
                QaComment.deleted_at.is_(None),
            )
        )
    image = db.scalar(
        select(CommentImage).where(
            CommentImage.id == image_id,
            CommentImage.project_id == item.project_id,
            condition,
        )
    )
    if image is None:
        raise NotFoundError()
    return image
