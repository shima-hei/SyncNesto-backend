"""設計の編集・レビュー・関連付けの業務ルール。"""

from datetime import UTC, datetime
from hashlib import sha256
from typing import cast

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    SpecificationReviewFieldsError,
    SpecificationUnresolvedCommentsError,
)
from app.db.read_cache import read_cache
from app.models.specification import (
    Specification,
    SpecificationComment,
    SpecificationLink,
)
from app.models.user import User
from app.presenters.user import (
    build_avatar_storage,
    build_comment_author_avatar_url,
)
from app.repositories.specification import TARGETS, SpecificationRepository
from app.schemas.specification import (
    ApiSpecification,
    DesignChangesRead,
    ScreenSpecification,
    SpecificationApprovalRequestRead,
    SpecificationChangeKind,
    SpecificationCommentCreate,
    SpecificationCommentRead,
    SpecificationContent,
    SpecificationCreate,
    SpecificationImplementationUpdate,
    SpecificationLinkCreate,
    SpecificationLinkRead,
    SpecificationList,
    SpecificationListItem,
    SpecificationProxyApprovalRead,
    SpecificationRead,
    SpecificationRevisionRead,
    SpecificationTarget,
    SpecificationUpdate,
)
from app.services.audit_log import AuditLogService
from app.services.authorization import AuthorizationService
from app.services.body_image import MAX_MOCKUP_IMAGES, retain_body_images
from app.services.comment_image import bind_comment_images
from app.services.conflict import raise_if_version_conflict
from app.services.design_changes import design_changes, design_document
from app.services.design_direct_approval import DesignDirectApprovalService
from app.services.design_mockup import mockup_image_references
from app.services.design_paths import review_snapshot
from app.services.design_references import check_design_references

TARGET_PERMISSIONS = {
    "requirement": "requirement:read",
    "task": "task:read",
    "test_item": "test_plan:read",
    "specification": "document:read",
    "document": "document:read",
}


def anchor_digest(row: Specification, path: str) -> str | None:
    value = review_snapshot(row, path)
    return sha256(value.encode("utf-8")).hexdigest() if value is not None else None


def retain_specification_images(
    db: Session,
    project_id: int,
    actor_id: int,
    summary: str,
    content: SpecificationContent,
) -> None:
    """設計本文とモックアップで参照する画像を同じ保存で確定する。"""
    references = set()
    if isinstance(content, ScreenSpecification):
        references.update(item.image_id for item in content.layout_images)
        if (
            content.representative_preview is not None
            and content.representative_preview.kind == "image"
        ):
            references.add(content.representative_preview.target_id)
        references.update(
            item.target_id
            for item in content.annotations
            if item.target_kind == "image"
        )
        for mockup in content.mockups:
            images = mockup_image_references(mockup.html)
            if len(images) > MAX_MOCKUP_IMAGES:
                raise BadRequestError("モックアップに配置できる画像は8枚までです。")
            references.update(images)
    retain_body_images(
        db,
        project_id,
        "specification",
        actor_id,
        summary,
        additional_references=references,
    )


# クラス内のlistメソッドと名前が重ならないよう、型はここで定義する。
SpecificationItems = list[SpecificationListItem]


