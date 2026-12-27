"""承認依頼中の設計を設計画面から承認したとき、結果を依頼へ反映する。"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import BadRequestError, ConflictError
from app.models.design_review_request import DesignReviewRequest
from app.models.notification import NotificationTargetType, NotificationType
from app.models.specification import Specification
from app.models.user import User
from app.repositories.design_review_request import DesignReviewRequestRepository
from app.services.audit_log import AuditLogService
from app.services.notification import NotificationService


class DesignDirectApprovalService:
    """依頼先以外による承認は、理由を添えた代理の記録として扱う。

    commitは呼び出し元に委ね、設計の承認・依頼・通知・監査を同時に確定する。
    """

    def __init__(self) -> None:
        self.repository = DesignReviewRequestRepository()

    def check_unchanged(
        self,
        db: Session,
        project_id: int,
        specification_id: int,
        batch: DesignReviewRequest | None,
    ) -> None:
        """設計のロックを待つ間に作られた依頼を、見落としたまま承認しない。"""
        current = self.repository.pending_approval(db, project_id, specification_id)
        if current is not batch:
            raise ConflictError(error_messages.DESIGN_APPROVAL_REQUEST_CHANGED)

    @staticmethod
    def proxy_reason(
        batch: DesignReviewRequest, user: User, reason: str | None
    ) -> str | None:
        """依頼先本人の承認には理由を求めず、代理としても残さない。"""
        if batch.reviewer_id == user.id:
            return None
        if not reason:
            raise BadRequestError(error_messages.DESIGN_PROXY_REASON_REQUIRED)
        return reason

    def settle(
        self,
        db: Session,
        batch: DesignReviewRequest,
        row: Specification,
        user: User,
        reason: str | None,
    ) -> None:
        """対象を承認済みにし、判断が残る対象がなければ依頼を閉じる。"""
        now = datetime.now(UTC)
        target = self.repository.target(db, batch, row.id)
        target.approved_by = user.id
        target.approved_at = now
        target.approved_version = row.version
        target.proxy_reason = reason
        db.flush()
        if not self.repository.has_open_targets(db, batch):
            batch.status = "approved"
            batch.decided_at = now
            batch.decided_by = user.id
        AuditLogService().record(
            db,
            event_type="design_review_request."
            + ("proxy_approved" if reason else "target_approved"),
            actor_user_id=user.id,
            target_user_id=batch.reviewer_id if reason else None,
            project_id=batch.project_id,
            resource_type="design_review_request",
            metadata={
                "request_id": str(batch.id),
                "kind": batch.kind,
                "status": batch.status,
                "specification_id": row.id,
                "version": row.version,
            },
            commit=False,
        )
        if reason:
            NotificationService().emit(
                db,
                recipient_ids={batch.reviewer_id},
                actor_id=user.id,
                project_id=batch.project_id,
                kind=NotificationType.DESIGN_PROXY_APPROVED,
                target_type=NotificationTargetType.SPECIFICATION,
                target_id=row.id,
                version=row.version,
                target_title=row.title,
                context={"subject_type": "revision", "subject_id": str(row.version)},
                excerpt=reason,
            )
