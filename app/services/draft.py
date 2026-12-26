"""下書き保存サービスを定義するモジュール。"""

from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    VersionConflictError,
)
from app.models.draft import Draft
from app.models.user import User
from app.repositories.draft import DraftRepository
from app.schemas.design_content import json_size
from app.schemas.draft import ConditionalDraftWrite, DraftFields, DraftRead, DraftUpsert
from app.services.authorization import AuthorizationService

DRAFT_TTL_DAYS = 30
# 設計本文1件の上限（500KB）を十分に超える大きさにする。
MAX_DRAFT_BYTES = 2_000_000
MAX_DRAFTS_PER_USER = 300


class DraftService:
    """下書き保存に関するビジネスロジックを提供する。"""

    def __init__(
        self,
        repository: DraftRepository | None = None,
        authorization_service: AuthorizationService | None = None,
    ) -> None:
        """DraftServiceを初期化する。"""
        self.repository = repository or DraftRepository()
        self.authorization_service = authorization_service or AuthorizationService()

    def list_drafts(
        self,
        db: Session,
        *,
        current_user: User,
        resource_type: str | None = None,
        project_id: int | None = None,
    ) -> list[Draft]:
        """所有者の下書き一覧を取得する。"""
        self._ensure_project_readable(
            db,
            current_user=current_user,
            project_id=project_id,
        )
        drafts = self.repository.list_by_owner(
            db,
            owner_user_id=current_user.id,
            resource_type=resource_type,
            project_id=project_id,
        )
        if project_id is not None:
            return drafts
        return [
            draft
            for draft in drafts
            if draft.project_id is None
            or self._has_project_read_permission(
                db,
                current_user=current_user,
                project_id=draft.project_id,
            )
        ]

    def get_draft(self, db: Session, *, current_user: User, draft_id: int) -> Draft:
        """所有者本人の下書きを取得する。"""
        draft = self.repository.get_by_id(db, draft_id)
        if draft is None or draft.owner_user_id != current_user.id:
            raise NotFoundError(error_messages.NOT_FOUND)
        self._ensure_project_readable(
            db,
            current_user=current_user,
            project_id=draft.project_id,
        )
        return draft

    def upsert_draft(
        self,
        db: Session,
        *,
        current_user: User,
        scope_key: str,
        draft_in: DraftUpsert,
    ) -> Draft:
        """scope_key単位で下書きを作成または更新する。"""
        self._ensure_project_readable(
            db,
            current_user=current_user,
            project_id=draft_in.project_id,
        )
        draft = self.repository.get_by_owner_scope(
            db,
            owner_user_id=current_user.id,
            scope_key=scope_key,
        )
        if draft is None:
            return self.repository.create(
                db, draft=self._new_draft(db, current_user, scope_key, draft_in)
            )
        # 競合の応答は保存済みの内容を含むため、取得と同じ権限を求める。
        self._ensure_project_readable(
            db,
            current_user=current_user,
            project_id=draft.project_id,
        )
        if draft_in.version is not None and draft.version != draft_in.version:
            raise VersionConflictError(current=self._build_current(draft))
        self._apply(draft, draft_in)
        db.commit()
        db.refresh(draft)
        return draft

    def _new_draft(
        self, db: Session, user: User, scope_key: str, draft_in: DraftFields
    ) -> Draft:
        """期限切れを片付けてから、本人の件数を確認する。"""
        self._validate(scope_key, draft_in)
        if (
            self.repository.count_active(
                db, owner_user_id=user.id, now=datetime.now(UTC)
            )
            >= MAX_DRAFTS_PER_USER
        ):
            raise BadRequestError(
                "保存できる下書きは300件までです。不要な下書きを削除してください"
            )
        return Draft(
            tenant_id=db.info["tenant_id"],
            owner_user_id=user.id,
            scope_key=scope_key,
            resource_type=draft_in.resource_type,
            resource_id=draft_in.resource_id,
            project_id=draft_in.project_id,
            schema_version=draft_in.schema_version,
            content=draft_in.content,
            expires_at=datetime.now(UTC) + timedelta(days=DRAFT_TTL_DAYS),
        )

    @staticmethod
    def _validate(scope_key: str, draft_in: DraftFields) -> None:
        """列の長さと、保存する内容の大きさを確認する。"""
        if len(scope_key) > 255 or len(draft_in.resource_type) > 100:
            raise BadRequestError("下書きの対象を確認してください")
        if json_size(draft_in.content) > MAX_DRAFT_BYTES:
            raise BadRequestError("下書きは2MB以内にしてください")

    def _apply(self, draft: Draft, draft_in: DraftFields) -> None:
        self._validate(draft.scope_key, draft_in)
        draft.resource_type = draft_in.resource_type
        draft.resource_id = draft_in.resource_id
        draft.project_id = draft_in.project_id
        draft.schema_version = draft_in.schema_version
        draft.content = draft_in.content
        draft.expires_at = datetime.now(UTC) + timedelta(days=DRAFT_TTL_DAYS)
        draft.version += 1

    def _commit_snapshot(self, db: Session, draft: Draft) -> DraftRead:
        # ロック解放後に読み直すと、次の書き手が保存した版を返してしまう。
        db.flush()
        result = DraftRead.model_validate(draft)
        db.commit()
        return result

    def _lock_current(
        self, db: Session, user: User, draft_id: int, version: int
    ) -> Draft:
        draft = self.repository.lock_owned(db, owner_user_id=user.id, draft_id=draft_id)
        if draft is None:
            # 削除後の同名再作成や別の所有者の内容を開示しない。
            raise VersionConflictError(current={})
        self._ensure_project_readable(
            db, current_user=user, project_id=draft.project_id
        )
        if draft.version != version:
            raise VersionConflictError(current={})
        return draft

    def save_if_current(
        self,
        db: Session,
        *,
        current_user: User,
        scope_key: str,
        draft_in: ConditionalDraftWrite,
    ) -> DraftRead:
        """作成は一意制約、更新は取得済みの同じ対象・版だけに限定する。"""
        if draft_in.draft_id is None:
            self._ensure_project_readable(
                db, current_user=current_user, project_id=draft_in.project_id
            )
            try:
                draft = self._new_draft(db, current_user, scope_key, draft_in)
                db.add(draft)
                return self._commit_snapshot(db, draft)
            except IntegrityError as error:
                db.rollback()
                constraint = getattr(
                    getattr(error.orig, "diag", None), "constraint_name", None
                )
                if (
                    getattr(error.orig, "pgcode", None) == "23505"
                    and constraint == "uq_drafts_owner_scope"
                ):
                    raise VersionConflictError(current={}) from None
                raise

        assert draft_in.version is not None
        draft = self._lock_current(
            db, current_user, draft_in.draft_id, draft_in.version
        )
        if (
            draft.scope_key != scope_key
            or draft.project_id != draft_in.project_id
            or draft.resource_type != draft_in.resource_type
            or draft.resource_id != draft_in.resource_id
            or draft.schema_version != draft_in.schema_version
        ):
            raise VersionConflictError(current={})
        self._apply(draft, draft_in)
        return self._commit_snapshot(db, draft)

    def delete_if_current(
        self, db: Session, *, current_user: User, draft_id: int, version: int
    ) -> None:
        """表示した下書きが更新されていない場合だけ破棄する。"""
        draft = self._lock_current(db, current_user, draft_id, version)
        self.repository.delete(db, draft=draft)

    def delete_draft(self, db: Session, *, current_user: User, draft_id: int) -> None:
        """所有者本人の下書きを削除する。"""
        draft = self.get_draft(db, current_user=current_user, draft_id=draft_id)
        self.repository.delete(db, draft=draft)

    def delete_expired_drafts(self, db: Session, *, now: datetime | None = None) -> int:
        """期限切れ下書きを削除する。"""
        return self.repository.delete_expired(db, now=now or datetime.now(UTC))

    def _ensure_project_readable(
        self,
        db: Session,
        *,
        current_user: User,
        project_id: int | None,
    ) -> None:
        """project_id付き下書きの閲覧権限を確認する。"""
        if project_id is None:
            return
        if not self._has_project_read_permission(
            db,
            current_user=current_user,
            project_id=project_id,
        ):
            raise ForbiddenError()

    def _has_project_read_permission(
        self,
        db: Session,
        *,
        current_user: User,
        project_id: int,
    ) -> bool:
        """プロジェクト閲覧権限があるか判定する。"""
        return self.authorization_service.has_project_permission(
            db,
            user=current_user,
            project_id=project_id,
            permission_code="project:read",
        )

    def _build_current(self, draft: Draft) -> dict[str, object]:
        """VERSION_CONFLICT current payloadを作成する。"""
        return {
            "id": draft.id,
            "scope_key": draft.scope_key,
            "resource_type": draft.resource_type,
            "resource_id": draft.resource_id,
            "project_id": draft.project_id,
            "schema_version": draft.schema_version,
            "content": draft.content,
            "version": draft.version,
            "updated_at": draft.updated_at,
            "expires_at": draft.expires_at,
        }
