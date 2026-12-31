"""招待ゲストのQ&A API（QA-007）。共有ワークスペースの参加IDの下に置く。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.core.auth import get_current_user, require_project_permission
from app.models.user import User
from app.routers.artifact_releases import Db
from app.routers.body_images import body_image_response
from app.routers.guest_invitations import InvitationRoute
from app.routers.qa import export_response
from app.schemas.qa import (
    GuestQaCommentCreate,
    GuestQaCreate,
    QaAccept,
    QaAnswer,
    QaChangeLogList,
    QaCommentList,
    QaCommentRead,
    QaGuestAnswererList,
    QaGuestAnswererRead,
    QaItemList,
    QaItemRead,
    QaListScope,
    QaReturn,
    QaSort,
    QaStatus,
    QaSummary,
    QaWithdraw,
)
from app.services.guest_qa import GuestQaService, guest_filters
from app.services.qa import is_guest
from app.services.qa_guest_notice import QaGuestAccess

router = APIRouter(
    prefix="/shared/projects/{participation_id}/qa-items",
    tags=["shared-qa"],
    route_class=InvitationRoute,
)
internal_router = APIRouter(prefix="/projects/{project_id}", tags=["qa"])
Guest = Annotated[User, Depends(get_current_user)]
service = GuestQaService()


@router.get("", response_model=QaItemList)
def list_shared_qa_items(
    participation_id: UUID,
    db: Db,
    user: Guest,
    q: str | None = Query(None, max_length=200),
    status_: list[QaStatus] | None = Query(None, alias="status"),
    scope: QaListScope = "all",
    overdue: bool | None = None,
    sort: QaSort = "-code",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    """顧客公開の質問だけを返す。"""
    filters = guest_filters(user, q, status_, scope, overdue)
    return service.list(
        db, user, participation_id, filters, sort=sort, page=page, page_size=page_size
    )


@router.get("/summary", response_model=QaSummary)
def summarize_shared_qa_items(
    participation_id: UUID,
    db: Db,
    user: Guest,
    q: str | None = Query(None, max_length=200),
    scope: QaListScope = "all",
):
    """状態別件数。状態以外の条件は一覧と同じ。"""
    filters = guest_filters(user, q, None, scope, None)
    return service.summary(db, user, participation_id, filters)


@router.get("/export", response_class=Response, include_in_schema=False)
def export_shared_qa_items(
    participation_id: UUID,
    db: Db,
    user: Guest,
    file_format: Literal["xlsx", "csv"] = Query("xlsx", alias="format"),
    q: str | None = Query(None, max_length=200),
    status_: list[QaStatus] | None = Query(None, alias="status"),
    scope: QaListScope = "all",
    overdue: bool | None = None,
    sort: QaSort = "-code",
):
    """一覧と同じ条件の顧客公開の質問を、関連項目を除いて出力する。"""
    filters = guest_filters(user, q, status_, scope, overdue)
    return export_response(
        service.export(
            db, user, participation_id, filters, sort=sort, file_format=file_format
        )
    )


@router.post("", response_model=QaItemRead, status_code=201)
def create_shared_qa_item(
    participation_id: UUID, data: GuestQaCreate, db: Db, user: Guest
):
    """顧客公開の質問として起票する。"""
    return service.create(db, user, participation_id, data)


@router.get("/{qa_id}", response_model=QaItemRead)
def read_shared_qa_item(participation_id: UUID, qa_id: int, db: Db, user: Guest):
    """社内限定の質問は存在しないものとして404を返す。"""
    return service.read(db, user, participation_id, qa_id)


@router.post("/{qa_id}/answer", response_model=QaItemRead)
def answer_shared_qa_item(
    participation_id: UUID, qa_id: int, data: QaAnswer, db: Db, user: Guest
):
    """自分が回答者の質問に回答する。"""
    return service.answer(db, user, participation_id, qa_id, data)


@router.post("/{qa_id}/accept", response_model=QaItemRead)
def accept_shared_qa_item(
    participation_id: UUID, qa_id: int, data: QaAccept, db: Db, user: Guest
):
    """自分の質問の回答を了承する。"""
    return service.accept(db, user, participation_id, qa_id, data)


@router.post("/{qa_id}/return", response_model=QaItemRead)
def return_shared_qa_item(
    participation_id: UUID, qa_id: int, data: QaReturn, db: Db, user: Guest
):
    """自分の質問を差し戻す。内容は顧客向けコメントとして残る。"""
    return service.return_to_answerer(db, user, participation_id, qa_id, data)


@router.post("/{qa_id}/withdraw", response_model=QaItemRead)
def withdraw_shared_qa_item(
    participation_id: UUID, qa_id: int, data: QaWithdraw, db: Db, user: Guest
):
    """自分の質問を取り下げる。"""
    return service.withdraw(db, user, participation_id, qa_id, data)


@router.get("/{qa_id}/images/{image_id}", response_class=Response)
def view_shared_qa_image(
    participation_id: UUID, qa_id: int, image_id: UUID, db: Db, user: Guest
):
    """顧客公開の質問に表示する画像を、毎回参加資格を確かめて配信する。"""
    return body_image_response(
        *service.image(db, user, participation_id, qa_id, image_id)
    )


@router.get("/{qa_id}/comments", response_model=QaCommentList)
def list_shared_qa_comments(participation_id: UUID, qa_id: int, db: Db, user: Guest):
    """顧客向けコメントだけを返す。"""
    return service.comment_list(db, user, participation_id, qa_id)


@router.post("/{qa_id}/comments", response_model=QaCommentRead, status_code=201)
def create_shared_qa_comment(
    participation_id: UUID,
    qa_id: int,
    data: GuestQaCommentCreate,
    db: Db,
    user: Guest,
):
    """顧客向けコメントを投稿・返信する。"""
    return service.comment(db, user, participation_id, qa_id, data)


@router.get("/{qa_id}/change-logs", response_model=QaChangeLogList)
def list_shared_qa_change_logs(participation_id: UUID, qa_id: int, db: Db, user: Guest):
    """ゲストに見せてよい履歴だけを返す。"""
    return service.change_logs(db, user, participation_id, qa_id)


@internal_router.get("/qa-guest-answerers", response_model=QaGuestAnswererList)
def list_qa_guest_answerers(
    project_id: int,
    db: Db,
    user: User = Depends(require_project_permission("qa:update")),
):
    """顧客公開の質問の回答者にできる、参加中の招待ゲスト。"""
    # ほかの招待ゲストの氏名を知らせないよう、ゲスト種別には空の一覧を返す。
    if is_guest(user):
        return QaGuestAnswererList(items=[])
    return QaGuestAnswererList(
        items=[
            QaGuestAnswererRead.model_validate(row, from_attributes=True)
            for row in QaGuestAccess().answerers(db, project_id)
        ]
    )
