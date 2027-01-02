"""テストケース・本人の作業・変更記録の上限付き読取。"""

import base64
import json
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.exceptions import McpInvalidInputError, NotFoundError
from app.models.user import User
from app.repositories.mcp_read import ChangePosition, McpReadRepository
from app.schemas import mcp_read as s
from app.services.design_review_request import REVIEW_PERMISSIONS
from app.services.mcp_read_common import can_read, read_page, reference
from app.services.my_work import MyWorkFilter, MyWorkService
from app.services.test_design import TestDesignService
from app.services.test_design_cases import build_executor_profiles

CHANGE_PERMISSIONS: dict[s.ChangeKind, str] = {
    "requirement": "requirement:read",
    "task": "task:read",
    "qa": "qa:read",
    "document": "document:read",
    "specification": "document:read",
}
CHANGE_RECORDS: dict[s.ChangeKind, str] = {
    "requirement": "要件定義書・章・要件・指摘などの操作と変更項目。"
    "削除済みの要件定義書の記録は返さない。",
    "task": "タスク・作業コメント・前後関係・節目・工程の操作と変更項目。",
    "qa": "Q&Aの操作と変更項目。コメントの投稿と、削除済みのQ&Aの記録は返さない。",
    "document": "一般文書の保存された版。添付・関連・削除は記録の対象外。",
    "specification": "画面・API・DB設計の保存された版。"
    "コメント・関連・実装状態・削除は記録の対象外。",
}


# 要件の履歴に保存された対象名を、他の種別と重ならない名前にそろえる。
REQUIREMENT_TARGETS = {
    "document": "requirement_document",
    "requirement_item": "requirement",
}


def read_test_case(
    db: Session, repository: McpReadRepository, data: s.TestCaseGetInput
) -> s.TestCaseDetailRead:
    """生成時の内容と、現在の設計からの変更影響を分けて返す。"""
    found = repository.test_case(db, data.project_id, data.case_id)
    if found is None:
        raise NotFoundError()
    row, design = found
    case = TestDesignService().present_saved_case(db, design, row)
    item = case.source.get("item", {})
    executor = build_executor_profiles(db, [case.executed_by]).get(case.executed_by)
    return s.TestCaseDetailRead(
        entity=s.ReadEntity(
            entity_type="test_case",
            id=str(case.id),
            project_id=data.project_id,
            code=item.get("code"),
            title=(item.get("content") or item.get("code") or "")[:240],
            status=case.status,
            version=case.version,
            container_id=design.id,
            container_version=design.version,
        ),
        design=s.ReadEntity(
            entity_type="test_design",
            id=str(design.id),
            project_id=data.project_id,
            title=design.name,
            version=design.version,
            updated_at=design.updated_at,
            read=reference("test_design", data.project_id, design.id),
        ),
        item=reference("test_item", data.project_id, item.get("id"), design.id)
        if item.get("id")
        else None,
        source=case.source,
        acknowledged_source=case.acknowledged_source,
        source_state="inactive"
        if not case.active
        else "changed"
        if case.stale
        else "current",
        actual_result=case.actual_result,
        notes=case.notes,
        executed_by=executor.name if executor else None,
        executed_at=case.executed_at,
        warnings=[
            "source_is_saved_case_content; use_design_for_current_items",
            "past_executions_and_evidence_not_included",
        ],
    )


