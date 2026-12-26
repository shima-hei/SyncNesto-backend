"""task の読み取りクエリ。"""

from sqlalchemy import select

from app.models.test_design import TestCaseIssue


def linked_test_issue(db, task):
    return db.scalar(
        select(TestCaseIssue.id).where(TestCaseIssue.task_id == task.id).limit(1)
    )
