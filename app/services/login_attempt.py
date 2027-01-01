"""ログイン試行回数制限のビジネスロジックを提供するモジュール。"""

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.config import settings
from app.core.exceptions import AccountActionRateLimitedError
from app.core.logging import client_ip_context
from app.core.security import verify_password
from app.models.user import User
from app.repositories.login_attempt import LoginAttemptRepository
from app.services.audit_log import AuditLogService
from app.services.request_limit import client_network

# 認証コードは、成功するまでに20回失敗すると止める。停止が明けた後は5回ごとに止める。
MFA_CODE_LIMIT = 20
MFA_CODE_RETRY = 5


class LoginAttemptService:
    """ログイン失敗回数と一時ロック状態を管理する。"""

    def __init__(self, repository: LoginAttemptRepository | None = None) -> None:
        """LoginAttemptServiceを初期化する。

        Args:
            repository: ログイン試行Repository。
        """
        self.repository = repository or LoginAttemptRepository()

    def normalize_email(self, email: str) -> str:
        """ログイン試行管理用にemailを正規化する。

        Args:
            email: 入力されたメールアドレス。

        Returns:
            前後空白を除去し、小文字化したメールアドレス。
        """
        return email.strip().lower()

    def client_key(self) -> str:
        """現在の要求の接続元を表す識別子を返す。"""
        return self.client_key_for(client_ip_context.get() or "unknown")

    @staticmethod
    def client_key_for(client_ip: str) -> str:
        """接続元のIPを保存せず、同じ利用元だけを見分ける識別子を作る。"""
        network = client_network(client_ip)
        return hmac.new(
            settings.secret_key.encode(),
            f"login-client:{network}".encode(),
            hashlib.sha256,
        ).hexdigest()

    def is_locked(self, db: Session, email: str) -> bool:
        """この接続元、またはメール全体がロック中か判定する。

        ほかの場所からの失敗では本人を止めない。接続元を変えながらの試行だけを、
        メール全体のゆるい上限で止める。

        Args:
            db: DBセッション。
            email: 入力されたメールアドレス。

        Returns:
            ロック中の場合はTrue。
        """
        normalized_email = self.normalize_email(email)
        now = datetime.now(UTC)
        expired = False
        for key in (self.client_key(), ""):
            attempt = self.repository.get_by_email(db, normalized_email, key)
            if attempt is None or attempt.locked_until is None:
                continue
            if attempt.locked_until > now:
                return True
            self.repository.reset(db, attempt)
            expired = True
        if expired:
            db.commit()
        return False

    def record_login_failure(self, db: Session, email: str) -> None:
        """ログイン失敗を、接続元との組とメール全体の両方に記録する。"""
        normalized_email = self.normalize_email(email)
        self.repository.delete_stale_clients(
            db, normalized_email, datetime.now(UTC) - timedelta(days=1)
        )
        # メール全体の行を先にロックし、並行する失敗と順序をそろえる。
        self._count(
            db, normalized_email, "", settings.login_account_max_failed_attempts
        )
        self._count(
            db,
            normalized_email,
            self.client_key(),
            settings.login_max_failed_attempts,
        )
        db.commit()

    def _count(
        self, db: Session, key: str, client_key: str, limit: int, *, resume: int = 0
    ) -> bool:
        """失敗を1回数え、上限でロックする。ロックした場合はTrueを返す。

        resumeは、ロックが明けた後に数え直す開始値。
        """
        now = datetime.now(UTC)
        attempt = self.repository.get_or_create(db, key, client_key)
        count = attempt.failed_count
        if attempt.locked_until is not None and attempt.locked_until <= now:
            count = resume
        count += 1
        locked = count >= limit
        self.repository.record_failure(
            db,
            login_attempt=attempt,
            failed_count=count,
            locked_until=now + timedelta(minutes=settings.login_lock_minutes)
            if locked
            else None,
            failed_at=now,
        )
        return locked

    def confirm_password(self, db: Session, user: User, password: str) -> bool:
        """ログイン後の本人確認を、ログインとは別の回数で制限する。

        ログイン側のロックには影響させず、奪われたセッションからの推測だけを止める。
        呼出元はUserを行ロックし、失敗時はそのtransactionを確定してよい状態にする。
        """
        key = self.confirmation_key(user.id)
        attempt = self.repository.get_by_email(db, key)
        if (
            attempt is not None
            and attempt.locked_until is not None
            and attempt.locked_until > datetime.now(UTC)
        ):
            raise AccountActionRateLimitedError(error_messages.PASSWORD_CHECK_LOCKED)
        if verify_password(password, user.hashed_password):
            if attempt is not None:
                self.repository.reset(db, attempt)
            return True
        self._count(db, key, "", settings.login_max_failed_attempts)
        db.commit()
        AuditLogService().record(
            db,
            event_type="account.password_confirmation.failed",
            actor_user_id=user.id,
            target_user_id=user.id,
        )
        return False

    @staticmethod
    def confirmation_key(user_id: int) -> str:
        """メールアドレスと重ならない、本人確認用の識別子。"""
        return f"confirm:{user_id}"

    @staticmethod
    def mfa_key(user_id: int) -> str:
        """認証コードの失敗を数える識別子。"""
        return f"mfa:{user_id}"

    def require_mfa_code_allowed(self, db: Session, user_id: int) -> None:
        """認証コードの入力を停止している間は、照合せずに断る。"""
        attempt = self.repository.get_by_email(db, self.mfa_key(user_id))
        if (
            attempt is not None
            and attempt.locked_until is not None
            and attempt.locked_until > datetime.now(UTC)
        ):
            raise AccountActionRateLimitedError(error_messages.MFA_CODE_LOCKED)

    def record_mfa_code_failure(self, db: Session, user_id: int) -> bool:
        """成功するまで失敗を累積し、上限で停止したときTrueを返す。

        停止が明けた後は少ない回数で再び止め、日をまたぐ試行の合計を抑える。
        """
        return self._count(
            db,
            self.mfa_key(user_id),
            "",
            MFA_CODE_LIMIT,
            resume=MFA_CODE_LIMIT - MFA_CODE_RETRY,
        )

    def reset_mfa_code(self, db: Session, user_id: int) -> None:
        """認証コードが一致したら、累積した失敗を消す。確定は呼出元で行う。"""
        attempt = self.repository.get_by_email(db, self.mfa_key(user_id))
        if attempt is not None:
            self.repository.reset(db, attempt)

    def reset(self, db: Session, email: str, *, commit: bool = True) -> None:
        """ログイン試行情報をリセットする。

        Args:
            db: DBセッション。
            email: 入力されたメールアドレス。
            commit: ログインセッション作成と同じトランザクションの場合はFalse。
        """
        normalized_email = self.normalize_email(email)
        for key in ("", self.client_key()):
            attempt = self.repository.get_by_email(db, normalized_email, key)
            if attempt is not None:
                self.repository.reset(db, attempt)
        if commit:
            db.commit()
