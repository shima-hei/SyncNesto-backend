"""「自分の作業」の全件一覧と相手待ちを、1つの問い合わせにまとめて取得する。"""

from collections.abc import Sequence
from datetime import date, timedelta

from sqlalchemy import (
    CTE,
    Date,
    Integer,
    Select,
    String,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session, aliased

from app.models.design_review_request import (
    DesignReviewRequest,
    DesignReviewRequestTarget,
)
from app.models.project import Project, ProjectMember
from app.models.qa import QaItem
from app.models.task import Task
from app.models.todo import Todo
from app.models.user import User
from app.repositories.home import HomeRepository
from app.repositories.home_due import NEAR_DUE_DAYS
from app.repositories.home_requirement_work import (
    HomeRequirementWorkRepository,
    ProjectAccess,
)

TEXT_NULL = cast(null(), String)
DATE_NULL = cast(null(), Date)
INT_NULL = cast(null(), Integer)


def _row(kind: str, **columns) -> list:
    """種類ごとに違う列を同じ並びにそろえる。省略した列はNULLか既定値にする。"""
    defaults = dict(
        code=TEXT_NULL,
        status=TEXT_NULL,
        start_date=DATE_NULL,
        due_date=DATE_NULL,
        priority=literal(0),
        person_name=TEXT_NULL,
        pending_count=literal(1),
        participant_count=literal(1),
        version=INT_NULL,
        can_update=false(),
        request_id=TEXT_NULL,
        node_id=TEXT_NULL,
    )
    names = ("type", "id", "project_id", "title", "since", *defaults)
    values = {"kind": literal(kind), **defaults, **columns}
    return [values[name].label(name) for name in ("kind", *names)]


class MyWorkRepository:
    """本人の作業と、本人が相手の対応を待つものを読み取る。"""

    def __init__(self) -> None:
        """閲覧条件はHOMEと同じものを使う。"""
        self.home = HomeRepository()
        self.requirements = HomeRequirementWorkRepository()

    def _editable(self, user_id: int, code: str) -> Select:
        projects = self.home.permitted_projects(user_id, ("project:read", code))
        return projects.with_only_columns(Project.id)

    def design_projects(self, db: Session, user_id: int, *, requested: bool):
        """本人が依頼先（requestedなら依頼元）の未対応の依頼がある参加案件。"""
        request = DesignReviewRequest
        mine = request.requester_id if requested else request.reviewer_id
        return list(
            db.scalars(
                select(request.project_id)
                .distinct()
                .join(Project, Project.id == request.project_id)
                .join(ProjectMember, ProjectMember.project_id == Project.id)
                .where(
                    mine == user_id,
                    request.status == "pending",
                    Project.deleted_at.is_(None),
                    ProjectMember.user_id == user_id,
                    ProjectMember.deleted_at.is_(None),
                )
            )
        )

    @staticmethod
    def _design(user_id: int, project_ids: list[int], *, requested: bool) -> Select:
        """設計の依頼を1件1行にし、判断が残る対象の先頭の名前と残り件数を表題にする。"""
        request, target = DesignReviewRequest, DesignReviewRequestTarget
        person = aliased(User)
        mine, other = (
            (request.requester_id, request.reviewer_id)
            if requested
            else (request.reviewer_id, request.requester_id)
        )
        targets = (
            select(
                target.project_id,
                target.request_id,
                func.count().label("count"),
                func.min(target.specification_id).label("first_id"),
            )
            .where(target.project_id.in_(project_ids), target.approved_at.is_(None))
            .group_by(target.project_id, target.request_id)
            .subquery()
        )
        title = case(
            (
                targets.c.count > 1,
                func.concat(target.title, " ほか", targets.c.count - 1, "件"),
            ),
            else_=target.title,
        )
        return (
            select(
                *_row(
                    "review",
                    type=literal("design_") + request.kind,
                    id=cast(request.id, String),
                    project_id=request.project_id,
                    title=title,
                    since=request.created_at,
                    status=request.status,
                    person_name=person.name,
                    request_id=cast(request.id, String),
                )
            )
            .select_from(request)
            .join(
                targets,
                (targets.c.project_id == request.project_id)
                & (targets.c.request_id == request.id),
            )
            .join(
                target,
                (target.project_id == request.project_id)
                & (target.request_id == request.id)
                & (target.specification_id == targets.c.first_id),
            )
            .join(person, person.id == other)
            .where(
                request.project_id.in_(project_ids),
                mine == user_id,
                request.status == "pending",
            )
        )

    def work(
        self,
        user_id: int,
        *,
        guest: bool,
        requirement_projects: dict[ProjectAccess, list[int]],
        design_projects: list[int],
    ) -> CTE:
        """本人が次に対応するものを、期限の有無によらず全件まとめる。"""
        parts = [
            select(
                *_row(
                    "task",
                    type=literal("task"),
                    id=cast(Task.id, String),
                    project_id=Task.project_id,
                    title=Task.title,
                    since=Task.created_at,
                    code=Task.task_code,
                    status=Task.status,
                    start_date=Task.start_date,
                    due_date=Task.due_date,
                    priority=case(
                        (Task.priority == "critical", 0),
                        (Task.priority == "high", 1),
                        (Task.priority == "medium", 2),
                        else_=3,
                    ),
                    version=Task.version,
                    can_update=Task.project_id.in_(
                        self._editable(user_id, "task:update")
                    ),
                )
            ).where(*self.home.task_scope(user_id)),
            select(
                *_row(
                    "todo",
                    type=literal("todo"),
                    id=cast(Todo.id, String),
                    project_id=Todo.project_id,
                    title=Todo.title,
                    since=Todo.created_at,
                    due_date=Todo.due_date,
                    version=Todo.version,
                    can_update=Todo.project_id.in_(
                        self._editable(user_id, "todo:update")
                    ),
                )
            ).where(*self.home.todo_scope(user_id, guest=guest)),
            self._qa(user_id, guest=guest, waiting=False),
        ]
        if requirement_projects:
            source = self.requirements.statement(
                user_id, requirement_projects
            ).subquery()
            code = func.concat(
                case((source.c.kind == "formal_approval", "A-"), else_="R-"),
                func.to_char(source.c.display_number, "FM9999000"),
            )
            parts.append(
                select(
                    *_row(
                        "review",
                        type=literal("requirement_") + source.c.kind,
                        id=cast(source.c.id, String),
                        project_id=source.c.project_id,
                        title=source.c.title,
                        since=source.c.created_at,
                        code=code,
                        status=source.c.status,
                        due_date=source.c.due_on,
                        request_id=cast(source.c.request_id, String),
                        node_id=cast(source.c.node_id, String),
                    )
                )
            )
        if design_projects:
            parts.append(self._design(user_id, design_projects, requested=False))
        return union_all(*parts).cte("my_work")

    def waiting(
        self,
        user_id: int,
        *,
        guest: bool,
        requirement_projects: dict[ProjectAccess, list[int]],
        design_projects: list[int],
    ) -> CTE:
        """本人が出した質問・回答・依頼のうち、相手の番のものをまとめる。"""
        parts = [self._qa(user_id, guest=guest, waiting=True)]
        if requirement_projects:
            source = self.requirements.requested_statement(
                user_id, requirement_projects
            ).subquery()
            code = func.concat(
                case((source.c.kind == "formal_approval", "A-"), else_="R-"),
                func.to_char(source.c.display_number, "FM9999000"),
            )
            parts.append(
                select(
                    *_row(
                        "review",
                        type=literal("requirement_") + source.c.kind,
                        id=cast(source.c.id, String),
                        project_id=source.c.project_id,
                        title=source.c.title,
                        since=source.c.created_at,
                        code=code,
                        status=literal("pending"),
                        due_date=source.c.due_on,
                        person_name=source.c.person_name,
                        pending_count=source.c.pending_count,
                        participant_count=source.c.participant_count,
                        request_id=cast(source.c.id, String),
                    )
                )
            )
        if design_projects:
            parts.append(self._design(user_id, design_projects, requested=True))
        return union_all(*parts).cte("my_waiting")

    def _qa(self, user_id: int, *, guest: bool, waiting: bool) -> Select:
        """本人の番のQ&A。waitingなら、本人が関わり相手の番のQ&A。

        personは、本人の番なら待たせている相手、相手の番なら対応する人にする。
        """
        person = aliased(User)
        mine = self.home.qa_mine(user_id)
        answering = QaItem.status == "awaiting_answer"
        if waiting:
            scope = and_(
                or_(
                    answering & (QaItem.asker_id == user_id),
                    (QaItem.status == "awaiting_confirmation")
                    & (QaItem.answerer_id == user_id),
                ),
                mine.is_not(True),
            )
            person_id = case((answering, QaItem.answerer_id), else_=QaItem.asker_id)
        else:
            scope = mine
            person_id = case((answering, QaItem.asker_id), else_=QaItem.answerer_id)
        return (
            select(
                *_row(
                    "qa",
                    type=literal("qa"),
                    id=cast(QaItem.id, String),
                    project_id=QaItem.project_id,
                    title=QaItem.title,
                    since=case(
                        (answering, QaItem.created_at),
                        else_=func.coalesce(QaItem.answered_at, QaItem.created_at),
                    ),
                    code=QaItem.qa_code,
                    status=QaItem.status,
                    due_date=QaItem.due_date,
                    person_name=person.name,
                )
            )
            .outerjoin(person, person.id == person_id)
            .where(*self.home.qa_scope(user_id, guest=guest), scope)
        )

    @staticmethod
    def counts(db: Session, work: CTE, today: date) -> Sequence[RowMapping]:
        """種類・案件・期限の日ごとの件数。期限は超過-1、8日以上先99、なしNULL。"""
        due = work.c.due_date
        bucket = case(
            (due < today, -1),
            (due <= today + timedelta(days=NEAR_DUE_DAYS), due - today),
            (due.is_not(None), 99),
        ).label("bucket")
        rows = select(work.c.kind, work.c.project_id, bucket).subquery()
        return (
            db.execute(
                select(rows, func.count().label("count")).group_by(
                    rows.c.kind, rows.c.project_id, rows.c.bucket
                )
            )
            .mappings()
            .all()
        )

    @staticmethod
    def total(db: Session, work: CTE, conditions: list) -> int:
        """期間で絞った件数。区分では数えられないため、行を数える。"""
        return db.scalar(select(func.count()).select_from(work).where(*conditions)) or 0

    @staticmethod
    def page(
        db: Session, work: CTE, conditions: list, page: int, page_size: int
    ) -> Sequence[RowMapping]:
        """期限の近い順に返す。同じ期限では、人を待たせている作業を先にする。"""
        kind_order = case(
            (work.c.kind == "review", 0),
            (work.c.kind == "qa", 1),
            (work.c.kind == "task", 2),
            else_=3,
        )
        return (
            db.execute(
                select(work, Project.name.label("project_name"))
                .join(Project, Project.id == work.c.project_id)
                .where(*conditions)
                .order_by(
                    work.c.due_date.asc().nulls_last(),
                    kind_order,
                    work.c.priority,
                    work.c.since,
                    work.c.id,
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            .mappings()
            .all()
        )

    def projects(self, db: Session, user_id: int, *, guest: bool):
        """絞り込みとToDoの追加先に使う、閲覧できる参加案件。"""
        can_add = (
            false()
            if guest
            else Project.id.in_(
                self.home.permitted_projects(
                    user_id, ("project:read", "todo:read", "todo:create")
                ).with_only_columns(Project.id)
            )
        )
        return (
            db.execute(
                self.home.permitted_projects(user_id, ("project:read",))
                .with_only_columns(
                    Project.id, Project.name, can_add.label("can_add_todo")
                )
                .order_by(Project.name, Project.id)
            )
            .mappings()
            .all()
        )
