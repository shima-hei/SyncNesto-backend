"""REQ-001のような自動採番コードの、次に使う番号の起点を求める。"""

from sqlalchemy import BigInteger, ColumnElement, cast, func, literal, select
from sqlalchemy.orm import Session

MAX_AUTO_NUMBER = 999_999_999


def last_auto_number(
    db: Session,
    *,
    code: ColumnElement,
    scope: ColumnElement,
    scope_id: int,
    prefix: str,
) -> int:
    """この番号に1を足せば使える値を返す。論理削除済みのコードも数える。

    コードは手入力もできる。数値として扱えない桁数は無視し、上限の番号が使われて
    いる場合は空いている最小の番号へ戻る。1件の巨大な番号で採番を止めないため。
    prefixは固定の定数だけを受け取る。
    """
    pattern = f"^{prefix}-0*([0-9]{{1,9}})$"
    used = (
        select(cast(func.substring(code, pattern), BigInteger).label("number"))
        .where(scope == scope_id, code.op("~")(pattern))
        .union(select(literal(0, BigInteger)))
        .cte("used")
    )
    highest = db.scalar(select(func.max(used.c.number))) or 0
    if highest < MAX_AUTO_NUMBER:
        return highest
    following = used.alias("following")
    return (
        db.scalar(
            select(func.min(used.c.number)).where(
                ~select(following.c.number)
                .where(following.c.number == used.c.number + 1)
                .exists()
            )
        )
        or 0
    )
