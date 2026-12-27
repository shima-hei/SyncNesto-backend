"""HOMEの作業を期限の日ごとに数える。"""

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from sqlalchemy import ColumnElement, FromClause, case, func, select
from sqlalchemy.orm import Session

NEAR_DUE_DAYS = 7


def due_buckets(
    db: Session, source: FromClause, due: ColumnElement[Any], today: date
) -> dict[int | None, int]:
    """今日からの日数ごとの件数。超過は-1、範囲より先と期限なしはNone。

    最大10行しか返さないため、作業の件数が増えても取得量は変わらない。
    """
    bucket = case(
        (due < today, -1),
        (due <= today + timedelta(days=NEAR_DUE_DAYS), due - today),
        else_=None,
    ).label("bucket")
    rows = select(bucket).select_from(source).subquery()
    return {
        days: count
        for days, count in db.execute(
            select(rows.c.bucket, func.count()).group_by(rows.c.bucket)
        ).all()
    }


def due_counts(buckets: Mapping[int | None, int], today: date) -> dict:
    """件数のない日も0で埋め、画面が日付を推測しなくてよい形にする。"""
    return {
        "overdue": buckets.get(-1, 0),
        "days": [
            {"date": today + timedelta(days=offset), "count": buckets.get(offset, 0)}
            for offset in range(NEAR_DUE_DAYS + 1)
        ],
        "later_or_none": buckets.get(None, 0),
    }
