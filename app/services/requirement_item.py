"""要件サービスを定義するモジュール。"""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    DuplicateResourceError,
    ForbiddenError,
    NotFoundError,
)
from app.models.notification import NotificationTargetType
from app.models.requirement import (
    Requirement,
    RequirementDocument,
    RequirementRevision,
    RequirementSection,
)
from app.repositories.requirement_child import RequirementRevisionRepository
from app.repositories.requirement_document import RequirementDocumentRepository
from app.repositories.requirement_item import RequirementRepository
from app.repositories.requirement_section import RequirementSectionRepository
from app.schemas.requirement import (
    RequirementCreate,
    RequirementItemCounts,
    RequirementSectionItemCount,
    RequirementUpdate,
)
from app.services.body_image import retain_body_images
from app.services.change_log_formatter import (
    build_changed_field_snapshots,
    build_update_change_log_entry,
)
from app.services.conflict import (
    build_conflict_current,
    raise_duplicate_after_rollback,
    raise_if_version_conflict,
)
from app.services.notification import NotificationService
from app.services.project_user import ensure_project_users
from app.services.requirement_change_log import (
    RequirementChangeLogAction,
    RequirementChangeLogService,
    RequirementChangeLogTargetType,
)

AUTO_REQUIREMENT_CODE_PREFIX = "REQ"
AUTO_REQUIREMENT_CODE_RETRY_LIMIT = 5
REQUIREMENT_UPDATABLE_FIELDS = {
    "section_id",
    "requirement_code",
    "requirement_type",
    "category",
    "title",
    "description",
    "rationale",
    "acceptance_criteria",
    "priority",
    "status",
    "source",
    "owner_id",
    "approved_by",
    "approved_at",
}
REQUIREMENT_CONFLICT_CURRENT_FIELDS = (
    "section_id",
    "requirement_code",
    "requirement_type",
    "category",
    "title",
    "description",
    "rationale",
    "acceptance_criteria",
    "priority",
    "status",
    "source",
    "owner_id",
    "approved_by",
    "approved_at",
    "id",
    "document_id",
    "version",
    "created_by",
    "updated_by",
    "created_at",
    "updated_at",
)


def ensure_requirement_approval_allowed(
    requirement_in: RequirementCreate | RequirementUpdate,
    *,
    can_approve: bool,
    current: Requirement | None = None,
) -> None:
    """承認権限のない利用者が、要件を新しく承認済みにすることを拒否する。

    画面は変更のない項目も送り返すため、保存済みの値と同じ入力と、
    承認の取り下げ（空にする、承認済み以外へ戻す）は拒否しない。
    """
    if can_approve:
        return
    fields = requirement_in.model_fields_set
    if (
        (
            "status" in fields
            and requirement_in.status == "approved"
            and (current is None or current.status != "approved")
        )
        or (
            "approved_by" in fields
            and requirement_in.approved_by is not None
            and (current is None or current.approved_by != requirement_in.approved_by)
        )
        or (
            "approved_at" in fields
            and requirement_in.approved_at is not None
            and (current is None or current.approved_at is None)
        )
    ):
        raise ForbiddenError(error_messages.REQUIREMENT_ITEM_APPROVAL_FORBIDDEN)
    if (
        isinstance(requirement_in, RequirementUpdate)
        and current is not None
        and requirement_in.approved_at is not None
    ):
        # 画面は秒を落とした日時を送り返すため、差は拒否せず保存済みの日時を保つ。
        requirement_in.approved_at = current.approved_at


