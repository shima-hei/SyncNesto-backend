"""Q&A（質問票）API。案件権限をDependencyで、対象ごとの関与をServiceで判定する。"""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.auth import require_project_permission
from app.db.session import get_db
from app.models.user import User
from app.repositories.qa import QaListFilters
from app.schemas.qa import (
    QaAccept,
    QaAnswer,
    QaCategoryCreate,
    QaCategoryList,
    QaCategoryRead,
    QaCategoryUpdate,
    QaChangeLogList,
    QaCommentCreate,
    QaCommentList,
    QaCommentRead,
    QaCommentUpdate,
    QaImportCommit,
    QaImportPreview,
    QaImportRequest,
    QaImportResult,
    QaItemCreate,
    QaItemList,
    QaItemRead,
    QaItemUpdate,
    QaLinkCreate,
    QaLinkList,
    QaListScope,
    QaReopen,
    QaRequirementCreate,
    QaRequirementCreated,
    QaReturn,
    QaReverseLinkList,
    QaSort,
    QaStatus,
    QaSummary,
    QaTaskCreate,
    QaTaskCreated,
    QaTodoCreate,
    QaVisibility,
    QaWithdraw,
)
from app.schemas.smart_link import SmartLinkKind
from app.schemas.todo import TodoRead
from app.services.qa import QaService, is_guest
from app.services.qa_category import QaCategoryService
from app.services.qa_comment import QaCommentService
from app.services.qa_transfer import QaExportFile, QaExportService, QaImportService

router = APIRouter(prefix="/projects/{project_id}", tags=["qa"])
service = QaService()
comments = QaCommentService()
categories = QaCategoryService()
exporter = QaExportService()
importer = QaImportService()


def export_response(file: QaExportFile) -> Response:
    """ダウンロード用の応答。共有・キャッシュさせない。"""
    return Response(
        file.content,
        media_type=file.media_type,
        headers={
            "Content-Disposition": f"attachment; filename=qa-items.{file.extension}",
            "Cache-Control": "private, no-store",
        },
    )


def list_filters(
    user: User,
    q: str | None,
    status_: list[QaStatus] | None,
    category_id: int | None,
    answerer_id: int | None,
    asker_id: int | None,
    scope: QaListScope,
    visibility: QaVisibility | None,
    overdue: bool | None,
    requirement_document_id: int | None = None,
    blocks_approval: bool | None = None,
) -> QaListFilters:
    """表示範囲（自分への質問・自分の質問）を回答者・質問者の条件にする。"""
    if scope == "assigned_to_me":
        answerer_id = user.id
    elif scope == "asked_by_me":
        asker_id = user.id
    return QaListFilters(
        q=(q or "").strip() or None,
        statuses=tuple(status_ or ()),
        category_id=category_id,
        answerer_id=answerer_id,
        asker_id=asker_id,
        visibility=visibility,
        overdue=overdue,
        # ゲスト種別には要件定義書との紐付けと承認前の扱いを見せず、条件にも使わない。
        requirement_document_id=None if is_guest(user) else requirement_document_id,
        blocks_approval=None if is_guest(user) else blocks_approval,
    )


