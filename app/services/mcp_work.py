"""同意済み案件の作業管理操作。業務権限と状態遷移は各Serviceで検証する。"""

from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError, NotFoundError, VersionConflictError
from app.models.user import User
from app.repositories.qa import QaListFilters
from app.schemas.specification import SpecificationLinkCreate
from app.schemas.todo import TodoUpdate
from app.services.mcp_work_catalog import REQUIREMENT_DESIGN_TOOLS
from app.services.qa import QaService, is_guest
from app.services.qa_comment import QaCommentService
from app.services.specification import SpecificationService
from app.services.task import TaskService
from app.services.task_phase import TaskPhaseService
from app.services.todo import TodoFilters, TodoService


def read_work(db: Session, user: User, name: str, data) -> dict:
    """一覧には本文を載せず、詳細は対象ごとの閲覧条件を通す。"""
    pid = data.project_id
    if name == "get_task_phase":
        task = TaskService().get_task(db, data.task_id)
        if task.project_id != pid:
            raise NotFoundError()
        phase = (
            TaskPhaseService().read(db, pid, task.phase_id)
            if task.phase_id is not None
            else None
        )
        return {
            "task_id": task.id,
            "task_code": task.task_code,
            "version": task.version,
            "phase_scope": task.phase_scope,
            "phase_id": task.phase_id,
            "phase_name": phase.name if phase else None,
            "phase_archived": phase.archived_at is not None if phase else None,
        }
    if name == "list_todos":
        filters = TodoFilters(state=data.state, assignee_id=data.assignee_id, q=data.q)
        return (
            TodoService()
            .list(db, user, pid, filters, page=data.page, page_size=data.page_size)
            .model_dump(mode="json", exclude={"items": {"__all__": {"links", "note"}}})
        )
    if name == "get_todo":
        return (
            TodoService()
            .read(db, user, pid, data.todo_id)
            .model_dump(mode="json", exclude={"links"})
        )
    qa = QaService()
    if name == "list_qa_items":
        scope = QaListFilters(
            q=data.q,
            statuses=(data.status,) if data.status else (),
            visibility=data.visibility,
            answerer_id=data.answerer_id,
            asker_id=data.asker_id,
        )
        return qa.list(
            db,
            user,
            pid,
            scope,
            sort=data.sort,
            page=data.page,
            page_size=data.page_size,
        ).model_dump(
            mode="json",
            exclude={
                "items": {
                    "__all__": {
                        "question",
                        "answer",
                        "impact_scope",
                        "withdrawn_reason",
                        "requirement_document",
                        "requirement_document_id",
                    }
                }
            },
        )
    if name == "get_qa_item":
        return qa.read(db, user, pid, data.qa_id).model_dump(
            mode="json", exclude={"requirement_document", "requirement_document_id"}
        )
    if name == "list_qa_comments":
        items = QaCommentService().list(db, user, pid, data.qa_id).items
    elif name == "list_qa_links":
        items = qa.links(db, user, pid, data.qa_id).items
    else:
        raise NotFoundError()
    start = (data.page - 1) * data.page_size
    return {
        "total": len(items),
        "page": data.page,
        "page_size": data.page_size,
        "items": [
            # 画像は画面だけで扱い、MCPの応答の形は変えない。
            item.model_dump(mode="json", exclude={"images"})
            for item in items[start : start + data.page_size]
        ],
    }


def write_work(db: Session, user: User, name: str, data) -> dict:
    """再送記録にはID・版・状態を残し、質問や回答の本文を保存しない。"""
    pid = data.project_id
    if name in REQUIREMENT_DESIGN_TOOLS:
        return _design_link(db, user, name, data)
    if name == "delete_todo":
        TodoService().delete(db, user, pid, data.todo_id, data.version)
        return {"id": data.todo_id, "trashed": True}
    if name == "promote_todo_to_task":
        result = TodoService().promote(db, user, pid, data.todo_id, data.data)
        return {
            "id": result.todo.id,
            "version": result.todo.version,
            "task_id": result.task_id,
            "task_code": result.task_code,
        }
    if name == "create_todo":
        todo = TodoService().create(db, user, pid, data.data)
    elif name in {"update_todo", "set_todo_completion"}:
        changes = (
            TodoUpdate(version=data.version, is_done=data.is_done)
            if name == "set_todo_completion"
            else data.data
        )
        if not changes.model_fields_set - {"version"}:
            raise BadRequestError("変更する項目を指定してください")
        todo = TodoService().update(db, user, pid, data.todo_id, changes)
    else:
        return _write_qa(db, user, name, data)
    return {"id": todo.id, "version": todo.version, "is_done": todo.is_done}