class SpecificationService:
    """Project認可はRouter、関連先ごとの認可は本Serviceで判定する。"""

    def __init__(self):
        self.repository = SpecificationRepository()
        self.authorization = AuthorizationService()
        self.approvals = DesignDirectApprovalService()

    def get(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        *,
        lock: bool = False,
        include_content: bool = True,
    ):
        row = self.repository.get(
            db, project_id, specification_id, lock=lock, include_content=include_content
        )
        if row is None:
            raise NotFoundError(error_messages.SPECIFICATION_NOT_FOUND)
        return row

    def check_version(self, row: Specification, version: int):
        raise_if_version_conflict(
            current_version=row.version,
            requested_version=version,
            current=SpecificationRead.model_validate(row).model_dump(mode="json"),
        )

    def lock_for_change(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        user: User,
        permission: str = "document:update",
    ):
        """設計をロックした時点で案件の操作権限を照合する。"""
        row = self.get(db, project_id, specification_id, lock=True)
        self.check_locked_permissions(db, project_id, user, permission)
        return row

    def check_locked_permissions(
        self, db: Session, project_id: int, user: User, *permissions: str
    ) -> None:
        """ロック待ち以前の照会結果は再利用しない。"""
        with read_cache(db):
            for permission in permissions:
                if not self.authorization.has_project_permission(
                    db, user=user, project_id=project_id, permission_code=permission
                ):
                    raise ForbiddenError()

    def audit(
        self,
        db: Session,
        row: Specification,
        user_id: int,
        action: str,
        *,
        commit: bool = True,
        metadata: dict | None = None,
    ):
        """MCPからの操作も画面と同じ種別で残す。commitしない場合は失敗も伝える。"""
        AuditLogService().record(
            db,
            event_type=f"specification.{action}",
            actor_user_id=user_id,
            project_id=row.project_id,
            resource_type="specification",
            resource_id=row.id,
            metadata={"version": row.version, "kind": row.kind, **(metadata or {})},
            commit=False,
        )
        if commit:
            db.commit()

    def revision(
        self, db: Session, project_id: int, specification_id: int, number: int
    ):
        row = self.get(db, project_id, specification_id)
        revision = self.repository.revision_number(db, row.id, number)
        if revision is None:
            raise NotFoundError(error_messages.SPECIFICATION_REVISION_NOT_FOUND)
        return revision

    def revision_detail(
        self, db: Session, project_id: int, specification_id: int, number: int
    ) -> SpecificationRevisionRead:
        """固定した本文に、代理で記録された承認かどうかを添える。"""
        result = SpecificationRevisionRead.model_validate(
            self.revision(db, project_id, specification_id, number)
        )
        proxy = self.approvals.repository.proxy_approval(
            db, project_id, specification_id, number
        )
        if proxy is not None:
            result.proxy_approval = SpecificationProxyApprovalRead.model_validate(proxy)
        return result

    def approval_request(
        self, db: Session, project_id: int, specification_id: int, user: User
    ) -> SpecificationApprovalRequestRead | None:
        """承認前の確認に使う、対応待ちの承認依頼を返す。"""
        row = self.get(db, project_id, specification_id, include_content=False)
        batch = self.approvals.repository.pending_approval(db, project_id, row.id)
        if batch is None:
            return None
        names = {
            identifier: name
            for identifier, name in db.execute(
                select(User.id, User.name).where(
                    User.id.in_({batch.requester_id, batch.reviewer_id})
                )
            )
        }
        return SpecificationApprovalRequestRead(
            requester_name=names.get(batch.requester_id, "メンバー"),
            reviewer_name=names.get(batch.reviewer_id, "メンバー"),
            version=self.approvals.repository.target(db, batch, row.id).version,
            created_at=batch.created_at,
            requires_proxy_reason=batch.reviewer_id != user.id,
        )

    def list(
        self,
        db: Session,
        project_id: int,
        kind: str | None,
        q: str,
        page: int,
        page_size: int,
        implementation: str | None = None,
    ):
        rows, total = self.repository.list(
            db, project_id, kind, q, page, page_size, implementation
        )
        return SpecificationList(
            items=[SpecificationListItem.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    def create(
        self, db: Session, project_id: int, data: SpecificationCreate, user: User
    ):
        row = self.stage_create(db, project_id, data, user)
        self.audit(db, row, user.id, "created")
        return row

    def stage_create(
        self,
        db: Session,
        project_id: int,
        data: SpecificationCreate,
        user: User,
        *,
        assignee_id: int | None = None,
    ):
        """本文と版を作り、コミットは呼び出し側に任せる。"""
        check_design_references(db, project_id, data.content, None)
        retain_specification_images(db, project_id, user.id, data.summary, data.content)
        row = Specification(
            project_id=project_id,
            kind=data.content.type,
            title=data.title,
            summary=data.summary,
            content=data.content.model_dump(mode="json"),
            created_by=user.id,
            updated_by=user.id,
            assignee_id=assignee_id,
            status="draft",
            implementation_status="not_implemented",
            version=1,
        )
        db.add(row)
        self.repository.revision(db, row, user.id)
        return row

    def changes_from(self, db: Session, row: Specification, number: int):
        """指定した版から、現在の内容までの変更点を返す。"""
        base = self.repository.revision_number(db, row.id, number)
        if base is None:
            raise NotFoundError(error_messages.SPECIFICATION_REVISION_NOT_FOUND)
        past = base.snapshot
        return design_changes(
            row.kind,
            design_document(past["title"], past["summary"], past["content"]),
            design_document(row.title, row.summary, row.content),
        )

    def changes(
        self, db: Session, project_id: int, specification_id: int, base: int | None
    ) -> DesignChangesRead:
        """今の実装（または指定した版）と、現在の設計の違いを返す。"""
        row = self.get(db, project_id, specification_id)
        number = base or row.implemented_version
        if number is None:
            raise BadRequestError(error_messages.SPECIFICATION_NOT_IMPLEMENTED)
        return DesignChangesRead(
            base_version=number,
            version=row.version,
            changes=self.changes_from(db, row, number),
        )

    def record_revision(
        self,
        db: Session,
        row: Specification,
        user_id: int,
        *,
        change_kind: SpecificationChangeKind | None = None,
        content_changed: bool = True,
        reviewed: dict | None = None,
        pending_api_acknowledged: bool = False,
    ) -> None:
        """版を追加し、実装済みの設計では今の実装との違いを数え直す。"""
        tracked = (
            row.implementation_status == "implemented"
            and row.implemented_version is not None
        )
        if tracked:
            if change_kind == "wording":
                row.change_count = 0
            elif content_changed:
                row.change_count = len(
                    self.changes_from(db, row, cast(int, row.implemented_version))
                )
            if row.change_count == 0:
                row.implemented_version = row.version
                if change_kind == "revision":
                    change_kind = None
        self.repository.revision(
            db,
            row,
            user_id,
            reviewed=reviewed,
            pending_api_acknowledged=pending_api_acknowledged,
            change_kind=change_kind if tracked and content_changed else None,
        )

    def update(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        data: SpecificationUpdate,
        user: User,
    ):
        row = self.lock_for_change(db, project_id, specification_id, user)
        self.check_version(row, data.version)
        self.stage_update(db, row, data, user)
        self.audit(db, row, user.id, "updated")
        return row

    def withdraw(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        version: int,
        user: User,
        *,
        commit: bool = True,
    ):
        """改修案をすべて取りやめ、今の実装と同じ内容を新しい版として保存する。"""
        row = self.lock_for_change(db, project_id, specification_id, user)
        self.check_version(row, version)
        if row.implementation_status != "implemented" or not row.change_count:
            raise BadRequestError(error_messages.SPECIFICATION_NO_REVISION_PLAN)
        snapshot = self.revision(
            db, project_id, specification_id, cast(int, row.implemented_version)
        ).snapshot
        try:
            data = SpecificationCreate.model_validate(
                {key: snapshot[key] for key in ("title", "summary", "content")}
            )
        except ValidationError as exc:
            raise BadRequestError(
                error_messages.SPECIFICATION_WITHDRAW_INVALID
            ) from exc
        self._replace_content(db, row, data, data.content, user, "withdrawn")
        self.audit(db, row, user.id, "revision_withdrawn", commit=commit)
        return row

    def stage_update(
        self,
        db: Session,
        row: Specification,
        data: SpecificationUpdate,
        user: User,
    ) -> None:
        """版を照合済みの設計に、共通ルールで本文の変更を適用する。"""
        if (
            data.change_kind == "wording"
            and row.implementation_status == "implemented"
            and row.change_count
        ):
            raise BadRequestError(error_messages.SPECIFICATION_WORDING_WITH_PLAN)
        if row.kind != data.content.type:
            raise BadRequestError(error_messages.SPECIFICATION_KIND_IMMUTABLE)
        # 旧クライアントが送信を省いた追加項目を保存済み本文から補う。
        changes = data.content.model_dump(mode="json", exclude_unset=True)
        merged = {**row.content, **changes}
        preview = merged.get("representative_preview")
        if (
            isinstance(data.content, ScreenSpecification)
            and preview
            and "representative_preview" not in changes
        ):
            source_key = {"wireframe": "artboards", "html": "mockups"}.get(
                preview["kind"]
            )
            if (
                source_key is not None
                and source_key in changes
                and all(
                    item.get("id") != preview["target_id"]
                    for item in changes[source_key]
                )
            ):
                merged["representative_preview"] = None
        content = type(data.content).model_validate(merged)
        self._replace_content(db, row, data, content, user, data.change_kind)

    def _replace_content(
        self,
        db: Session,
        row: Specification,
        data: SpecificationCreate,
        content: SpecificationContent,
        user: User,
        change_kind: SpecificationChangeKind,
    ) -> None:
        """参照先と画像を照合し、本文を次の版として保存する。"""
        check_design_references(db, row.project_id, content, row.id)
        retain_specification_images(db, row.project_id, user.id, data.summary, content)
        row.title, row.summary, row.content = (
            data.title,
            data.summary,
            content.model_dump(mode="json"),
        )
        if row.status in {"approved", "in_review"}:
            row.status = "draft"
        row.version += 1
        row.updated_by = user.id
        self.record_revision(db, row, user.id, change_kind=change_kind)

    def status(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        version: int,
        status: str,
        user: User,
        *,
        pending_api_acknowledged: bool = False,
        proxy_reason: str | None = None,
    ):
        """承認依頼中の承認は、依頼先本人以外なら理由付きの代理として残す。"""
        approving = status == "approved"
        batch = (
            self.approvals.repository.lock_pending_approval(
                db, project_id, specification_id
            )
            if approving
            else None
        )
        row = self.lock_for_change(db, project_id, specification_id, user)
        self.check_version(row, version)
        if approving:
            self.approvals.check_unchanged(db, project_id, specification_id, batch)
        reason = None
        if batch is not None:
            self.check_locked_permissions(db, project_id, user, "requirement:review")
            reason = self.approvals.proxy_reason(batch, user, proxy_reason)
        self.stage_status(
            db, row, status, user, pending_api_acknowledged=pending_api_acknowledged
        )
        if batch is not None:
            self.approvals.settle(db, batch, row, user, reason)
        self.audit(db, row, user.id, "status_changed")
        return row

    def set_implementation(
        self,
        db: Session,
        project_id: int,
        data: SpecificationImplementationUpdate,
        user: User,
        *,
        commit: bool = True,
    ) -> SpecificationItems:
        """実装状態だけを変える。本文ではないため、版とレビュー状態は変えない。

        実装済みにすると、現在の版（または指定した版）を今の実装として記録する。
        """
        ids = set(data.specification_ids)
        rows = self.repository.lock_many(db, project_id, ids)
        if rows.keys() != ids:
            raise NotFoundError(error_messages.SPECIFICATION_NOT_FOUND)
        self.check_locked_permissions(db, project_id, user, "document:update")
        # 1件でも確認後に更新されていれば、読んでいない内容を実装済みにしない。
        for identifier, version in (data.versions or {}).items():
            if rows[identifier].version != version:
                self.check_version(rows[identifier], version)
        latest = (
            self.repository.latest_revision_numbers(db, ids)
            if data.implementation_status == "implemented"
            else {}
        )
        for row in rows.values():
            previous, previous_version = (
                row.implementation_status,
                row.implemented_version,
            )
            if data.implementation_status == "implemented":
                number = data.implemented_version or latest[row.id]
                count = (
                    len(self.changes_from(db, row, number))
                    if number != latest[row.id]
                    else 0
                )
                if (previous, previous_version, row.change_count) == (
                    "implemented",
                    number,
                    count,
                ):
                    continue
                row.implemented_version, row.change_count = number, count
                row.implemented_at = datetime.now(UTC)
            elif previous == data.implementation_status:
                continue
            else:
                row.change_count = 0
                # 廃止では、最後に動いていた版として残す。
                if data.implementation_status != "deprecated":
                    row.implemented_version = row.implemented_at = None
            row.implementation_status = data.implementation_status
            # 本文の更新ではないため、更新日時と「最近の変更」の順序を保つ。
            flag_modified(row, "updated_at")
            self.audit(
                db,
                row,
                user.id,
                "implementation_changed",
                commit=False,
                metadata={
                    "old_status": previous or "unset",
                    "new_status": data.implementation_status or "unset",
                    "old_implemented_version": previous_version,
                    "new_implemented_version": row.implemented_version,
                },
            )
        db.flush()
        if commit:
            db.commit()
        return [
            SpecificationListItem.model_validate(rows[identifier])
            for identifier in dict.fromkeys(data.specification_ids)
        ]

    def stage_status(
        self,
        db: Session,
        row: Specification,
        status: str,
        user: User,
        *,
        pending_api_acknowledged: bool = False,
    ):
        """同じルールで版を追加し、呼び出し側のトランザクション内に留める。"""
        if status in {
            "approved",
            "changes_requested",
        } and not self.authorization.has_project_permission(
            db,
            user=user,
            project_id=row.project_id,
            permission_code="requirement:review",
        ):
            raise ForbiddenError()
        if status == "approved" and self.repository.has_unresolved_comments(db, row.id):
            raise SpecificationUnresolvedCommentsError()
        if status in {"in_review", "approved"}:
            content = SpecificationRead.model_validate(row).content
            identifier = (
                content.path
                if isinstance(content, ApiSpecification)
                else content.route
                if isinstance(content, ScreenSpecification)
                else content.physical_name
            )
            without_route = isinstance(
                content, ScreenSpecification
            ) and content.screen_kind in {"modal", "drawer", "layout"}
            method_missing = (
                isinstance(content, ApiSpecification) and content.method is None
            )
            provisional_without_contract = (
                isinstance(content, ApiSpecification)
                and content.provisional
                and content.operation is None
            )
            if (
                method_missing
                or provisional_without_contract
                or not row.summary.strip()
                or (not identifier.strip() and not without_route)
            ):
                raise SpecificationReviewFieldsError()
        reviewed = (
            self.repository.revision_number(db, row.id, row.version)
            if row.status == "in_review" and status == "approved"
            else None
        )
        row.status, row.version, row.updated_by = status, row.version + 1, user.id
        self.record_revision(
            db,
            row,
            user.id,
            content_changed=False,
            reviewed=reviewed.snapshot if reviewed is not None else None,
            pending_api_acknowledged=pending_api_acknowledged
            and row.kind == "screen"
            and status == "approved",
        )

    def delete(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        version: int,
        user: User,
    ):
        row = self.lock_for_change(
            db, project_id, specification_id, user, "document:delete"
        )
        self.check_version(row, version)
        row.deleted_at = datetime.now(UTC)
        row.version += 1
        self.audit(db, row, user.id, "deleted")

    def review_thread_count(
        self, db: Session, project_id: int, specification_id: int
    ) -> int:
        row = self.get(db, project_id, specification_id, include_content=False)
        return self.repository.comment_count(db, row.id, roots_only=True)

    def comments(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        page: int = 1,
        page_size: int = 100,
    ):
        row = self.get(db, project_id, specification_id)
        comments = self.repository.comments(db, row.id, page, page_size)
        if not comments:
            return []
        authors = {
            user.id: user
            for user in db.scalars(
                select(User).where(
                    User.id.in_({comment.author_id for comment in comments})
                )
            )
        }
        storage = build_avatar_storage(db, authors.values())
        return [
            SpecificationCommentRead.model_validate(comment).model_copy(
                update={
                    "anchor_changed": anchor_digest(row, comment.field_path)
                    != comment.field_digest,
                    "author_name": authors[comment.author_id].name
                    if comment.author_id in authors
                    else "メンバー",
                    "author_avatar_url": build_comment_author_avatar_url(
                        authors.get(comment.author_id), storage
                    ),
                }
            )
            for comment in comments
        ]

    def comment(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        data: SpecificationCommentCreate,
        user: User,
        *,
        commit: bool = True,
    ):
        row = self.lock_for_change(db, project_id, specification_id, user)
        self.check_version(row, data.specification_version)
        snapshot = review_snapshot(row, data.field_path)
        if snapshot is None or not data.body.strip():
            raise BadRequestError(error_messages.SPECIFICATION_COMMENT_TARGET_INVALID)
        excerpt = (
            snapshot.rsplit("\n", 1)[0][:800]
            if "/area/" in data.field_path
            and data.field_path.startswith("content/artboards/")
            else snapshot[:800]
        )
        if data.quote is not None and data.quote_start is not None:
            parts = data.field_path.split("/")
            if (
                row.kind != "screen"
                or len(parts) != 4
                or parts[:2] != ["content", "mockups"]
                or parts[-1] not in {"html", "css"}
                or not data.quote.strip()
                or snapshot[data.quote_start : data.quote_start + len(data.quote)]
                != data.quote
            ):
                raise BadRequestError(
                    error_messages.SPECIFICATION_COMMENT_TARGET_INVALID
                )
            excerpt = data.quote
        if self.repository.comment_count(db, row.id) >= 500:
            raise BadRequestError(error_messages.SPECIFICATION_COMMENT_LIMIT)
        parent = (
            db.get(SpecificationComment, data.parent_id) if data.parent_id else None
        )
        if data.parent_id and (
            parent is None
            or parent.specification_id != row.id
            or parent.field_path != data.field_path
            or parent.parent_id is not None
        ):
            raise NotFoundError()
        comment = SpecificationComment(
            specification_id=row.id,
            parent_id=data.parent_id,
            is_resolved=data.parent_id is not None,
            author_id=user.id,
            field_path=data.field_path,
            field_snapshot=excerpt,
            field_digest=sha256(snapshot.encode("utf-8")).hexdigest(),
            quote_start=data.quote_start,
            specification_version=row.version,
            body=data.body.strip(),
        )
        db.add(comment)
        db.flush()
        bind_comment_images(
            db,
            project_id=project_id,
            kind="specification",
            images=comment.images,
            actor_id=user.id,
            image_ids=data.image_ids,
        )
        db.flush()
        self.audit(db, row, user.id, "commented", commit=commit)
        return SpecificationCommentRead.model_validate(comment)

    def resolve(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        comment_id: int,
        version: int,
        resolved: bool,
        user: User,
        *,
        commit: bool = True,
    ):
        row = self.lock_for_change(db, project_id, specification_id, user)
        comment = self.repository.comment(db, row.id, comment_id)
        if comment is None:
            raise NotFoundError(error_messages.SPECIFICATION_COMMENT_NOT_FOUND)
        if comment.parent_id is not None:
            raise BadRequestError("返信の解決は親の指摘で操作してください")
        raise_if_version_conflict(
            current_version=comment.version,
            requested_version=version,
            current=SpecificationCommentRead.model_validate(comment).model_dump(
                mode="json"
            ),
        )
        comment.is_resolved, comment.version = resolved, comment.version + 1
        action = "comment_resolved" if resolved else "comment_reopened"
        db.flush()
        self.audit(db, row, user.id, action, commit=commit)
        return SpecificationCommentRead.model_validate(comment).model_copy(
            update={
                "anchor_changed": anchor_digest(row, comment.field_path)
                != comment.field_digest
            }
        )

    def can_read_target(self, db: Session, user: User, project_id: int, kind: str):
        return self.authorization.has_project_permission(
            db,
            user=user,
            project_id=project_id,
            permission_code=TARGET_PERMISSIONS[kind],
        )

    def candidates(
        self,
        db: Session,
        project_id: int,
        kind: str,
        q: str,
        user: User,
        artifact_kind: str | None = None,
    ):
        if not self.can_read_target(db, user, project_id, kind):
            return []
        return [
            SpecificationLinkRead(
                target_type=cast(SpecificationTarget, kind),
                target_id=str(row["id"]),
                title=row["title"] or "名称未設定",
                container_id=row["container_id"],
                target_kind=row.get("target_kind"),
            )
            for row in self.repository.candidates(
                db, project_id, kind, q, artifact_kind
            )
        ]

    def links(self, db: Session, project_id: int, specification_id: int, user: User):
        row = self.get(db, project_id, specification_id, include_content=False)
        links = self.repository.links(db, row.id)
        result = []
        for kind, (model, column, *_) in TARGETS.items():
            selected = [link for link in links if getattr(link, column) is not None]
            if not selected or not self.can_read_target(db, user, project_id, kind):
                continue
            targets = {
                str(item["id"]): item
                for item in db.execute(
                    self.repository.target_query(project_id, kind).where(
                        model.id.in_([getattr(link, column) for link in selected])
                    )
                ).mappings()
            }
            for link in selected:
                target_id = str(getattr(link, column))
                target = targets.get(target_id)
                if target:
                    result.append(
                        SpecificationLinkRead(
                            id=link.id,
                            target_type=cast(SpecificationTarget, kind),
                            target_id=target_id,
                            title=target["title"] or "名称未設定",
                            container_id=target["container_id"],
                            target_kind=target.get("target_kind"),
                        )
                    )
        return sorted(result, key=lambda item: item.id or 0)

    def add_link(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        data: SpecificationLinkCreate,
        user: User,
    ):
        row = self.lock_for_change(db, project_id, specification_id, user)
        if not self.can_read_target(db, user, project_id, data.target_type):
            raise ForbiddenError()
        target = self.repository.target(
            db, project_id, data.target_type, data.target_id
        )
        if target is None:
            raise NotFoundError(error_messages.SPECIFICATION_TARGET_NOT_FOUND)
        if data.target_type == "specification" and target["id"] == row.id:
            raise BadRequestError(error_messages.SPECIFICATION_SELF_LINK)
        column = TARGETS[data.target_type][1]
        links = self.repository.links(db, row.id)
        if not any(str(getattr(link, column)) == str(target["id"]) for link in links):
            if len(links) >= 200:
                raise BadRequestError(error_messages.SPECIFICATION_LINK_LIMIT)
            db.add(SpecificationLink(specification_id=row.id, **{column: target["id"]}))
            self.audit(db, row, user.id, "linked")
        return self.links(db, project_id, specification_id, user)

    def delete_link(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        link_id: int,
        user: User,
    ):
        row = self.lock_for_change(db, project_id, specification_id, user)
        link = next(
            (item for item in self.repository.links(db, row.id) if item.id == link_id),
            None,
        )
        if link is None:
            raise NotFoundError(error_messages.SPECIFICATION_LINK_NOT_FOUND)
        db.delete(link)
        self.audit(db, row, user.id, "unlinked")

    def related(
        self, db: Session, project_id: int, kind: str, target_id: str, user: User
    ):
        if not self.can_read_target(db, user, project_id, kind):
            raise ForbiddenError()
        if self.repository.target(db, project_id, kind, target_id) is None:
            raise NotFoundError(error_messages.SPECIFICATION_TARGET_NOT_FOUND)
        return [
            SpecificationListItem.model_validate(row)
            for row in self.repository.related(db, project_id, kind, target_id)
        ]
