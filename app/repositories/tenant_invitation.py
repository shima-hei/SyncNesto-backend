"""組織への招待のDBアクセス。変更はServiceのトランザクションにまとめる。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.rbac import Role
from app.models.tenant import Tenant
from app.models.tenant_invitation import TenantInvitation
from app.models.user import User


class TenantInvitationRepository:
    """組織または宛先を必ず条件に含めて招待を扱う。"""

    def listing(self, db: Session, tenant_id: int):
        """承諾前と辞退の招待を、新しい順に返す。"""
        return (
            db.query(TenantInvitation, Role.key)
            .join(Role, Role.id == TenantInvitation.role_id)
            .filter(
                TenantInvitation.tenant_id == tenant_id,
                TenantInvitation.status.in_(("pending", "declined")),
            )
            .order_by(TenantInvitation.created_at.desc(), TenantInvitation.id)
            .all()
        )

    def in_tenant(
        self, db: Session, tenant_id: int, identity: UUID
    ) -> TenantInvitation | None:
        """組織内の招待をロックして取得する。"""
        return (
            db.query(TenantInvitation)
            .filter(
                TenantInvitation.id == identity,
                TenantInvitation.tenant_id == tenant_id,
            )
            .populate_existing()
            .with_for_update()
            .first()
        )

    def pending(self, db: Session, tenant_id: int, email: str) -> bool:
        """同じ宛先に返答待ちの招待があるか確認する。"""
        return (
            db.query(TenantInvitation.id)
            .filter(
                TenantInvitation.tenant_id == tenant_id,
                TenantInvitation.email == email,
                TenantInvitation.status == "pending",
            )
            .first()
            is not None
        )

    def tenant_id(self, db: Session, identity: UUID) -> int | None:
        """組織を先にロックするため、招待先の組織だけを読む。"""
        return db.scalar(
            db.query(TenantInvitation.tenant_id)
            .filter(TenantInvitation.id == identity)
            .statement
        )

    def for_email(self, db: Session, email: str, now: datetime):
        """本人のメール宛で、期限内の返答待ちだけを組織名と招待者名付きで返す。"""
        return (
            db.query(TenantInvitation, Tenant.name, User.name)
            .join(Tenant, Tenant.id == TenantInvitation.tenant_id)
            .join(User, User.id == TenantInvitation.invited_by)
            .filter(
                TenantInvitation.email == email,
                TenantInvitation.status == "pending",
                TenantInvitation.expires_at > now,
                Tenant.status == "active",
            )
            .order_by(TenantInvitation.created_at.desc())
            .all()
        )