def _write_qa(db: Session, user: User, name: str, data) -> dict:
    """顧客公開の確認は更新前のロック済み状態と希望する公開先の両方で行う。"""
    qa = QaService()
    args = (db, user, data.project_id)
    item = (
        None
        if name == "create_qa_item"
        else qa.get_visible(*args, data.qa_id, lock=True)
    )
    customer = (
        is_guest(user)
        or (item is not None and item.visibility == "customer")
        or getattr(getattr(data, "data", None), "visibility", None) == "customer"
    )
    if customer and not data.customer_confirmed:
        raise BadRequestError(
            "顧客公開の対象・操作を確認しcustomer_confirmed=trueを指定してください"
        )
    if item is not None and hasattr(data, "version") and item.version != data.version:
        raise VersionConflictError({"id": item.id, "version": item.version})
    if name == "delete_qa_item":
        qa.delete(*args, data.qa_id, data.version)
        return {"id": data.qa_id, "trashed": True}
    if name == "create_qa_comment":
        # 返信で公開先が親から暗黙継承されるのを避ける。
        comment = QaCommentService().create(
            *args,
            data.qa_id,
            data.data.model_copy(update={"audience": data.data.audience}),
        )
        return {
            "id": comment.id,
            "qa_id": data.qa_id,
            "version": comment.version,
            "audience": comment.audience,
        }
    if name == "add_qa_link":
        links = qa.add_link(*args, data.qa_id, data.data)
        return {"qa_id": data.qa_id, "linked": True, "total": len(links.items)}
    if name == "remove_qa_link":
        if not any(
            link.id == data.link_id for link in qa.links(*args, data.qa_id).items
        ):
            raise NotFoundError()
        qa.remove_link(*args, data.qa_id, data.link_id)
        return {"qa_id": data.qa_id, "link_id": data.link_id, "unlinked": True}
    if name == "create_qa_item":
        saved = qa.create(*args, data.data)
    else:
        actions = {
            "update_qa_item": qa.update,
            "answer_qa_item": qa.answer,
            "accept_qa_answer": qa.accept,
            "return_qa_answer": qa.return_to_answerer,
            "withdraw_qa_item": qa.withdraw,
            "reopen_qa_item": qa.reopen,
        }
        if name not in actions:
            raise NotFoundError()
        saved = actions[name](*args, data.qa_id, data.data)
    return {
        "id": saved.id,
        "qa_code": saved.qa_code,
        "version": saved.version,
        "status": saved.status,
        "visibility": saved.visibility,
    }


def _design_link(db: Session, user: User, name: str, data) -> dict:
    """関連自体は設計版を更新しないため、解除時は対象要件と関連IDも照合する。"""
    service = SpecificationService()
    pid = data.project_id
    row = service.lock_for_change(db, pid, data.design_id, user)
    if row.version != data.version:
        raise VersionConflictError({"id": row.id, "version": row.version})
    target = SpecificationLinkCreate(
        target_type="requirement", target_id=str(data.requirement_id)
    )
    linking = name == "link_requirement_to_design"
    links = (
        service.add_link(db, pid, row.id, target, user)
        if linking
        else service.links(db, pid, row.id, user)
    )
    match = next(
        (
            link
            for link in links
            if link.target_type == "requirement" and link.target_id == target.target_id
        ),
        None,
    )
    if match is None or match.id is None or (not linking and match.id != data.link_id):
        raise NotFoundError()
    if not linking:
        service.delete_link(db, pid, row.id, match.id, user)
    return {
        "design_id": row.id,
        "requirement_id": data.requirement_id,
        "link_id": match.id,
        "linked": linking,
    }
