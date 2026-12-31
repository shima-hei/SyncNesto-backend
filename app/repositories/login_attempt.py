"""ログイン試行回数Repositoryを定義するモジュール。"""

from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.login_attempt import LoginAttempt


class LoginAttemptRepository:
    """LoginAttemptテーブルへのデータアクセス処理を提供するRepository。

    client_keyの空文字は、接続元によらないメール全体の合計を表す。
    """

    def get_by_email(
        self, db: Session, email: str, client_key: str = ""
    ) -> LoginAttempt | None:
        """メールアドレスと接続元の組に一致する試行情報を取得する。"""
        return (
            db.query(LoginAttempt)
            .filter(LoginAttempt.email == email, LoginAttempt.client_key == client_key)
            .first()
        )

    def get_or_create(
        self, db: Session, email: str, client_key: str = ""
    ) -> LoginAttempt:
        """試行情報を行ロックして取得する。同時の失敗も数え落とさない。"""
        db.execute(
            insert(LoginAttempt)
            .values(email=email, client_key=client_key, failed_count=0)
            .on_conflict_do_nothing(index_elements=["email", "client_key"])
        )
        return (
            db.query(LoginAttempt)
            .filter(LoginAttempt.email == email, LoginAttempt.client_key == client_key)
            .populate_existing()
            .with_for_update()
            .one()
        )

    def record_failure(
        self,
        db: Session,
        *,
        login_attempt: LoginAttempt,
        failed_count: int,
        locked_until: datetime | None,
        failed_at: datetime,
    ) -> LoginAttempt:
        """ログイン失敗情報を保存する。

        Args:
            db: DBセッション。
            login_attempt: 更新対象のログイン試行情報。
            failed_count: 更新後の連続失敗回数。
            locked_until: ロック期限日時。
            failed_at: 失敗日時。

        Returns:
            更新されたログイン試行情報。
        """
        login_attempt.failed_count = failed_count
        login_attempt.locked_until = locked_until
        login_attempt.last_failed_at = failed_at
        db.flush()
        return login_attempt

    def reset(self, db: Session, login_attempt: LoginAttempt) -> LoginAttempt:
        """ログイン試行情報をリセットする。

        Args:
            db: DBセッション。
            login_attempt: リセット対象のログイン試行情報。

        Returns:
            リセットされたログイン試行情報。
        """
        login_attempt.failed_count = 0
        login_attempt.locked_until = None
        login_attempt.last_failed_at = None
        db.flush()
        return login_attempt

    def delete_stale_clients(self, db: Session, email: str, before: datetime) -> None:
        """以前の接続元ごとの記録を消し、同じメールの行を増やし続けない。"""
        db.execute(
            delete(LoginAttempt).where(
                LoginAttempt.email == email,
                LoginAttempt.client_key != "",
                LoginAttempt.last_failed_at < before,
            )
        )
