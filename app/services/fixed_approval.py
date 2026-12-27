"""固定対象、指定本人、文書の例外と業務履歴を同じ境界で扱う。"""

from datetime import UTC, datetime
from uuid import uuid4

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    VersionConflictError,
)
from app.models.fixed_approval import (
    FixedApprovalEvent,
)
from app.services.artifact_release_snapshot import (
    digest,
)
from app.services.fixed_approval_core import FixedApprovalCore
from app.services.fixed_approval_notification import emit_fixed_approval


class FixedApprovalService(FixedApprovalCore):
    """取消先を社内申請とゲスト申請から選ぶ既存の入口。"""

    def cancel(self, original, user, project_id, approval_id, data):
        """現在の申請権限を持つ管理担当者が、理由付きで取消す。"""

        from app.repositories.guest_fixed_approval import GuestFixedApprovalRepository
        from app.services.guest_fixed_approval import GuestFixedApprovalService

        if GuestFixedApprovalRepository().binding(original, approval_id, project_id):
            return GuestFixedApprovalService().cancel(
                original, user, project_id, approval_id, data
            )

        def operation():
            with self.access(original, user, project_id, write=True) as (db, actor):
                row = self.get_row(
                    db, actor, project_id, approval_id, lock=True, write=True
                )
                if self.previous_event(self.repository.events(db, row.id), data):
                    return self.read(db, actor, project_id, row)
                if row.status != "requested" or row.version != data.version:
                    raise VersionConflictError(
                        {"version": row.version, "status": row.status}
                    )
                if not data.reason.strip():
                    raise BadRequestError(error_messages.FIXED_APPROVAL_REASON_REQUIRED)
                row.status, row.version, row.finalized_at = (
                    "cancelled",
                    2,
                    datetime.now(UTC),
                )
                db.flush()
                db.add(
                    FixedApprovalEvent(
                        id=uuid4(),
                        approval_id=row.id,
                        seq=2,
                        operation_id=data.operation_id,
                        operation_digest=digest(data.model_dump(mode="json")),
                        actor_id=actor.id,
                        action="cancelled",
                        reason=data.reason.strip(),
                        scope_digest=row.scope_digest,
                        observation={},
                    )
                )
                self.audit(db, actor, project_id, row.id, "cancelled")
                db.flush()
                emit_fixed_approval(db, row.id, "cancelled")
                return self.read(db, actor, project_id, row)

        return self.retry(operation)
