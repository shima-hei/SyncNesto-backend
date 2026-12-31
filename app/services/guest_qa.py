"""招待ゲストのQ&A（QA-007）。共有ワークスペースと同じ本人・参加資格の再確認を通す。"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.user import User
from app.repositories.artifact_publication_access import PublicationAccessRepository
from app.repositories.qa import QaListFilters
from app.schemas.qa import (
    GuestQaCommentCreate,
    GuestQaCreate,
    QaAccept,
    QaAnswer,
    QaChangeLogList,
    QaCommentCreate,
    QaCommentList,
    QaCommentRead,
    QaItemCreate,
    QaItemList,
    QaItemRead,
    QaReturn,
    QaSummary,
    QaWithdraw,
)
from app.services.publication_access_context import (
    PublicationAccessContext,
    retry_publication_operation,
)
from app.services.qa import QaService, is_guest
from app.services.qa_comment import QaCommentService
from app.services.qa_image import guest_image
from app.services.qa_transfer import QaExportFile, QaExportService
from app.services.storage import StorageService


class GuestQaService:
    """参加世代から案件を決め、Q&Aの処理は社内と同じServiceに任せる。

    招待ゲストはゲスト種別のユーザーなので、既存の判定（顧客公開だけ・顧客向けコメントだけ・
    ゲストに見せてよい履歴だけ・関連項目なし）がそのまま適用される。
    """

    def __init__(self) -> None:
        self.context = PublicationAccessContext()
        self.access = PublicationAccessRepository()
        self.items = QaService()
        self.comments = QaCommentService()

    @contextmanager
    def scope(
        self, original: Session, user: User, participation_id: UUID, *, write=False
    ) -> Iterator[tuple[Session, User, int]]:
        """有効な参加（期限内・失効なし・世代一致・組織外）を要求し、案件を返す。"""
        with self.context.transaction(original, user, write=write) as (db, actor):
            query = self.access.current_participations(actor.id)
            query = query.where(query.selected_columns.id == participation_id)
            row = db.execute(query).mappings().first()
            if row is None:
                raise NotFoundError()
            # 参加の失効・期限変更と直列化し、待機後に資格を取り直す。
            db.execute(
                text("SELECT publication_lock(:project,true)"),
                {"project": row["project_id"]},
            )
            actor = self.context.verify(db, original, actor, internal=False)
            row = db.execute(query).mappings().first()
            if row is None or not is_guest(actor):
                raise NotFoundError()
            # 既存Serviceの途中commitで参加資格のロックを先に外さないよう、
            # この境界のtransactionではflushとして扱い、終了時にまとめて確定する。
            db.commit = db.flush  # type: ignore[method-assign]
            yield db, actor, row["project_id"]

    # ---- 読み取り ----

    @retry_publication_operation
    def list(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        filters: QaListFilters,
        *,
        sort: str,
        page: int,
        page_size: int,
    ) -> QaItemList:
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            return self.items.list(
                db,
                actor,
                project_id,
                filters,
                sort=sort,
                page=page,
                page_size=page_size,
            )

    @retry_publication_operation
    def summary(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        filters: QaListFilters,
    ) -> QaSummary:
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            return self.items.summary(db, actor, project_id, filters)

    @retry_publication_operation
    def export(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        filters: QaListFilters,
        *,
        sort: str,
        file_format: str,
    ) -> QaExportFile:
        """顧客公開の質問だけを、関連項目の列を除いて出力する。"""
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            return QaExportService().export(
                db, actor, project_id, filters, sort=sort, file_format=file_format
            )

    @retry_publication_operation
    def read(
        self, original: Session, user: User, participation_id: UUID, qa_id: int
    ) -> QaItemRead:
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            return self.items.read(db, actor, project_id, qa_id)

    @retry_publication_operation
    def image(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        qa_id: int,
        image_id: UUID,
    ) -> tuple[bytes, str]:
        """顧客公開の質問・回答・顧客向けコメントで使っている画像だけを返す。"""
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            item = self.items.get_visible(db, actor, project_id, qa_id)
            image = guest_image(db, item, image_id)
            return StorageService().for_session(db).read_uploaded_object(
                key=image.storage_key,
                content_type=image.content_type,
                byte_size=image.byte_size,
            ), image.content_type

    @retry_publication_operation
    def comment_list(
        self, original: Session, user: User, participation_id: UUID, qa_id: int
    ) -> QaCommentList:
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            return self.comments.list(db, actor, project_id, qa_id)

    @retry_publication_operation
    def change_logs(
        self, original: Session, user: User, participation_id: UUID, qa_id: int
    ) -> QaChangeLogList:
        with self.scope(original, user, participation_id) as (db, actor, project_id):
            return self.comments.change_logs(db, actor, project_id, qa_id)

    # ---- 起票・状態操作・コメント ----

    @retry_publication_operation
    def create(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        data: GuestQaCreate,
    ) -> QaItemRead:
        """顧客公開に固定して起票する。回答者と分類は社内側が設定する。"""
        with self.scope(original, user, participation_id, write=True) as (
            db,
            actor,
            project_id,
        ):
            return self.items.create(
                db,
                actor,
                project_id,
                QaItemCreate(
                    title=data.title,
                    question=data.question,
                    due_date=data.due_date,
                    visibility="customer",
                ),
            )

    @retry_publication_operation
    def answer(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        qa_id: int,
        data: QaAnswer,
    ) -> QaItemRead:
        """自分が回答者の質問だけに回答できる（Q-02）。"""
        with self.scope(original, user, participation_id, write=True) as (
            db,
            actor,
            project_id,
        ):
            item = self.items.get_visible(db, actor, project_id, qa_id)
            if item.answerer_id != actor.id:
                raise ForbiddenError(error_messages.QA_ACTION_FORBIDDEN)
            return self.items.answer(db, actor, project_id, qa_id, data)

    @retry_publication_operation
    def accept(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        qa_id: int,
        data: QaAccept,
    ) -> QaItemRead:
        with self.scope(original, user, participation_id, write=True) as (
            db,
            actor,
            project_id,
        ):
            return self.items.accept(db, actor, project_id, qa_id, data)

    @retry_publication_operation
    def return_to_answerer(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        qa_id: int,
        data: QaReturn,
    ) -> QaItemRead:
        with self.scope(original, user, participation_id, write=True) as (
            db,
            actor,
            project_id,
        ):
            return self.items.return_to_answerer(db, actor, project_id, qa_id, data)

    @retry_publication_operation
    def withdraw(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        qa_id: int,
        data: QaWithdraw,
    ) -> QaItemRead:
        with self.scope(original, user, participation_id, write=True) as (
            db,
            actor,
            project_id,
        ):
            return self.items.withdraw(db, actor, project_id, qa_id, data)

    @retry_publication_operation
    def comment(
        self,
        original: Session,
        user: User,
        participation_id: UUID,
        qa_id: int,
        data: GuestQaCommentCreate,
    ) -> QaCommentRead:
        """顧客向けコメントだけを投稿・返信する。"""
        with self.scope(original, user, participation_id, write=True) as (
            db,
            actor,
            project_id,
        ):
            return self.comments.create(
                db,
                actor,
                project_id,
                qa_id,
                QaCommentCreate(
                    body=data.body,
                    parent_comment_id=data.parent_comment_id,
                    audience="customer",
                ),
            )


def guest_filters(
    user: User,
    q: str | None,
    statuses: Sequence[str] | None,
    scope: str,
    overdue: bool | None,
) -> QaListFilters:
    """ゲストの一覧条件。顧客公開だけに絞る条件はService側で必ず付ける。"""
    return QaListFilters(
        q=(q or "").strip() or None,
        statuses=tuple(statuses or ()),
        answerer_id=user.id if scope == "assigned_to_me" else None,
        asker_id=user.id if scope == "asked_by_me" else None,
        overdue=overdue,
    )
