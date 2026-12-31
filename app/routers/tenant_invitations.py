"""組織への招待の管理と、本人による承諾のAPI。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.logging import client_ip_context
from app.core.tenant import get_current_tenant, require_tenant_admin
from app.db.session import get_db
from app.models.tenant import Tenant
from app.models.user import User
from app.routers.guest_invitations import InvitationRoute, same_origin
from app.schemas.tenant_invitation import (
    MyTenantInvitation,
    TenantInvitationAccepted,
    TenantInvitationCreate,
    TenantInvitationInspection,
    TenantInvitationRead,
    TenantInvitationRegister,
    TenantInvitationToken,
)
from app.services.request_limit import consume_email_request_budget, consume_mfa_budget
from app.services.tenant_invitation import TenantInvitationService

router = APIRouter(
    prefix="/tenants", tags=["tenant-invitations"], route_class=InvitationRoute
)
service = TenantInvitationService()


def _client_ip() -> str:
    """回数制限に使う接続元。"""
    return client_ip_context.get() or "unknown"


@router.get("/current/invitations", response_model=list[TenantInvitationRead])
def list_invitations(
    tenant: Tenant = Depends(get_current_tenant),
    _user: User = Depends(require_tenant_admin),
    db: Session = Depends(get_db),
):
    """返答待ちと辞退の招待を一覧する。"""
    return service.listing(db, tenant.id)


@router.post(
    "/current/invitations", response_model=TenantInvitationRead, status_code=201
)
def create_invitation(
    data: TenantInvitationCreate,
    tenant: Tenant = Depends(get_current_tenant),
    user: User = Depends(require_tenant_admin),
    db: Session = Depends(get_db),
):
    """メールアドレスへ組織への招待を送る。登録の有無は返さない。"""
    if not db.info.get("demo_id"):
        consume_email_request_budget(
            f"tenant-user:{tenant.id}:{data.email}", _client_ip()
        )
    return service.create(db, tenant.id, data, user)


@router.post(
    "/current/invitations/{invitation_id}/resend", response_model=TenantInvitationRead
)
def resend_invitation(
    invitation_id: UUID,
    tenant: Tenant = Depends(get_current_tenant),
    user: User = Depends(require_tenant_admin),
    db: Session = Depends(get_db),
):
    """新しいリンクで招待を送り直す。"""
    consume_email_request_budget(f"tenant-invitation:{invitation_id}", _client_ip())
    return service.resend(db, tenant.id, invitation_id, user)


@router.delete("/current/invitations/{invitation_id}", status_code=204)
def cancel_invitation(
    invitation_id: UUID,
    tenant: Tenant = Depends(get_current_tenant),
    user: User = Depends(require_tenant_admin),
    db: Session = Depends(get_db),
):
    """招待を取り消す。"""
    service.cancel(db, tenant.id, invitation_id, user.id)
    return Response(status_code=204)


@router.get("/invitations", response_model=list[MyTenantInvitation])
def list_my_invitations(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """本人に届いている招待を一覧する。"""
    return service.mine(db, user)


@router.post(
    "/invitations/{invitation_id}/accept", response_model=TenantInvitationAccepted
)
def accept_invitation(
    invitation_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """本人が承諾し、組織に参加する。"""
    return TenantInvitationAccepted(tenant_id=service.accept(db, invitation_id, user))


@router.post("/invitations/{invitation_id}/decline", status_code=204)
def decline_invitation(
    invitation_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """本人が辞退する。"""
    service.decline(db, invitation_id, user)
    return Response(status_code=204)


@router.post(
    "/invitations/{invitation_id}/inspect",
    response_model=TenantInvitationInspection,
    dependencies=[Depends(same_origin)],
)
def inspect_invitation(
    invitation_id: UUID, data: TenantInvitationToken, db: Session = Depends(get_db)
):
    """メールのリンクから招待の内容を確認する。"""
    consume_mfa_budget(str(invitation_id), _client_ip())
    return service.inspect(db, invitation_id, data.token)


@router.post(
    "/invitations/{invitation_id}/register",
    status_code=204,
    dependencies=[Depends(same_origin)],
)
def register_with_invitation(
    invitation_id: UUID, data: TenantInvitationRegister, db: Session = Depends(get_db)
):
    """未登録の本人がアカウントを作り、組織に参加する。"""
    consume_mfa_budget(str(invitation_id), _client_ip())
    service.register(db, invitation_id, data)
    return Response(status_code=204)


@router.post(
    "/invitations/{invitation_id}/decline-by-mail",
    status_code=204,
    dependencies=[Depends(same_origin)],
)
def decline_invitation_by_mail(
    invitation_id: UUID, data: TenantInvitationToken, db: Session = Depends(get_db)
):
    """メールを受け取った本人が、ログインせずに辞退する。"""
    consume_mfa_budget(str(invitation_id), _client_ip())
    service.decline_by_token(db, invitation_id, data.token)
    return Response(status_code=204)
