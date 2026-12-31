"""組織への招待と、本人の承諾による所属の作成。

管理者への応答は、宛先が登録済みかどうかで変えない。
"""

import hmac
import secrets
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Literal, cast
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.config import settings
from app.core.exceptions import (
    ConflictError,
    EmailUnavailableError,
    ForbiddenError,
    NotFoundError,
)
from app.core.security import get_password_hash
from app.models.rbac import Role
from app.models.tenant import Tenant, TenantMember
from app.models.tenant_invitation import TenantInvitation
from app.models.user import User
from app.repositories.account_action import AccountActionRepository
from app.repositories.tenant import TenantRepository
from app.repositories.tenant_invitation import TenantInvitationRepository
from app.schemas.tenant import TenantRoleKey
from app.schemas.tenant_invitation import (
    MyTenantInvitation,
    TenantInvitationCreate,
    TenantInvitationInspection,
    TenantInvitationRead,
    TenantInvitationRegister,
)
from app.services.audit_log import AuditLogService
from app.services.email import EmailService, OutgoingEmail, mail_name
from app.services.guest_invitation import secret_digest
from app.services.tenant import TenantService

INVITATION_LIFETIME = timedelta(days=7)


class TenantInvitationService:
    """招待・承諾・辞退を、組織をロックしてから確定する。"""

    def __init__(self) -> None:
        """組織の認可と所属の規則はTenantServiceと共有する。"""
        self.repository = TenantInvitationRepository()
        self.tenants = TenantRepository()
        self.accounts = AccountActionRepository()
        self.members = TenantService()
        self.audit = AuditLogService()
        self.email = EmailService()

    @staticmethod
    def _read(row: TenantInvitation, role_key: str) -> TenantInvitationRead:
        """期限切れは保存せず、読む時点で判定する。"""
        expired = row.status == "pending" and row.expires_at <= datetime.now(UTC)
        return TenantInvitationRead(
            id=row.id,
            email=row.email,
            display_name=row.display_name,
            department=row.department,
            position=row.position,
            role_key=cast(TenantRoleKey, role_key),
            status=cast(
                Literal["pending", "expired", "declined", "accepted"],
                "expired" if expired else row.status,
            ),
            email_delivery=cast(Literal["sent", "failed"], row.delivery_state),
            expires_at=row.expires_at,
            created_at=row.created_at,
        )

    def _record(
        self, db: Session, row: TenantInvitation, event: str, actor: int | None
    ) -> None:
        """宛先のメールアドレスは監査ログへ複製しない。"""
        self.audit.record(
            db,
            event_type=f"tenant.invitation_{event}",
            tenant_id=row.tenant_id,
            actor_user_id=actor,
            resource_type="tenant",
            resource_id=row.tenant_id,
        )

    def listing(self, db: Session, tenant_id: int) -> list[TenantInvitationRead]:
        """返答待ちと辞退の招待を返す。"""
        return [
            self._read(row, key) for row, key in self.repository.listing(db, tenant_id)
        ]

    def create(
        self, db: Session, tenant_id: int, data: TenantInvitationCreate, actor: User
    ) -> TenantInvitationRead:
        """宛先へ招待を送る。所属は本人が承諾するまで作らない。"""
        if db.info.get("demo_id"):
            return self._create_demo_member(db, tenant_id, data, actor.id)
        self.email.ensure_available()
        self.tenants.lock(db, tenant_id)
        role = self.members.role(db, data.role_key)
        if self.repository.pending(db, tenant_id, data.email):
            raise ConflictError(error_messages.TENANT_INVITATION_PENDING)
        # 自組織の所属は一覧で見えているため、重複だけは理由を伝える。
        identity = self.tenants.identity(db, data.email)
        member = identity and self.tenants.member(db, tenant_id, identity.id)
        if member and member.status != "removed":
            raise ConflictError(error_messages.TENANT_MEMBER_EXISTS)
        token = secrets.token_urlsafe(32)
        row = TenantInvitation(
            tenant_id=tenant_id,
            email=data.email,
            role_id=role.id,
            display_name=data.display_name,
            department=data.department,
            position=data.position,
            invited_by=actor.id,
            token_hash=secret_digest(token),
            expires_at=datetime.now(UTC) + INVITATION_LIFETIME,
        )
        db.add(row)
        db.commit()
        self._record(db, row, "created", actor.id)
        self._send(db, row, token, actor)
        return self._read(row, data.role_key)

    def _create_demo_member(
        self, db: Session, tenant_id: int, data: TenantInvitationCreate, actor: int
    ) -> TenantInvitationRead:
        """体験デモではメールを送らず、架空のユーザーをすぐに登録する。"""
        member = self.members.create_demo_user(db, tenant_id, data, actor)
        return TenantInvitationRead(
            id=UUID(int=member.id),
            **data.model_dump(exclude={"email"}),
            email=member.email,
            status="accepted",
            email_delivery="skipped",
            expires_at=member.joined_at,
            created_at=member.joined_at,
        )

    def resend(
        self, db: Session, tenant_id: int, identity: UUID, actor: User
    ) -> TenantInvitationRead:
        """新しいリンクを送り直し、以前のリンクは使えなくする。"""
        self.email.ensure_available()
        self.tenants.lock(db, tenant_id)
        row = self.repository.in_tenant(db, tenant_id, identity)
        if row is None or row.status != "pending":
            raise NotFoundError()
        role = db.get_one(Role, row.role_id)
        self.members.role(db, role.key)
        token = secrets.token_urlsafe(32)
        row.token_hash = secret_digest(token)
        row.expires_at = datetime.now(UTC) + INVITATION_LIFETIME
        row.invited_by = actor.id
        db.commit()
        self._record(db, row, "resent", actor.id)
        self._send(db, row, token, actor)
        return self._read(row, role.key)

    def cancel(self, db: Session, tenant_id: int, identity: UUID, actor: int) -> None:
        """返答待ちの招待を取り消す。辞退の表示も一覧から消す。"""
        self.tenants.lock(db, tenant_id)
        row = self.repository.in_tenant(db, tenant_id, identity)
        if row is None or row.status not in {"pending", "declined"}:
            raise NotFoundError()
        self.members.role(db, db.get_one(Role, row.role_id).key)
        row.status = "canceled"
        db.commit()
        self._record(db, row, "canceled", actor)

    def _send(
        self, db: Session, row: TenantInvitation, token: str, inviter: User
    ) -> None:
        """登録の有無で文面を変えない。送信に失敗しても招待は残す。"""
        tenant = db.get_one(Tenant, row.tenant_id)
        organization, name = mail_name(tenant.name), mail_name(inviter.name)
        origin = settings.frontend_public_url.rstrip("/")
        link = f"{origin}/organization-invitations/{row.id}#token={token}"
        text = (
            "Syncnestoの組織への招待が届いています。\n\n"
            f"組織: 「{organization}」\n招待した人: 「{name}」\n\n"
            f"内容を確認して、参加するかどうかを選んでください。\n{link}\n\n"
            f"有効期限は{INVITATION_LIFETIME.days}日です。"
            "承諾するまで、組織には参加しません。\n"
            "心当たりがない場合は操作せず、このメールを破棄してください。"
        )
        html = (
            "<p>Syncnestoの組織への招待が届いています。</p>"
            f"<p>組織: 「{escape(organization)}」<br>招待した人: 「{escape(name)}」</p>"
            f'<p><a href="{escape(link, quote=True)}">招待の内容を確認する</a></p>'
            f"<p>有効期限は{INVITATION_LIFETIME.days}日です。"
            "承諾するまで、組織には参加しません。</p>"
            "<p>心当たりがない場合は操作せず、このメールを破棄してください。</p>"
        )
        try:
            self.email.send(
                OutgoingEmail(
                    to=row.email,
                    subject="[Syncnesto] 組織への招待",
                    text=text,
                    html=html,
                    idempotency_key=f"tenant-invitation/{row.id}/{row.token_hash[:16]}",
                )
            )
            row.delivery_state = "sent"
        except EmailUnavailableError:
            row.delivery_state = "failed"
        db.commit()

    def _open(
        self,
        db: Session,
        identity: UUID,
        *,
        token: str | None = None,
        email: str | None = None,
    ) -> TenantInvitation:
        """招待を、メールのtokenか本人のメールで確かめてロックする。

        招待した管理者の権限も、承諾の時点で確かめ直す。
        """
        tenant_id = self.repository.tenant_id(db, identity)
        if tenant_id is None:
            raise NotFoundError()
        tenant = self.tenants.lock(db, tenant_id)
        row = self.repository.in_tenant(db, tenant_id, identity)
        if (
            tenant is None
            or tenant.status != "active"
            or row is None
            or row.status != "pending"
            or row.expires_at <= datetime.now(UTC)
        ):
            raise NotFoundError(error_messages.TENANT_INVITATION_UNAVAILABLE)
        proven = (
            hmac.compare_digest(row.token_hash, secret_digest(token))
            if token is not None
            else row.email == email
        )
        inviter = self.accounts.tenant_role(db, tenant_id, row.invited_by)
        role_key = db.get_one(Role, row.role_id).key
        if (
            not proven
            or inviter not in {"tenant_owner", "tenant_admin"}
            or (role_key == "tenant_owner" and inviter != "tenant_owner")
        ):
            raise NotFoundError(error_messages.TENANT_INVITATION_UNAVAILABLE)
        return row

    def _join(self, db: Session, row: TenantInvitation, user: User) -> None:
        """承諾した本人の所属を作る。古い案件の権限は復活させない。"""
        member = self.tenants.member(db, row.tenant_id, user.id)
        if member is not None and member.status != "removed":
            raise ConflictError(error_messages.TENANT_MEMBER_EXISTS)
        if member is None:
            member = TenantMember(
                tenant_id=row.tenant_id, user_id=user.id, role_id=row.role_id
            )
            db.add(member)
        else:
            member.version += 1
        member.role_id = row.role_id
        member.status = "active"
        member.display_name = row.display_name
        member.department = row.department
        member.position = row.position
        row.status = "accepted"
        row.responded_at = datetime.now(UTC)

    def inspect(
        self, db: Session, identity: UUID, token: str
    ) -> TenantInvitationInspection:
        """メールを受け取った本人へ、招待元と次の操作を返す。"""
        row = self._open(db, identity, token=token)
        result = TenantInvitationInspection(
            organization_name=db.get_one(Tenant, row.tenant_id).name,
            invited_by_name=db.get_one(User, row.invited_by).name,
            email=row.email,
            expires_at=row.expires_at,
            next_step="login"
            if self.accounts.email_in_use(db, row.email)
            else "register",
        )
        db.rollback()
        return result

    def register(
        self, db: Session, identity: UUID, data: TenantInvitationRegister
    ) -> None:
        """未登録の本人がアカウントを作り、同時に参加する。"""
        name = data.name.strip()
        row = self._open(db, identity, token=data.token)
        if not name or self.accounts.email_in_use(db, row.email):
            raise ConflictError(error_messages.TENANT_INVITATION_LOGIN)
        user = User(
            email=row.email,
            name=name,
            hashed_password=get_password_hash(data.password),
            created_by=row.invited_by,
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise ConflictError(error_messages.TENANT_INVITATION_LOGIN) from None
        self._join(db, row, user)
        db.commit()
        self._record(db, row, "accepted", user.id)

    def decline_by_token(self, db: Session, identity: UUID, token: str) -> None:
        """未登録・未ログインでも、メールを受け取った本人が辞退できる。"""
        self._decline(db, self._open(db, identity, token=token), None)

    def decline(self, db: Session, identity: UUID, user: User) -> None:
        """ログイン中の本人が辞退する。"""
        self._decline(db, self._open(db, identity, email=user.email), user.id)

    def _decline(self, db: Session, row: TenantInvitation, actor: int | None) -> None:
        """辞退を記録し、同じリンクを使えなくする。"""
        row.status = "declined"
        row.responded_at = datetime.now(UTC)
        db.commit()
        self._record(db, row, "declined", actor)

    def mine(self, db: Session, user: User) -> list[MyTenantInvitation]:
        """ログイン中の本人に届いている招待を返す。"""
        return [
            MyTenantInvitation(
                id=row.id,
                organization_name=organization,
                invited_by_name=inviter,
                expires_at=row.expires_at,
            )
            for row, organization, inviter in self.repository.for_email(
                db, user.email, datetime.now(UTC)
            )
        ]

    def accept(self, db: Session, identity: UUID, user: User) -> int:
        """本人の承諾で所属を作り、参加した組織の番号を返す。"""
        if db.info.get("demo_id"):
            raise ForbiddenError()
        row = self._open(db, identity, email=user.email)
        self._join(db, row, user)
        db.commit()
        self._record(db, row, "accepted", user.id)
        return row.tenant_id