def read_work_queue(db: Session, user: User, data: s.WorkQueueInput) -> s.WorkQueueRead:
    """画面の「自分の作業」と同じ条件で、同意した案件の分だけを返す。"""
    pid = data.project_id
    service = MyWorkService()
    scope = MyWorkFilter(kind=data.kind, project_id=pid, due=data.due)
    work = service.work(db, user, data.timezone, scope, data.page, data.page_size)

    def state(*codes: str) -> s.ReadState:
        allowed = all(can_read(db, user, pid, code) for code in codes)
        return "loaded" if allowed else "unavailable"

    design_reviews = state(*REVIEW_PERMISSIONS)
    reviews = state("requirement:read")
    warnings = [
        "assigned_or_requested_to_connected_user_only; this_project_only",
        "waiting_on_others_is_a_count_of_items_others_must_act_on",
    ]
    if reviews != design_reviews:
        warnings.append(
            "review_partially_available; "
            f"requirement_reviews={reviews}; design_reviews={design_reviews}"
        )
    return s.WorkQueueRead(
        project_id=pid,
        today=work.today,
        timezone=work.timezone,
        availability={
            "task": state("task:read"),
            "todo": state("todo:read"),
            "qa": state("qa:read"),
            "review": "loaded"
            if "loaded" in (reviews, design_reviews)
            else "unavailable",
            # 通知は既読の記録だけで、対応済みかどうかを保存していない。
            "mentions": "unsupported",
        },
        kind_counts=work.kind_counts,
        due_counts=work.group_counts,
        waiting_on_others=work.waiting_total,
        items=[
            s.WorkQueueItem(
                **item.model_dump(),
                read=reference(
                    "qa_item" if item.type == "qa" else item.type, pid, item.id
                ),
            )
            for item in work.items
        ],
        pagination=read_page(work.total, data.page, data.page_size),
        warnings=warnings,
    )


def _target_type(kind: str, saved: str) -> str:
    return REQUIREMENT_TARGETS.get(saved, saved) if kind == "requirement" else saved


def _cursor(change: s.ProjectChange) -> str:
    value = [change.changed_at.isoformat(), change.kind, change.change_id]
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


def _position(cursor: str | None) -> ChangePosition | None:
    if cursor is None:
        return None
    try:
        at, kind, change_id = json.loads(base64.urlsafe_b64decode(cursor))
        position = ChangePosition(datetime.fromisoformat(at), kind, change_id)
        if (
            position.at.tzinfo is None
            or kind not in CHANGE_PERMISSIONS
            or type(change_id) is not int
            or not 0 < change_id < 2**31
        ):
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise McpInvalidInputError(
            ["cursor: 前の結果のnext_cursorをそのまま指定してください"]
        ) from exc
    return position


def read_changes(
    db: Session, repository: McpReadRepository, user: User, data: s.ProjectChangesInput
) -> s.ProjectChangesRead:
    """閲覧できる種別の保存済みの記録だけを、新しい順にまとめる。"""
    pid = data.project_id
    after = _position(data.cursor)
    coverage: dict[s.ChangeKind, s.ChangeCoverage] = {}
    found = []
    for kind, permission in CHANGE_PERMISSIONS.items():
        if kind not in data.kinds:
            coverage[kind] = s.ChangeCoverage(state="not_requested")
            continue
        if not can_read(db, user, pid, permission):
            coverage[kind] = s.ChangeCoverage(state="unavailable")
            continue
        coverage[kind] = s.ChangeCoverage(
            state="loaded",
            recorded=CHANGE_RECORDS[kind],
            oldest_record_at=repository.oldest_change(db, pid, kind),
        )
        found.extend(
            (row["changed_at"], kind, row["change_id"], row)
            for row in repository.changes(
                db,
                pid,
                kind,
                since=data.since,
                until=data.until,
                after=after,
                limit=data.page_size + 1,
            )
        )
    found.sort(key=lambda entry: entry[:3], reverse=True)
    page = found[: data.page_size]
    names = repository.user_names(
        db, {row["user_id"] for *_, row in page if row["user_id"] is not None}
    )
    items = [
        s.ProjectChange(
            kind=kind,
            change_id=change_id,
            target_type=_target_type(kind, row["target_type"]),
            target_id=str(row["target_id"]),
            action=row["action"],
            field=row["field"],
            version=row["version"],
            changed_by=names.get(row["user_id"]),
            changed_at=at.astimezone(UTC),
            read=None
            if row["action"] == "deleted"
            else reference(
                _target_type(kind, row["target_type"]), pid, row["target_id"]
            ),
        )
        for at, kind, change_id, row in page
    ]
    more = len(found) > data.page_size
    return s.ProjectChangesRead(
        project_id=pid,
        items=items,
        has_more=more,
        next_cursor=_cursor(items[-1]) if more else None,
        coverage=coverage,
        warnings=[
            "saved_records_only; changes_not_inferred_from_current_values",
            "no_records_does_not_mean_no_change; see_coverage",
            "values_and_reasons_not_included; "
            "target_may_since_be_deleted_or_unreadable",
            "todos_and_test_designs_not_covered",
        ],
    )