@router.get("/qa-items", response_model=QaItemList)
def list_qa_items(
    project_id: int,
    q: str | None = Query(None, max_length=200),
    status_: list[QaStatus] | None = Query(None, alias="status"),
    category_id: int | None = None,
    answerer_id: int | None = None,
    asker_id: int | None = None,
    scope: QaListScope = "all",
    visibility: QaVisibility | None = None,
    overdue: bool | None = None,
    requirement_document_id: int | None = None,
    blocks_approval: bool | None = None,
    sort: QaSort = "-code",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    """検索・絞り込み・並び替え・ページ送りした一覧を返す。"""
    filters = list_filters(
        user,
        q,
        status_,
        category_id,
        answerer_id,
        asker_id,
        scope,
        visibility,
        overdue,
        requirement_document_id,
        blocks_approval,
    )
    return service.list(
        db, user, project_id, filters, sort=sort, page=page, page_size=page_size
    )


@router.get("/qa-items/summary", response_model=QaSummary)
def summarize_qa_items(
    project_id: int,
    q: str | None = Query(None, max_length=200),
    category_id: int | None = None,
    answerer_id: int | None = None,
    asker_id: int | None = None,
    scope: QaListScope = "all",
    visibility: QaVisibility | None = None,
    requirement_document_id: int | None = None,
    blocks_approval: bool | None = None,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    """一覧上部の状態別件数。状態以外の条件は一覧と同じ。"""
    filters = list_filters(
        user,
        q,
        None,
        category_id,
        answerer_id,
        asker_id,
        scope,
        visibility,
        None,
        requirement_document_id,
        blocks_approval,
    )
    return service.summary(db, user, project_id, filters)


@router.get("/qa-items/export", response_class=Response, include_in_schema=False)
def export_qa_items(
    project_id: int,
    file_format: Literal["xlsx", "csv"] = Query("xlsx", alias="format"),
    q: str | None = Query(None, max_length=200),
    status_: list[QaStatus] | None = Query(None, alias="status"),
    category_id: int | None = None,
    answerer_id: int | None = None,
    asker_id: int | None = None,
    scope: QaListScope = "all",
    visibility: QaVisibility | None = None,
    overdue: bool | None = None,
    requirement_document_id: int | None = None,
    blocks_approval: bool | None = None,
    sort: QaSort = "-code",
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    """一覧と同じ条件の全件をxlsxまたはCSV（UTF-8・BOM付き）で返す。"""
    filters = list_filters(
        user,
        q,
        status_,
        category_id,
        answerer_id,
        asker_id,
        scope,
        visibility,
        overdue,
        requirement_document_id,
        blocks_approval,
    )
    return export_response(
        exporter.export(
            db, user, project_id, filters, sort=sort, file_format=file_format
        )
    )


@router.post("/qa-items/import/preview", response_model=QaImportPreview)
def preview_qa_import(
    project_id: int,
    data: QaImportRequest,
    user: User = Depends(require_project_permission("qa:create")),
    db: Session = Depends(get_db),
):
    """CSVの各行を検証して返す。何も登録しない。"""
    return importer.preview(db, user, project_id, data.content)


@router.post("/qa-items/import/commit", response_model=QaImportResult)
def commit_qa_import(
    project_id: int,
    data: QaImportCommit,
    user: User = Depends(require_project_permission("qa:create")),
    db: Session = Depends(get_db),
):
    """CSVを検証し直し、選んだ方法で新規の質問を登録する。"""
    return importer.commit(db, user, project_id, data)


@router.post("/qa-items", response_model=QaItemRead, status_code=201)
def create_qa_item(
    project_id: int,
    data: QaItemCreate,
    user: User = Depends(require_project_permission("qa:create")),
    db: Session = Depends(get_db),
):
    """詳細登録・クイック登録。"""
    return service.create(db, user, project_id, data)


@router.get("/qa-items/{qa_id}", response_model=QaItemRead)
def read_qa_item(
    project_id: int,
    qa_id: int,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    return service.read(db, user, project_id, qa_id)


@router.patch("/qa-items/{qa_id}", response_model=QaItemRead)
def update_qa_item(
    project_id: int,
    qa_id: int,
    data: QaItemUpdate,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    return service.update(db, user, project_id, qa_id, data)


@router.delete("/qa-items/{qa_id}", status_code=204)
def delete_qa_item(
    project_id: int,
    qa_id: int,
    version: int,
    user: User = Depends(require_project_permission("qa:manage")),
    db: Session = Depends(get_db),
):
    """ごみ箱へ移す。"""
    service.delete(db, user, project_id, qa_id, version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/qa-items/{qa_id}/answer", response_model=QaItemRead)
def answer_qa_item(
    project_id: int,
    qa_id: int,
    data: QaAnswer,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """回答待ち → 確認待ち。"""
    return service.answer(db, user, project_id, qa_id, data)


@router.post("/qa-items/{qa_id}/accept", response_model=QaItemRead)
def accept_qa_item(
    project_id: int,
    qa_id: int,
    data: QaAccept,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """確認待ち → 解決済み。"""
    return service.accept(db, user, project_id, qa_id, data)


@router.post("/qa-items/{qa_id}/return", response_model=QaItemRead)
def return_qa_item(
    project_id: int,
    qa_id: int,
    data: QaReturn,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """確認待ち → 回答待ち。内容をコメントとして残す。"""
    return service.return_to_answerer(db, user, project_id, qa_id, data)


@router.post("/qa-items/{qa_id}/withdraw", response_model=QaItemRead)
def withdraw_qa_item(
    project_id: int,
    qa_id: int,
    data: QaWithdraw,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """回答待ち・確認待ち → 取り下げ。"""
    return service.withdraw(db, user, project_id, qa_id, data)


@router.post("/qa-items/{qa_id}/reopen", response_model=QaItemRead)
def reopen_qa_item(
    project_id: int,
    qa_id: int,
    data: QaReopen,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """解決済み・取り下げ → 回答待ち。"""
    return service.reopen(db, user, project_id, qa_id, data)


@router.get("/qa-items/{qa_id}/links", response_model=QaLinkList)
def list_qa_links(
    project_id: int,
    qa_id: int,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    """閲覧できる関連だけを返す。"""
    return service.links(db, user, project_id, qa_id)


@router.post("/qa-items/{qa_id}/links", response_model=QaLinkList, status_code=201)
def add_qa_link(
    project_id: int,
    qa_id: int,
    data: QaLinkCreate,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    return service.add_link(db, user, project_id, qa_id, data)


@router.delete("/qa-items/{qa_id}/links/{link_id}", status_code=204)
def remove_qa_link(
    project_id: int,
    qa_id: int,
    link_id: int,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    service.remove_link(db, user, project_id, qa_id, link_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/qa-links", response_model=QaReverseLinkList)
def reverse_qa_links(
    project_id: int,
    target_kind: SmartLinkKind,
    target_id: str = Query(min_length=1, max_length=36),
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    """設計・タスクなどの対象から、関連Q&Aと未解決件数を返す。"""
    return service.reverse_links(db, user, project_id, target_kind, target_id)


@router.get("/qa-items/{qa_id}/comments", response_model=QaCommentList)
def list_qa_comments(
    project_id: int,
    qa_id: int,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    return comments.list(db, user, project_id, qa_id)


@router.post(
    "/qa-items/{qa_id}/comments", response_model=QaCommentRead, status_code=201
)
def create_qa_comment(
    project_id: int,
    qa_id: int,
    data: QaCommentCreate,
    user: User = Depends(require_project_permission("qa:comment")),
    db: Session = Depends(get_db),
):
    return comments.create(db, user, project_id, qa_id, data)


@router.patch("/qa-items/{qa_id}/comments/{comment_id}", response_model=QaCommentRead)
def update_qa_comment(
    project_id: int,
    qa_id: int,
    comment_id: int,
    data: QaCommentUpdate,
    user: User = Depends(require_project_permission("qa:comment")),
    db: Session = Depends(get_db),
):
    return comments.update(db, user, project_id, qa_id, comment_id, data)


@router.delete("/qa-items/{qa_id}/comments/{comment_id}", status_code=204)
def delete_qa_comment(
    project_id: int,
    qa_id: int,
    comment_id: int,
    version: int,
    user: User = Depends(require_project_permission("qa:comment")),
    db: Session = Depends(get_db),
):
    comments.delete(db, user, project_id, qa_id, comment_id, version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/qa-items/{qa_id}/change-logs", response_model=QaChangeLogList)
def list_qa_change_logs(
    project_id: int,
    qa_id: int,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    return comments.change_logs(db, user, project_id, qa_id)


@router.post("/qa-items/{qa_id}/tasks", response_model=QaTaskCreated, status_code=201)
def create_task_from_qa(
    project_id: int,
    qa_id: int,
    data: QaTaskCreate,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """タスク化。task:createも必要。"""
    return service.create_task(db, user, project_id, qa_id, data)


@router.post(
    "/qa-items/{qa_id}/promote-to-requirement",
    response_model=QaRequirementCreated,
    status_code=201,
)
def create_requirement_from_qa(
    project_id: int,
    qa_id: int,
    data: QaRequirementCreate,
    user: User = Depends(require_project_permission("qa:update")),
    db: Session = Depends(get_db),
):
    """要件への反映。requirement:createも必要。"""
    return service.create_requirement(db, user, project_id, qa_id, data)


@router.post("/qa-items/{qa_id}/todos", response_model=TodoRead, status_code=201)
def create_todo_from_qa(
    project_id: int,
    qa_id: int,
    data: QaTodoCreate,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    """ToDo化。todo:createも必要。"""
    return service.create_todo(db, user, project_id, qa_id, data)


@router.get("/qa-categories", response_model=QaCategoryList)
def list_qa_categories(
    project_id: int,
    user: User = Depends(require_project_permission("qa:read")),
    db: Session = Depends(get_db),
):
    return categories.list(db, project_id)


@router.post("/qa-categories", response_model=QaCategoryRead, status_code=201)
def create_qa_category(
    project_id: int,
    data: QaCategoryCreate,
    user: User = Depends(require_project_permission("qa:manage")),
    db: Session = Depends(get_db),
):
    return categories.create(db, project_id, data, user.id)


@router.patch("/qa-categories/{category_id}", response_model=QaCategoryRead)
def update_qa_category(
    project_id: int,
    category_id: int,
    data: QaCategoryUpdate,
    user: User = Depends(require_project_permission("qa:manage")),
    db: Session = Depends(get_db),
):
    return categories.update(db, project_id, category_id, data, user.id)


@router.delete("/qa-categories/{category_id}", status_code=204)
def delete_qa_category(
    project_id: int,
    category_id: int,
    version: int,
    user: User = Depends(require_project_permission("qa:manage")),
    db: Session = Depends(get_db),
):
    """使用中でも削除でき、既存のQ&Aは分類なしとして表示する。"""
    categories.delete(db, project_id, category_id, version, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
