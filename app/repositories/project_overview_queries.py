"""project_overview の読み取りクエリ。"""

from sqlalchemy import func, select

from app.models.audit_log import AuditLog
from app.models.requirement import (
    Requirement,
    RequirementChangeLog,
    RequirementDocument,
)
from app.models.task import Task, TaskChangeLog
from app.models.test_design import TestCase, TestCaseIssue, TestDesign, TestExecution
from app.models.user import User


def cases(db, project_id):
    return db.scalars(
        select(TestCase)
        .join(TestDesign, TestDesign.id == TestCase.design_id)
        .where(
            TestDesign.project_id == project_id,
            TestDesign.deleted_at.is_(None),
        )
    )


def task_counts(db, overdue_scope, blocked_scope, task_scope):
    return db.execute(
        select(
            func.count(Task.id),
            func.count(Task.id).filter(Task.status == "done"),
            func.count(Task.id).filter(*overdue_scope),
            func.count(Task.id).filter(blocked_scope),
            func.min(Task.due_date).filter(*overdue_scope),
            func.min(Task.due_date).filter(blocked_scope),
        ).where(*task_scope)
    )


def overdue_tasks(db, task_scope, overdue_scope, attention_limit):
    return db.scalars(
        select(Task)
        .where(*task_scope, *overdue_scope)
        .order_by(Task.due_date, Task.id)
        .limit(attention_limit)
    )


def issue_counts(db, open_scope, issue_scope):
    return db.execute(
        select(
            func.count(Task.id),
            func.count(Task.id).filter(open_scope),
            func.min(Task.due_date).filter(open_scope),
        ).where(*issue_scope)
    )


def linked_cases(db, failed, project_id):
    return db.scalars(
        select(TestCaseIssue.case_id)
        .join(Task, Task.id == TestCaseIssue.task_id)
        .where(
            TestCaseIssue.case_id.in_([case.id for case in failed]),
            Task.project_id == project_id,
            Task.deleted_at.is_(None),
        )
    )


def requirement_history(db, project_id, fetch_limit):
    return db.execute(
        select(RequirementChangeLog, RequirementDocument, Requirement)
        .join(
            RequirementDocument,
            RequirementDocument.id == RequirementChangeLog.document_id,
        )
        .outerjoin(
            Requirement,
            (Requirement.id == RequirementChangeLog.target_id)
            & (RequirementChangeLog.target_type == "requirement_item")
            & (Requirement.document_id == RequirementDocument.id),
        )
        .where(
            RequirementDocument.project_id == project_id,
            RequirementDocument.deleted_at.is_(None),
            RequirementChangeLog.target_type.in_(("document", "requirement_item")),
        )
        .order_by(
            RequirementChangeLog.changed_at.desc(),
            RequirementChangeLog.id.desc(),
        )
        .limit(fetch_limit)
    )


def task_history(db, project_id, fetch_limit):
    return db.execute(
        select(TaskChangeLog, Task)
        .join(Task, Task.id == TaskChangeLog.target_id)
        .where(
            TaskChangeLog.project_id == project_id,
            TaskChangeLog.target_type == "task",
            Task.project_id == project_id,
            Task.deleted_at.is_(None),
        )
        .order_by(TaskChangeLog.changed_at.desc(), TaskChangeLog.id.desc())
        .limit(fetch_limit)
    )


def design_history(db, project_id, fetch_limit):
    return db.execute(
        select(AuditLog, TestDesign)
        .join(TestDesign, TestDesign.id == AuditLog.resource_id)
        .where(
            AuditLog.project_id == project_id,
            AuditLog.resource_type == "test_design",
            AuditLog.event_type.in_(
                (
                    "test_design.created",
                    "test_design.updated",
                )
            ),
            TestDesign.project_id == project_id,
            TestDesign.deleted_at.is_(None),
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(fetch_limit)
    )


def execution_history(db, project_id, fetch_limit):
    return db.execute(
        select(TestExecution, TestCase)
        .join(TestCase, TestCase.id == TestExecution.case_id)
        .join(TestDesign, TestDesign.id == TestCase.design_id)
        .where(TestDesign.project_id == project_id, TestDesign.deleted_at.is_(None))
        .order_by(TestExecution.executed_at.desc(), TestExecution.id.desc())
        .limit(fetch_limit)
    )


def actor_names(db, actor_ids):
    return db.execute(select(User.id, User.name).where(User.id.in_(actor_ids)))


def blocked_tasks(db, task_scope, overdue_ids, attention_limit):
    return db.scalars(
        select(Task)
        .where(
            *task_scope,
            Task.status == "blocked",
            Task.id.not_in(overdue_ids),
        )
        .order_by(Task.updated_at.desc(), Task.id.desc())
        .limit(attention_limit)
    )


def uncovered_requirements(db, uncovered_ids, attention_limit):
    return db.scalars(
        select(Requirement)
        .where(Requirement.id.in_(uncovered_ids))
        .order_by(Requirement.id)
        .limit(attention_limit)
    )


def open_issues(db, issue_scope, done_statuses, attention_limit):
    return db.scalars(
        select(Task)
        .where(*issue_scope, Task.status.not_in(done_statuses))
        .order_by(
            (Task.priority == "critical").desc(),
            (Task.priority == "high").desc(),
            Task.updated_at.desc(),
        )
        .limit(attention_limit)
    )