class RequirementService:
    """要件に関するビジネスロジックを提供する。"""

    def __init__(
        self,
        repository: RequirementRepository | None = None,
        document_repository: RequirementDocumentRepository | None = None,
        section_repository: RequirementSectionRepository | None = None,
        revision_repository: RequirementRevisionRepository | None = None,
        change_log_service: RequirementChangeLogService | None = None,
    ) -> None:
        """RequirementServiceを初期化する。

        Args:
            repository: 要件Repository。
            document_repository: 要件定義書Repository。
            section_repository: 要件定義セクションRepository。
            revision_repository: 要件改訂履歴Repository。
            change_log_service: 要件定義変更履歴Service。
        """
        self.repository = repository or RequirementRepository()
        self.document_repository = (
            document_repository or RequirementDocumentRepository()
        )
        self.section_repository = section_repository or RequirementSectionRepository()
        self.revision_repository = (
            revision_repository or RequirementRevisionRepository()
        )
        self.change_log_service = change_log_service or RequirementChangeLogService()

    def create_requirement(
        self,
        db: Session,
        *,
        project_id: int,
        requirement_in: RequirementCreate,
        actor_id: int | None = None,
        commit: bool = True,
        can_approve: bool = False,
    ) -> Requirement:
        """要件を作成する。

        Args:
            db: DBセッション。
            project_id: 要件を作成するプロジェクトID。
            requirement_in: 要件の作成入力値。
            actor_id: 操作ユーザーID。
            commit: Falseなら呼び出し側の操作と同じtransactionで確定する。
            can_approve: 要件を承認する権限があるか。

        Returns:
            作成された要件。

        Raises:
            NotFoundError: 要件定義書が存在しない、またはプロジェクトに属さない場合。
            DuplicateResourceError: requirement_codeが重複している場合。
        """
        self._get_document_in_project(
            db,
            project_id=project_id,
            document_id=requirement_in.document_id,
        )
        ensure_requirement_approval_allowed(requirement_in, can_approve=can_approve)
        if requirement_in.section_id is not None:
            self._get_section_in_document(
                db,
                document_id=requirement_in.document_id,
                section_id=requirement_in.section_id,
            )
        ensure_project_users(
            db, project_id, requirement_in, ("owner_id", "approved_by")
        )
        requested_requirement_code = self._normalize_requirement_code(
            requirement_in.requirement_code,
        )
        if (
            requested_requirement_code
            and self.repository.get_by_document_requirement_code(
                db,
                document_id=requirement_in.document_id,
                requirement_code=requested_requirement_code,
            )
        ):
            raise DuplicateResourceError(error_messages.REQUIREMENT_CODE_ALREADY_EXISTS)

        retry_limit = (
            1 if requested_requirement_code else AUTO_REQUIREMENT_CODE_RETRY_LIMIT
        )
        for attempt in range(retry_limit):
            requirement_code = requested_requirement_code or (
                self._generate_requirement_code(db, requirement_in.document_id)
            )
            normalized = requirement_in.model_copy(
                update={"requirement_code": requirement_code}
            )
            try:
                retain_body_images(
                    db,
                    project_id,
                    "requirement",
                    actor_id,
                    normalized.description,
                    normalized.rationale,
                    normalized.acceptance_criteria,
                )
                requirement = self.repository.create(
                    db,
                    requirement_in=normalized,
                    actor_id=actor_id,
                    commit=False,
                )
            except IntegrityError as exc:
                db.rollback()
                if requested_requirement_code or attempt == retry_limit - 1:
                    raise_duplicate_after_rollback(
                        db,
                        error_messages.REQUIREMENT_CODE_ALREADY_EXISTS,
                        exc,
                    )
                continue
            NotificationService().assignment_changed(
                db,
                project_id=project_id,
                actor_id=actor_id,
                target_type=NotificationTargetType.REQUIREMENT,
                target_id=requirement.id,
                version=requirement.version,
                previous_user_id=None,
                recipient_id=requirement.owner_id,
                title=requirement.title,
                document_id=requirement.document_id,
            )
            self._record_requirement_change_log(
                db,
                requirement=requirement,
                action=RequirementChangeLogAction.CREATED,
                new_value=self._build_revision_snapshot(requirement),
                changed_by=actor_id,
                commit=commit,
            )
            return requirement
        raise DuplicateResourceError(error_messages.REQUIREMENT_CODE_ALREADY_EXISTS)

    def list_requirements_paginated(
        self,
        db: Session,
        *,
        project_id: int,
        page: int,
        page_size: int,
        document_id: int | None = None,
        q: str | None = None,
        status: str | None = None,
        requirement_type: str | None = None,
        section_id: int | None = None,
        unclassified: bool = False,
        priority: str | None = None,
        owner_id: int | None = None,
        sort: str | None = None,
        sort_by: str | None = None,
        sort_order: str | None = None,
    ) -> tuple[list[Requirement], int]:
        """プロジェクト内の要件一覧をページング付きで取得する。

        Args:
            db: DBセッション。
            project_id: 一覧取得対象のプロジェクトID。
            page: 取得ページ番号。
            page_size: 1ページあたりの取得件数。
            document_id: 絞り込み対象の要件定義書ID。
            q: 検索キーワード。
            status: 絞り込み対象のステータス。
            requirement_type: 絞り込み対象の要件種別。
            section_id: 絞り込み対象の要件定義セクションID。
            unclassified: 章に属さない要件に絞り込む。
            priority: 絞り込み対象の優先度。
            owner_id: 絞り込み対象のオーナーID。
            sort: ソート指定。
            sort_by: ソート対象フィールド。
            sort_order: ソート順。

        Returns:
            要件一覧と総件数。

        Raises:
            NotFoundError: 指定された要件定義書がプロジェクトに属さない場合。
        """
        if section_id is not None and unclassified:
            raise BadRequestError()
        if document_id is not None:
            document = self._get_document_in_project(
                db,
                project_id=project_id,
                document_id=document_id,
            )
            document_ids = [document_id]
        else:
            document_ids = self.document_repository.list_ids_by_project(db, project_id)

        if not document_ids:
            return [], 0
        if section_id is not None:
            section = self._get_section_in_project(
                db,
                project_id=project_id,
                section_id=section_id,
            )
            if document_id is not None and section.document_id != document.id:
                raise NotFoundError(error_messages.REQUIREMENT_SECTION_NOT_FOUND)

        return self.repository.list_paginated(
            db,
            document_ids=document_ids,
            page=page,
            page_size=page_size,
            q=q,
            status=status,
            requirement_type=requirement_type,
            section_id=section_id,
            unclassified=unclassified,
            priority=priority,
            owner_id=owner_id,
            sort=sort,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    def document_item_counts(
        self, db: Session, project_id: int, document_id: int
    ) -> RequirementItemCounts:
        """対象の所属を確認し、検索前の件数を取得する。"""
        self._get_document_in_project(
            db, project_id=project_id, document_id=document_id
        )
        counts = self.repository.section_counts(db, document_id)
        return RequirementItemCounts(
            total=sum(counts.values()),
            unclassified=counts.get(None, 0),
            sections=[
                RequirementSectionItemCount(section_id=section_id, count=count)
                for section_id, count in counts.items()
                if section_id is not None
            ],
        )

    def get_requirement(
        self,
        db: Session,
        *,
        project_id: int,
        requirement_id: int,
    ) -> Requirement:
        """要件を取得する。

        Args:
            db: DBセッション。
            project_id: 取得対象のプロジェクトID。
            requirement_id: 取得対象の要件ID。

        Returns:
            取得した要件。

        Raises:
            NotFoundError: 要件が存在しない、またはプロジェクトに属さない場合。
        """
        requirement = self.repository.get_by_id(db, requirement_id)
        if requirement is None:
            raise NotFoundError(error_messages.REQUIREMENT_NOT_FOUND)

        self._get_document_in_project(
            db,
            project_id=project_id,
            document_id=requirement.document_id,
        )
        return requirement

    def update_requirement(
        self,
        db: Session,
        *,
        project_id: int,
        requirement_id: int,
        requirement_in: RequirementUpdate,
        actor_id: int | None = None,
        can_approve: bool = False,
    ) -> Requirement:
        """要件を更新し、改訂履歴を作成する。

        Args:
            db: DBセッション。
            project_id: 更新対象のプロジェクトID。
            requirement_id: 更新対象の要件ID。
            requirement_in: 要件の更新入力値。
            actor_id: 操作ユーザーID。
            can_approve: 要件を承認する権限があるか。

        Returns:
            更新された要件。

        Raises:
            NotFoundError: 要件が存在しない、またはプロジェクトに属さない場合。
            VersionConflictError: versionが一致しない場合。
            DuplicateResourceError: requirement_codeが重複している場合。
        """
        requirement = self.get_requirement(
            db,
            project_id=project_id,
            requirement_id=requirement_id,
        )
        db.refresh(requirement, with_for_update=True)
        raise_if_version_conflict(
            current_version=requirement.version,
            requested_version=requirement_in.version,
            current=build_conflict_current(
                requirement,
                REQUIREMENT_CONFLICT_CURRENT_FIELDS,
            ),
        )
        ensure_requirement_approval_allowed(
            requirement_in, can_approve=can_approve, current=requirement
        )

        if (
            "section_id" in requirement_in.model_fields_set
            and requirement_in.section_id is not None
        ):
            self._get_section_in_document(
                db,
                document_id=requirement.document_id,
                section_id=requirement_in.section_id,
            )

        ensure_project_users(
            db,
            project_id,
            requirement_in,
            ("owner_id", "approved_by"),
            current=requirement,
        )
        before_value = self._build_revision_snapshot(requirement)
        previous_owner_id = requirement.owner_id
        try:
            retain_body_images(
                db,
                project_id,
                "requirement",
                actor_id,
                requirement_in.description,
                requirement_in.rationale,
                requirement_in.acceptance_criteria,
            )
            updated_requirement = self.repository.update(
                db,
                requirement=requirement,
                requirement_in=requirement_in,
                actor_id=actor_id,
            )
            after_value = self._build_revision_snapshot(updated_requirement)
            NotificationService().assignment_changed(
                db,
                project_id=project_id,
                actor_id=actor_id,
                target_type=NotificationTargetType.REQUIREMENT,
                target_id=updated_requirement.id,
                version=updated_requirement.version,
                previous_user_id=previous_owner_id,
                recipient_id=updated_requirement.owner_id,
                title=updated_requirement.title,
                document_id=updated_requirement.document_id,
            )
            self.revision_repository.create(
                db,
                requirement_id=updated_requirement.id,
                version=updated_requirement.version,
                changed_by=actor_id,
                change_summary=requirement_in.change_summary,
                before_value=before_value,
                after_value=after_value,
                reason=requirement_in.reason,
            )
            self._record_requirement_update_change_log(
                db,
                requirement=updated_requirement,
                old_snapshot=before_value,
                new_snapshot=after_value,
                updated_fields=(
                    requirement_in.model_fields_set
                    - {"version", "reason", "change_summary"}
                )
                & REQUIREMENT_UPDATABLE_FIELDS,
                reason=requirement_in.reason,
                changed_by=actor_id,
            )
            db.commit()
            db.refresh(updated_requirement)
            return updated_requirement
        except IntegrityError as exc:
            raise_duplicate_after_rollback(
                db,
                error_messages.REQUIREMENT_CODE_ALREADY_EXISTS,
                exc,
            )

    def delete_requirement(
        self,
        db: Session,
        *,
        project_id: int,
        requirement_id: int,
        actor_id: int | None = None,
    ) -> None:
        """要件を論理削除する。

        Args:
            db: DBセッション。
            project_id: 削除対象のプロジェクトID。
            requirement_id: 削除対象の要件ID。
            actor_id: 操作ユーザーID。

        Raises:
            NotFoundError: 要件が存在しない、またはプロジェクトに属さない場合。
        """
        requirement = self.get_requirement(
            db,
            project_id=project_id,
            requirement_id=requirement_id,
        )
        before_value = self._build_revision_snapshot(requirement)
        self.repository.soft_delete(db, requirement=requirement, actor_id=actor_id)
        self._record_requirement_change_log(
            db,
            requirement=requirement,
            action=RequirementChangeLogAction.DELETED,
            old_value=before_value,
            changed_by=actor_id,
        )

    def list_revisions(
        self,
        db: Session,
        *,
        project_id: int,
        requirement_id: int,
    ) -> list[RequirementRevision]:
        """要件の改訂履歴一覧を取得する。

        Args:
            db: DBセッション。
            project_id: 取得対象のプロジェクトID。
            requirement_id: 改訂履歴を取得する要件ID。

        Returns:
            要件の改訂履歴一覧。

        Raises:
            NotFoundError: 要件が存在しない、またはプロジェクトに属さない場合。
        """
        requirement = self.get_requirement(
            db,
            project_id=project_id,
            requirement_id=requirement_id,
        )
        return self.revision_repository.list_by_requirement(db, requirement.id)

    def _get_document_in_project(
        self,
        db: Session,
        *,
        project_id: int,
        document_id: int,
    ) -> RequirementDocument:
        """プロジェクト内の要件定義書を取得する。

        Args:
            db: DBセッション。
            project_id: 所属確認対象のプロジェクトID。
            document_id: 取得対象の要件定義書ID。

        Returns:
            取得した要件定義書。

        Raises:
            NotFoundError: 要件定義書が存在しない、またはプロジェクトに属さない場合。
        """
        document = self.document_repository.get_by_id(db, document_id)
        if document is None or document.project_id != project_id:
            raise NotFoundError(error_messages.REQUIREMENT_DOCUMENT_NOT_FOUND)
        return document

    def _get_section_in_document(
        self,
        db: Session,
        *,
        document_id: int,
        section_id: int,
    ) -> RequirementSection:
        """要件定義書内のセクションを取得する。

        Args:
            db: DBセッション。
            document_id: 所属確認対象の要件定義書ID。
            section_id: 取得対象の要件定義セクションID。

        Returns:
            取得した要件定義セクション。

        Raises:
            NotFoundError: セクションが存在しない、または要件定義書に属さない場合。
        """
        section = self.section_repository.get_by_id(db, section_id)
        if section is None or section.document_id != document_id:
            raise NotFoundError(error_messages.REQUIREMENT_SECTION_NOT_FOUND)
        return section

    def _get_section_in_project(
        self,
        db: Session,
        *,
        project_id: int,
        section_id: int,
    ) -> RequirementSection:
        """プロジェクト内のセクションを取得する。

        Args:
            db: DBセッション。
            project_id: 所属確認対象のプロジェクトID。
            section_id: 取得対象の要件定義セクションID。

        Returns:
            取得した要件定義セクション。

        Raises:
            NotFoundError: セクションが存在しない、またはプロジェクトに属さない場合。
        """
        section = self.section_repository.get_by_id(db, section_id)
        if section is None:
            raise NotFoundError(error_messages.REQUIREMENT_SECTION_NOT_FOUND)
        self._get_document_in_project(
            db,
            project_id=project_id,
            document_id=section.document_id,
        )
        return section

    def _build_revision_snapshot(self, requirement: Requirement) -> dict[str, object]:
        """改訂履歴に保存する要件スナップショットを作成する。

        Args:
            requirement: スナップショット化する要件。

        Returns:
            改訂履歴に保存する要件情報。
        """
        return {
            "id": requirement.id,
            "document_id": requirement.document_id,
            "section_id": requirement.section_id,
            "requirement_code": requirement.requirement_code,
            "requirement_type": requirement.requirement_type,
            "category": requirement.category,
            "title": requirement.title,
            "description": requirement.description,
            "rationale": requirement.rationale,
            "acceptance_criteria": requirement.acceptance_criteria,
            "priority": requirement.priority,
            "status": requirement.status,
            "source": requirement.source,
            "owner_id": requirement.owner_id,
            "approved_by": requirement.approved_by,
            "version": requirement.version,
        }

    def _record_requirement_change_log(
        self,
        db: Session,
        *,
        requirement: Requirement,
        action: str,
        old_value: dict[str, object] | None = None,
        new_value: dict[str, object] | None = None,
        reason: str | None = None,
        changed_by: int | None = None,
        commit: bool = True,
    ) -> None:
        """要件の変更履歴を記録する。"""
        self.change_log_service.record(
            db,
            document_id=requirement.document_id,
            target_type=RequirementChangeLogTargetType.REQUIREMENT_ITEM,
            target_id=requirement.id,
            action=action,
            old_value=old_value,
            new_value=new_value,
            reason=reason,
            changed_by=changed_by,
            commit=commit,
        )

    def _record_requirement_update_change_log(
        self,
        db: Session,
        *,
        requirement: Requirement,
        old_snapshot: dict[str, object],
        new_snapshot: dict[str, object],
        updated_fields: set[str],
        reason: str | None = None,
        changed_by: int | None = None,
    ) -> None:
        """要件更新の変更履歴を記録する。"""
        changed_fields, old_value, new_value = build_changed_field_snapshots(
            old_snapshot,
            new_snapshot,
            updated_fields,
        )
        change_log_entry = build_update_change_log_entry(
            updated_fields=changed_fields,
            old_values=old_value,
            new_values=new_value,
            default_action=RequirementChangeLogAction.UPDATED,
        )
        if change_log_entry is None:
            return

        self._record_requirement_change_log(
            db,
            requirement=requirement,
            action=change_log_entry.action,
            old_value=change_log_entry.old_value,
            new_value=change_log_entry.new_value,
            reason=reason,
            changed_by=changed_by,
        )

    def _normalize_requirement_code(self, requirement_code: str | None) -> str | None:
        """リクエスト由来の要件コードを正規化する。

        Args:
            requirement_code: リクエストで受け取った要件コード。

        Returns:
            前後空白を除去した要件コード。空文字またはNoneの場合はNone。
        """
        if requirement_code is None:
            return None
        stripped = requirement_code.strip()
        return stripped or None

    def _generate_requirement_code(self, db: Session, document_id: int) -> str:
        """要件定義書内で次の要件コードを採番する。

        Args:
            db: DBセッション。
            document_id: 採番対象の要件定義書ID。

        Returns:
            `REQ-001` 形式の要件コード。
        """
        next_number = (
            self.repository.get_max_auto_requirement_number(db, document_id) + 1
        )
        return f"{AUTO_REQUIREMENT_CODE_PREFIX}-{next_number:03d}"
