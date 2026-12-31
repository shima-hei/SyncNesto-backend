"""
ユーザーに関するPydanticスキーマを定義するモジュール。

リクエスト（作成）およびレスポンス（読み取り）で使用するデータ構造を定義する。
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator

from app.models.user import UserType
from app.schemas.demo import DemoStatus
from app.schemas.email_address import EmailAddress


class UserBase(BaseModel):
    """
    ユーザーschemaの共通フィールドを定義する基底schema
    """

    email: EmailAddress
    name: str


class UserCreate(UserBase):
    """
    ユーザー登録リクエストで受け取るschema。
    password は平文で受け取るが、DBには保存せず hashed_password に変換して保存する。
    """

    password: str
    department: str | None = None
    position: str | None = None
    user_type: UserType = UserType.INTERNAL
    is_active: bool = True
    system_role_keys: list[str] = Field(default_factory=list)


class UserUpdate(BaseModel):
    """ユーザー更新リクエストで受け取るschema。"""

    version: int
    email: EmailAddress | None = None
    name: str | None = None
    department: str | None = None
    position: str | None = None
    user_type: UserType | None = None
    is_active: bool | None = None
    system_role_keys: list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_password(cls, data: Any) -> Any:
        """パスワードの指定を黙って無視せず拒否する。変更なしのnullは許す。"""
        if isinstance(data, dict) and data.get("password") is not None:
            raise ValueError("パスワードは本人宛ての再設定メールから変更してください")
        return data


class UserProfileUpdate(BaseModel):
    """本人プロフィール更新リクエストで受け取るschema。"""

    version: int
    name: str | None = None

    model_config = {"extra": "forbid"}


class RoleRead(BaseModel):
    """ロール読み取り時に返すschema。"""

    key: str
    name: str

    model_config = {"from_attributes": True}


class UserSummary(UserBase):
    """ユーザー選択や担当者表示で返す軽量schema。"""

    id: int
    avatar_url: str | None = None
    user_type: UserType
    is_active: bool


class UserSummaryListResponse(BaseModel):
    """軽量ユーザー一覧レスポンスschema。"""

    items: list[UserSummary]


class UserRead(UserBase):
    """ユーザー読み取り時に返すschema。"""

    id: int
    version: int
    department: str | None = None
    position: str | None = None
    avatar_url: str | None = None
    user_type: UserType
    is_active: bool
    last_login_at: datetime | None = None
    created_by: int | None = None
    updated_by: int | None = None
    system_roles: list[RoleRead] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class UserListItem(UserBase):
    """ユーザー一覧で返す軽量schema。"""

    id: int
    department: str | None = None
    position: str | None = None
    avatar_url: str | None = None
    user_type: UserType
    is_active: bool
    last_login_at: datetime | None = None
    system_roles: list[RoleRead] = Field(default_factory=list)


class UserListResponse(BaseModel):
    """ユーザー一覧レスポンスschema。"""

    items: list[UserListItem]
    total: int
    page: int
    page_size: int


class CurrentUserRead(UserRead):
    """現在のログインユーザー読み取り時に返すschema。"""

    demo: DemoStatus | None = None
    review_access_expires_at: datetime | None = None
    guest_workspace_only: bool = Field(
        default=False, exclude_if=lambda value: not value
    )
    password_change_required: bool = False
    initial_password_expires_at: datetime | None = None


class InitialPasswordConfirm(BaseModel):
    """初回ログイン済みの本人が選ぶパスワード。"""

    current_password: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=12, max_length=128)
    model_config = {"extra": "forbid"}


class UserLogin(BaseModel):
    """
    ユーザーログインリクエストで受け取るschema。
    password は平文で受け取る。
    """

    email: EmailAddress
    password: str


class UserLoginResponse(BaseModel):
    """
    ログイン成功時のレスポンスschema。
    """

    message: str
    next_step: str = "authenticated"
    password_change_required: bool = False
    access_token: str | None = None
    token_type: str | None = None
