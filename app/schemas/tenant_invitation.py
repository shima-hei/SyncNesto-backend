"""組織への招待のAPI契約。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.email_address import EmailAddress
from app.schemas.tenant import TenantRoleKey


class TenantInvitationCreate(BaseModel):
    """登録の有無を問わず、同じ入力で招待する。"""

    model_config = ConfigDict(extra="forbid")
    email: EmailAddress
    display_name: str = Field(min_length=1, max_length=255)
    department: str | None = Field(default=None, max_length=255)
    position: str | None = Field(default=None, max_length=255)
    role_key: TenantRoleKey = "tenant_member"


class TenantInvitationRead(BaseModel):
    """管理者が入力した情報だけを返し、登録の有無や本人の氏名は返さない。

    skippedは、メールを送らず直ちに登録する体験デモを表す。
    """

    id: UUID
    email: str
    display_name: str
    department: str | None
    position: str | None
    role_key: TenantRoleKey
    status: Literal["pending", "expired", "declined", "accepted"]
    email_delivery: Literal["sent", "failed", "skipped"]
    expires_at: datetime
    created_at: datetime


class TenantInvitationToken(BaseModel):
    """URLやログに載せないメールtoken。"""

    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=40, max_length=200, repr=False)


class TenantInvitationRegister(TenantInvitationToken):
    """未登録の宛先の本人が、氏名とパスワードを決めて参加する。"""

    name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=12, max_length=128, repr=False)


class TenantInvitationInspection(BaseModel):
    """メールを受け取った本人に、招待元と次の操作だけを返す。"""

    organization_name: str
    invited_by_name: str
    email: str
    expires_at: datetime
    next_step: Literal["login", "register"]


class MyTenantInvitation(BaseModel):
    """ログイン中の本人に届いている招待。"""

    id: UUID
    organization_name: str
    invited_by_name: str
    expires_at: datetime


class TenantInvitationAccepted(BaseModel):
    """承諾後に開く組織。"""

    tenant_id: int
