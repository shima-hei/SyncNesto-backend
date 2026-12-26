"""ToDoの追加・編集・完了・削除・タスク昇格（TODO-001〜003）。"""

from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.models.qa import QaItem
from app.models.todo import Todo, TodoLink
from app.models.user import User, UserType
from app.repositories.comment_mention import CommentMentionRepository
from app.schemas.task import TaskCreate
from app.schemas.todo import (
    TodoCreate,
    TodoLinkRead,
    TodoLinkTarget,
    TodoList,
    TodoPromote,
    TodoPromoted,
    TodoRead,
    TodoUpdate,
)
from app.services.audit_log import AuditLogService
from app.services.authorization import AuthorizationService
from app.services.conflict import raise_if_version_conflict
from app.services.qa import QaPresenter, QaService, is_guest
from app.services.review_account import in_review_work_sample


@dataclass(frozen=True)
class TodoFilters:
    """一覧の絞り込み。完了件数は状態以外の条件で数える。"""

    state: str = "all"
    assignee_id: int | None = None
    target_kind: str | None = None
    target_id: str | None = None
    q: str | None = None


class TodoPresenter:
    """担当者・関連を一括で読み込む。"""

    def __init__(self) -> None:
        self.users = QaPresenter().users

    def todos(self, db: Session, todos: list[Todo]) -> list[TodoRead]:
        ids = [todo.id for todo in todos]
        links: dict[int, list[TodoLinkRead]] = {identifier: [] for identifier in ids}
        if ids:
            for link in db.scalars(
                select(TodoLink).where(TodoLink.todo_id.in_(ids)).order_by(TodoLink.id)
            ):
                links[link.todo_id].append(
                    TodoLinkRead(
                        kind=link.target_kind,
                        id=link.target_id,
                        container_id=link.container_id,
                        relation_type=link.relation_type,  # type: ignore[arg-type]
                    )
                )
        users = self.users(
            db,
            (
                identifier
                for todo in todos
                for identifier in (todo.assignee_id, todo.completed_by, todo.created_by)
            ),
        )
        today = date.today()
        return [
            TodoRead(
                id=todo.id,
                project_id=todo.project_id,
                title=todo.title,
                assignee=users.get(todo.assignee_id or 0),
                due_date=todo.due_date,
                is_overdue=not todo.is_done
                and todo.due_date is not None
                and todo.due_date < today,
                note=todo.note,
                is_done=todo.is_done,
                completed_by=users.get(todo.completed_by or 0),
                completed_at=todo.completed_at,
                links=links.get(todo.id, []),
                created_by=users.get(todo.created_by or 0),
                version=todo.version,
                created_at=todo.created_at,
                updated_at=todo.updated_at,
            )
            for todo in todos
        ]

    def todo(self, db: Session, todo: Todo) -> TodoRead:
        return self.todos(db, [todo])[0]


