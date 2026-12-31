"""
DB model : UserテーブルのSQLAlchemyモデルを定義するモジュール
"""

from datetime import datetime
from enum import StrEnum
from secrets import token_urlsafe

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.core.config import settings
from app.db.base import Base
from app.models.comments import db_comment


class UserType(StrEnum):
    """ユーザー区分を表すEnum。"""

    INTERNAL = "internal"
    GUEST = "guest"


class User(Base):
    """Userテーブル"""

    __tablename__ = "users"
    __table_args__ = (
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
        {"comment": db_comment("ユーザー", "ユーザー情報を管理するテーブル")},
    )

    @validates("email")
    def _lower_email(self, _key: str, value: str) -> str:
        """登録の経路によらず、小文字にそろえて保存する。"""
        return value.lower()

    mfa_security_version: Mapped[int] = mapped_column(default=0, server_default="0")
    mfa_recovery_pending: Mapped[bool] = mapped_column(
        default=False, server_default="false"
    )
    mfa_user_handle: Mapped[str] = mapped_column(
        String(64),
        default=lambda: token_urlsafe(32),
        server_default=text("gen_random_uuid()::text"),
        comment=db_comment("WebAuthn本人識別子", "メールに依存しない不透明な識別子"),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True,
        index=True,
        comment=db_comment("ユーザーID", "ユーザーを一意に識別するID"),
    )
    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        index=True,
        comment=db_comment("メールアドレス", "ログインと通知に使用するメールアドレス"),
    )
    name: Mapped[str] = mapped_column(
        String(255),
        comment=db_comment("ユーザー名", "画面に表示するユーザー名"),
    )
    hashed_password: Mapped[str] = mapped_column(
        String(255),
        comment=db_comment(
            "ハッシュ化パスワード",
            "Argon2idでハッシュ化したパスワード",
        ),
    )
    password_change_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment=db_comment(
            "初回設定待ち", "本人のパスワード設定完了まで業務利用を制限する"
        ),
    )
    initial_password_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment=db_comment(
            "初回パスワード期限", "運営または組織管理者が発行したパスワードの期限"
        ),
    )
    department: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment=db_comment("部署", "ユーザーが所属する部署"),
    )
    position: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment=db_comment("役職", "ユーザーの役職"),
    )
    user_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=UserType.INTERNAL.value,
        server_default=UserType.INTERNAL.value,
        comment=db_comment(
            "ユーザー区分",
            "社内ユーザーまたはゲストユーザーなどの横断的なユーザー区分",
        ),
    )
    avatar_key: Mapped[str | None] = mapped_column(
        String(1000),
        nullable=True,
        default=settings.default_avatar_key,
        comment=db_comment(
            "アバターキー",
            "S3に保存したユーザーアイコン画像のオブジェクトキー",
        ),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        comment=db_comment("有効フラグ", "ログイン可能な有効ユーザーかを示すフラグ"),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment=db_comment("最終ログイン日時", "ユーザーが最後にログインした日時"),
    )
    email_changed_by_operator_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment=db_comment(
            "運営者によるメール変更日時",
            "変更の直後に、同じ運営者がMFA復旧まで進めるのを防ぐ",
        ),
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"),
        nullable=True,
        comment=db_comment("作成者ID", "このユーザーを作成したユーザーID"),
    )
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"),
        nullable=True,
        comment=db_comment("更新者ID", "このユーザーを最後に更新したユーザーID"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment=db_comment("バージョン", "楽観的排他制御に使用するバージョン番号"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        comment=db_comment("作成日時", "レコードが作成された日時"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        comment=db_comment("更新日時", "レコードが最後に更新された日時"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment=db_comment("削除日時", "論理削除された日時"),
    )

    def __repr__(self) -> str:
        """デバッグ用のユーザー表現を返す。

        Returns:
            ユーザーIDとemailを含む文字列表現。
        """
        return f"<User id={self.id} email={self.email}>"
