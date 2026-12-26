"""PostgreSQLの原子的なupsertでリクエスト回数を管理する。"""

from sqlalchemy import Integer, cast, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.request_limit import RequestLimit


class RequestLimitRepository:
    """全instanceが同じDB時刻・カウンターを使うRepository。"""

    def __init__(self, db: Session) -> None:
        """独立した短いトランザクションで使用するSessionを受け取る。"""
        self.db = db

    def consume(
        self,
        key: str,
        limit: int,
        *,
        group: str | None = None,
        group_limit: int = 6000,
        daily: bool = False,
        amount: int = 1,
    ) -> int:
        """上限内なら0、超過なら再試行までの秒数を返す。

        dailyを指定すると、1分ではなくUTCの1日で数える。

        groupを指定すると、同じ種類の要求全体の上限も確認する。個別の上限で
        拒否した要求は全体の回数に含めず、1つの利用元が全体の枠を使い切れない。
        """
        now = self.db.scalar(
            select(
                cast(func.floor(func.extract("epoch", func.clock_timestamp())), Integer)
            )
        )
        assert now is not None
        window = now // 60 * 60
        self.db.execute(delete(RequestLimit).where(RequestLimit.window_start < window))
        if daily:
            # 1日の最後の1分を時間枠とし、分単位の掃除で途中の回数を消さない。
            window = (now // 86400 + 1) * 86400 - 60
        shared = f"global:{group}" if group else None
        # 全体上限の到達後は個別の行を作らず、IPを増やす攻撃時の行数も制限する。
        full = (
            shared is not None
            and (
                self.db.scalar(
                    select(RequestLimit.count).where(
                        RequestLimit.key == shared, RequestLimit.window_start == window
                    )
                )
                or 0
            )
            >= group_limit
        )
        allowed = (
            not full
            and self._increment(key, window, limit, amount)
            and (shared is None or self._increment(shared, window, group_limit))
        )
        self.db.commit()
        return 0 if allowed else window + 60 - now

    def _increment(self, key: str, window: int, limit: int, amount: int = 1) -> bool:
        """上限に達した行を更新せず、並行要求による超過を防ぐ。"""
        statement = insert(RequestLimit).values(
            key=key, window_start=window, count=amount
        )
        statement = statement.on_conflict_do_update(
            index_elements=[RequestLimit.key],
            set_={"count": RequestLimit.count + amount},
            where=RequestLimit.count + amount <= limit,
        ).returning(RequestLimit.count)
        return self.db.scalar(statement) is not None