class TodoService:
    """ToDoはゲストに公開しない。担当は案件の社内メンバーに限る。"""

    def __init__(self) -> None:
        self.presenter = TodoPresenter()
        self.authorization = AuthorizationService()
        self.audit = AuditLogService()

    def list(
        self,
        db: Session,
        user: User,
        project_id: int,
        filters: TodoFilters,
        *,
        page: int,
        page_size: int,
    ) -> TodoList:
        """未完了を先に、期限の近い順で返す。"""
        self._reject_guest(user)
        base = select(Todo).where(
            Todo.project_id == project_id, Todo.deleted_at.is_(None)
        )
        if filters.q is not None:
            base = base.where(Todo.title.icontains(filters.q, autoescape=True))
        if filters.assignee_id is not None:
            base = base.where(Todo.assignee_id == filters.assignee_id)
        if filters.target_kind is not None and filters.target_id is not None:
            base = base.where(
                Todo.id.in_(
                    select(TodoLink.todo_id).where(
                        TodoLink.project_id == project_id,
                        TodoLink.target_kind == filters.target_kind,
                        TodoLink.target_id == filters.target_id,
                    )
                )
            )
        open_count, done_count = self._counts(db, base)
        statement = base
        total = open_count + done_count
        if filters.state == "open":
            statement = statement.where(Todo.is_done.is_(False))
            total = open_count
        elif filters.state == "done":
            statement = statement.where(Todo.is_done.is_(True))
            total = done_count
        rows = db.scalars(
            statement.order_by(
                Todo.is_done,
                Todo.due_date.asc().nulls_last(),
                Todo.sort_order,
                Todo.id,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return TodoList(
            items=self.presenter.todos(db, list(rows)),
            total=total,
            open_count=open_count,
            done_count=done_count,
            page=page,
            page_size=page_size,
        )

    def create(
        self, db: Session, user: User, project_id: int, data: TodoCreate
    ) -> TodoRead:
        self._reject_guest(user)
        assignee_id = data.assignee_id or user.id
        self.validate_assignee(db, project_id, assignee_id)
        if data.link is not None:
            self._validate_link(db, user, project_id, data.link)
        todo = Todo(
            project_id=project_id,
            title=data.title,
            assignee_id=assignee_id,
            due_date=data.due_date,
            note=data.note,
            created_by=user.id,
            updated_by=user.id,
        )
        db.add(todo)
        db.flush()
        if data.link is not None:
            db.add(
                TodoLink(
                    project_id=project_id,
                    todo_id=todo.id,
                    target_kind=data.link.kind,
                    target_id=data.link.id,
                    container_id=data.link.container_id,
                    created_by=user.id,
                )
            )
        db.commit()
        return self.presenter.todo(db, todo)

    def update(
        self, db: Session, user: User, project_id: int, todo_id: int, data: TodoUpdate
    ) -> TodoRead:
        self._reject_guest(user)
        todo = self._get(db, project_id, todo_id)
        self._check_version(db, todo, data.version)
        fields = data.model_fields_set - {"version"}
        if "title" in fields and data.title is None:
            raise BadRequestError(error_messages.TODO_TITLE_REQUIRED)
        if "assignee_id" in fields and data.assignee_id is not None:
            self.validate_assignee(db, project_id, data.assignee_id)
        for field in ("title", "assignee_id", "due_date", "note"):
            if field in fields:
                setattr(todo, field, getattr(data, field))
        if "is_done" in fields and data.is_done is not None:
            self._set_done(todo, user, data.is_done)
        todo.version += 1
        todo.updated_by = user.id
        db.commit()
        return self.presenter.todo(db, todo)

    def delete(
        self, db: Session, user: User, project_id: int, todo_id: int, version: int
    ) -> None:
        self._reject_guest(user)
        todo = self._get(db, project_id, todo_id)
        self._check_version(db, todo, version)
        todo.deleted_at = datetime.now(UTC)
        todo.version += 1
        todo.updated_by = user.id
        db.commit()

    def promote(
        self, db: Session, user: User, project_id: int, todo_id: int, data: TodoPromote
    ) -> TodoPromoted:
        """起票・関連付け・元ToDoの完了を1つのtransactionで確定する（Q-06）。"""
        from app.services.task import TaskService

        self._reject_guest(user)
        if not self.authorization.has_project_permission(
            db, user=user, project_id=project_id, permission_code="task:create"
        ):
            raise ForbiddenError()
        todo = self._get(db, project_id, todo_id)
        self._check_version(db, todo, data.version)
        if db.scalar(
            select(TodoLink.id).where(
                TodoLink.todo_id == todo.id,
                TodoLink.relation_type == "promoted_task",
            )
        ):
            raise ConflictError(error_messages.TODO_ALREADY_PROMOTED)
        assignee_id = todo.assignee_id
        if assignee_id is not None and not self._is_member(
            db, project_id, assignee_id, "task:read"
        ):
            assignee_id = None
        task = TaskService().create_task(
            db,
            project_id=project_id,
            task_in=TaskCreate(
                title=todo.title,
                description=todo.note,
                task_type=data.task_type,
                assignee_id=assignee_id,
                reporter_id=user.id,
                due_date=todo.due_date,
            ),
            actor_id=user.id,
            commit=False,
        )
        db.add(
            TodoLink(
                project_id=project_id,
                todo_id=todo.id,
                target_kind="task",
                target_id=str(task.id),
                relation_type="promoted_task",
                created_by=user.id,
            )
        )
        if not todo.is_done:
            self._set_done(todo, user, True)
        todo.version += 1
        todo.updated_by = user.id
        self.audit.record(
            db,
            event_type="todo.promoted_to_task",
            actor_user_id=user.id,
            project_id=project_id,
            resource_type="todo",
            resource_id=todo.id,
            metadata={"task_id": task.id, "task_code": task.task_code},
            commit=False,
        )
        db.commit()
        return TodoPromoted(
            task_id=task.id,
            task_code=task.task_code,
            todo=self.presenter.todo(db, todo),
        )

    def validate_assignee(self, db: Session, project_id: int, user_id: int) -> None:
        """ToDoはゲストへ公開しないため、担当は社内メンバーに限る。"""
        if not self._is_member(db, project_id, user_id, "todo:read"):
            raise BadRequestError(error_messages.TODO_ASSIGNEE_INVALID)

    def _is_member(
        self, db: Session, project_id: int, user_id: int, permission: str
    ) -> bool:
        member = (
            CommentMentionRepository()
            .eligible_users(db, project_id, permission)
            .filter(User.id == user_id)
            .first()
        )
        return member is not None and (
            member.user_type == UserType.INTERNAL
            or in_review_work_sample(member, project_id)
        )

    def _validate_link(
        self, db: Session, user: User, project_id: int, link: TodoLinkTarget
    ) -> None:
        qa = QaService()
        if link.kind == "qa_item":
            if not link.id.isdecimal() or not qa.authorization.has_project_permission(
                db, user=user, project_id=project_id, permission_code="qa:read"
            ):
                raise BadRequestError(error_messages.TODO_LINK_TARGET_INVALID)
            if (
                db.scalar(
                    select(QaItem.id).where(
                        QaItem.id == int(link.id),
                        QaItem.project_id == project_id,
                        QaItem.deleted_at.is_(None),
                    )
                )
                is None
            ):
                raise BadRequestError(error_messages.TODO_LINK_TARGET_INVALID)
            return
        reference = qa._reference(project_id, link.kind, link.id, link.container_id)
        if not qa._readable(db, user, [reference]):
            raise BadRequestError(error_messages.TODO_LINK_TARGET_INVALID)

    def read(self, db: Session, user: User, project_id: int, todo_id: int) -> TodoRead:
        """一覧と同じ公開範囲で、参照時には行ロックを取らない。"""
        self._reject_guest(user)
        return self.presenter.todo(db, self._get(db, project_id, todo_id, lock=False))

    def _get(
        self, db: Session, project_id: int, todo_id: int, *, lock: bool = True
    ) -> Todo:
        query = (
            select(Todo)
            .where(
                Todo.id == todo_id,
                Todo.project_id == project_id,
                Todo.deleted_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        todo = db.scalar(query.with_for_update() if lock else query)
        if todo is None:
            raise NotFoundError(error_messages.TODO_NOT_FOUND)
        return todo

    def _check_version(self, db: Session, todo: Todo, version: int) -> None:
        raise_if_version_conflict(
            current_version=todo.version,
            requested_version=version,
            current=lambda: self.presenter.todo(db, todo).model_dump(mode="json"),
        )

    def _set_done(self, todo: Todo, user: User, done: bool) -> None:
        if todo.is_done == done:
            return
        todo.is_done = done
        todo.completed_by = user.id if done else None
        todo.completed_at = datetime.now(UTC) if done else None

    def _counts(self, db: Session, base) -> tuple[int, int]:
        subquery = base.subquery()
        row = db.execute(
            select(
                func.count(case((subquery.c.is_done.is_(False), 1))),
                func.count(case((subquery.c.is_done.is_(True), 1))),
            )
        ).one()
        return int(row[0]), int(row[1])

    def _reject_guest(self, user: User) -> None:
        if is_guest(user):
            raise ForbiddenError()
