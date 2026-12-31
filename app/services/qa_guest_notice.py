"""招待ゲストへのQ&A通知と、回答者にできる参加中ゲストの判定（QA-007・QA-008）。"""

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.notification import NotificationType
from app.models.project import Project
from app.models.qa import QaItem
from app.models.user import User
from app.repositories.artifact_publication_access import PublicationAccessRepository

SHARED_QA_TARGET = "shared_qa_item"
# 共有通知の種別。社内通知の種別名と分け、ゲスト向けの一覧だけで使う。
GUEST_QA_KINDS = {
    NotificationType.ASSIGNED: "qa_assigned",
    NotificationType.QA_ANSWERED: "qa_answered",
    NotificationType.QA_RETURNED: "qa_returned",
    NotificationType.QA_RESOLVED: "qa_resolved",
    NotificationType.QA_DUE: "qa_due",
}
_NAMESPACE = UUID("6f3c5b0e-6a8e-4c2f-9a57-0b6a3f1d2c41")


class QaGuestAccess:
    """参加資格は固定版公開と同じ条件（期限・失効・世代・所属外）で判定する。"""

    def __init__(self) -> None:
        self.access = PublicationAccessRepository()

    def participants(self, project_id: int, user_ids=None):
        """案件に現在有効な参加を持つ招待ゲストの参加行を返すquery。"""
        part = self.access.current_participations().subquery()
        query = select(part).where(part.c.project_id == project_id)
        if user_ids is not None:
            query = query.where(part.c.user_id.in_(user_ids))
        return query

    def answerers(self, db: Session, project_id: int):
        part = self.participants(project_id).subquery()
        return db.execute(
            select(
                User.id,
                User.name,
                part.c.display_label,
                part.c.expires_at,
            )
            .join(part, part.c.user_id == User.id)
            .order_by(User.name, User.id)
        ).all()

    def is_participant(self, db: Session, project_id: int, user_id: int) -> bool:
        return db.execute(self.participants(project_id, [user_id])).first() is not None

    def notify(
        self,
        db: Session,
        item: QaItem,
        actor_id: int | None,
        kind: NotificationType,
        recipient_ids: set[int],
        *,
        version: int,
    ) -> None:
        """顧客公開の質問だけ、参加中の招待ゲストへ共有通知を残す。

        通知は参加世代に結び付け、再招待や失効で古い通知を表示しない。
        件名は保存せず、表示時に現在の質問から投影する。
        """
        guest_kind = GUEST_QA_KINDS.get(kind)
        recipients = recipient_ids - {actor_id}
        if item.visibility != "customer" or guest_kind is None or not recipients:
            return
        rows = db.execute(self.participants(item.project_id, recipients)).mappings()
        tenant_id = None
        table = Base.metadata.tables["notifications"]
        for row in rows:
            if tenant_id is None:
                tenant_id = db.scalar(
                    select(Project.tenant_id).where(Project.id == item.project_id)
                )
            notice = uuid5(_NAMESPACE, f"{row['id']}:{item.id}:v{version}:{guest_kind}")
            db.execute(
                insert(table)
                .values(
                    tenant_id=tenant_id,
                    project_id=item.project_id,
                    recipient_user_id=row["user_id"],
                    type=guest_kind,
                    actor_user_id=actor_id,
                    target_type=SHARED_QA_TARGET,
                    target_id=str(notice),
                    event_key=f"{guest_kind}:{notice}",
                    snapshot={},
                    context={
                        "participation_id": str(row["id"]),
                        "qa_item_id": item.id,
                    },
                )
                .on_conflict_do_nothing(
                    index_elements=["event_key", "recipient_user_id"]
                )
            )
