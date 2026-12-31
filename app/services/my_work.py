"""本人の作業の全件一覧・予定と、相手待ちを構成する。"""

from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import CTE, func
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from app.models.user import User, UserType
from app.repositories.home_due import NEAR_DUE_DAYS, due_counts
from app.repositories.my_work import MyWorkRepository
from app.schemas.my_work import (
    MyWaitingItem,
    MyWaitingRead,
    MyWorkDue,
    MyWorkGroupCounts,
    MyWorkKind,
    MyWorkKindCounts,
    MyWorkProject,
    MyWorkRead,
)
from app.services.design_review_request import REVIEW_PERMISSIONS
from app.services.home import HomeService, home_today


class MyWorkFilter(NamedTuple):
    """一覧と予定の絞り込み。range_*は、その期間に重なる予定だけに絞る。"""

    kind: MyWorkKind | None = None
    project_id: int | None = None
    due: MyWorkDue | None = None
    range_start: date | None = None
    range_end: date | None = None


def _group(bucket: int | None) -> str:
    """期限の日数を一覧の見出しの区分に変える。"""
    if bucket is None:
        return "none"
    if bucket < 0:
        return "overdue"
    if bucket == 0:
        return "today"
    return "soon" if bucket <= NEAR_DUE_DAYS else "later"


class MyWorkService:
    """権限はHOMEと同じ条件で判定し、業務データは変更しない。"""

    def __init__(self) -> None:
        """HOMEの認可と、専用の読み取りRepositoryを使用する。"""
        self.home = HomeService()
        self.repository = MyWorkRepository()

    def _source(self, db: Session, user: User, *, waiting: bool) -> CTE:
        """本人が閲覧できる範囲の、作業または相手待ちの問い合わせを作る。"""
        codes = ("document:read",) if waiting else REVIEW_PERMISSIONS
        design_projects = [
            project_id
            for project_id in self.repository.design_projects(
                db, user.id, requested=waiting
            )
            if all(
                self.home.authorization.has_project_permission(
                    db, user=user, project_id=project_id, permission_code=code
                )
                for code in ("project:read", *codes)
            )
        ]
        build = self.repository.waiting if waiting else self.repository.work
        return build(
            user.id,
            guest=user.user_type == UserType.GUEST,
            requirement_projects=self.home.requirement_projects(
                db, user, requested=waiting
            ),
            design_projects=design_projects,
        )

    def _projects(
        self, db: Session, user: User, counts: Sequence[RowMapping]
    ) -> list[MyWorkProject]:
        by_project: Counter[int] = Counter()
        for row in counts:
            by_project[row.project_id] += row["count"]
        return [
            MyWorkProject.model_validate(dict(row, count=by_project[row.id]))
            for row in self.repository.projects(
                db, user.id, guest=user.user_type == UserType.GUEST
            )
        ]

    @staticmethod
    def _kind_counts(
        counts: Sequence[RowMapping], project_id: int | None
    ) -> MyWorkKindCounts:
        kinds: Counter[str] = Counter()
        for row in counts:
            if project_id in (None, row.project_id):
                kinds[row.kind] += row["count"]
        return MyWorkKindCounts.model_validate(
            {kind: kinds[kind] for kind in MyWorkKindCounts.model_fields}
        )

    @staticmethod
    def _conditions(work: CTE, scope: MyWorkFilter, today: date) -> list:
        due = work.c.due_date
        near = today + timedelta(days=NEAR_DUE_DAYS)
        conditions = []
        if scope.kind is not None:
            conditions.append(work.c.kind == scope.kind)
        if scope.project_id is not None:
            conditions.append(work.c.project_id == scope.project_id)
        if scope.due is not None:
            conditions.append(
                {
                    "overdue": due < today,
                    "today": due == today,
                    "soon": due.between(today + timedelta(days=1), near),
                    "later": due > near,
                    "none": due.is_(None),
                }[scope.due]
            )
        if scope.range_start is not None or scope.range_end is not None:
            conditions.append(due.is_not(None))
        if scope.range_start is not None:
            conditions.append(due >= scope.range_start)
        if scope.range_end is not None:
            # 開始日のない作業は、期限の日だけに置く。
            conditions.append(func.coalesce(work.c.start_date, due) <= scope.range_end)
        return conditions

    def work(
        self,
        db: Session,
        user: User,
        timezone: str,
        scope: MyWorkFilter,
        page: int,
        page_size: int,
    ) -> MyWorkRead:
        """本人が次に対応する作業と、絞り込みに応じた件数を返す。"""
        today = home_today(timezone)
        work = self._source(db, user, waiting=False)
        counts = self.repository.counts(db, work, today)
        waiting = self.repository.counts(
            db, self._source(db, user, waiting=True), today
        )
        buckets: Counter[int | None] = Counter()
        for row in counts:
            if scope.project_id in (None, row.project_id) and scope.kind in (
                None,
                row.kind,
            ):
                buckets[row.bucket] += row["count"]
        groups: Counter[str] = Counter()
        for bucket, count in buckets.items():
            groups[_group(bucket)] += count
        conditions = self._conditions(work, scope, today)
        items = self.repository.page(db, work, conditions, page, page_size)
        if scope.range_start is None and scope.range_end is None:
            total = groups[scope.due] if scope.due else sum(groups.values())
        else:
            total = self.repository.total(db, work, conditions)
        return MyWorkRead.model_validate(
            dict(
                today=today,
                timezone=timezone,
                projects=self._projects(db, user, counts),
                kind_counts=self._kind_counts(counts, scope.project_id),
                group_counts=MyWorkGroupCounts.model_validate(
                    {name: groups[name] for name in MyWorkGroupCounts.model_fields}
                ),
                due_counts=due_counts(
                    {**buckets, None: groups["later"] + groups["none"]}, today
                ),
                waiting_total=sum(
                    row["count"]
                    for row in waiting
                    if scope.project_id in (None, row.project_id)
                ),
                items=[dict(row) for row in items],
                total=total,
                page=page,
                page_size=page_size,
            )
        )

    def waiting(
        self,
        db: Session,
        user: User,
        timezone: str,
        scope: MyWorkFilter,
        page: int,
        page_size: int,
    ) -> MyWaitingRead:
        """本人が出した質問・依頼のうち、相手の対応を待つものを返す。"""
        today = home_today(timezone)
        work = self._source(db, user, waiting=True)
        counts = self.repository.counts(db, work, today)
        kinds = self._kind_counts(counts, scope.project_id)
        zone = ZoneInfo(timezone)
        rows = self.repository.page(
            db, work, self._conditions(work, scope, today), page, page_size
        )
        return MyWaitingRead(
            today=today,
            timezone=timezone,
            projects=self._projects(db, user, counts),
            kind_counts=kinds,
            items=[
                MyWaitingItem.model_validate(
                    dict(
                        row,
                        waiting_days=max(
                            0, (today - row.since.astimezone(zone).date()).days
                        ),
                    )
                )
                for row in rows
            ],
            total=getattr(kinds, scope.kind)
            if scope.kind
            else sum(kinds.model_dump().values()),
            page=page,
            page_size=page_size,
        )
