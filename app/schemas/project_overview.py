"""プロジェクト概要の集約表示用schema。"""

from datetime import date, datetime

from pydantic import BaseModel, Field


class RequirementOverview(BaseModel):
    total: int
    covered: int
    uncovered: int


class TaskOverview(BaseModel):
    total: int
    done: int
    overdue: int
    blocked: int


class TestOverview(BaseModel):
    total: int
    executed: int
    passed: int
    failed: int
    not_run: int
    failed_without_issue: int


class IssueOverview(BaseModel):
    total: int
    open: int


class QaOverview(BaseModel):
    """閲覧できるQ&Aの件数。ゲスト種別は顧客公開だけを数える。"""

    total: int
    unresolved: int
    overdue: int
    blocks_approval: int | None = Field(
        description="未解決で「承認前に解決」が付く件数。ゲスト種別にはnull"
    )


class OverviewAttention(BaseModel):
    kind: str
    code: str
    title: str
    state: str
    target_id: str
    document_id: int | None = None
    design_id: int | None = None


class OverviewAttentionItem(OverviewAttention):
    """種類ごとの明細の1行。"""

    owner_name: str | None = Field(
        default=None,
        description="担当者。Q&Aは回答待ちなら回答者、確認待ちなら質問者",
    )
    due_date: date | None = None


class OverviewAttentionGroup(BaseModel):
    """止まっていることの1種類。"""

    kind: str
    total: int = Field(description="条件に合う全件数")
    oldest_due_date: date | None = Field(
        default=None, description="条件に合う全件のうち一番早い期限"
    )
    items: list[OverviewAttentionItem] = Field(
        max_length=3,
        description="最大3件。先に並ぶ種類にも当たる項目は含めない",
    )


class ProjectActivity(BaseModel):
    kind: str
    action: str
    code: str
    title: str
    actor_name: str | None = None
    occurred_at: datetime
    target_id: str
    document_id: int | None = None
    design_id: int | None = None


class ProjectOverviewRead(BaseModel):
    requirements: RequirementOverview | None = None
    tasks: TaskOverview | None = None
    tests: TestOverview | None = None
    issues: IssueOverview | None = None
    qa: QaOverview | None = None
    today: date = Field(description="期限の判定に使った暦日")
    attention: list[OverviewAttention]
    attention_groups: list[OverviewAttentionGroup]
    activities: list[ProjectActivity]


class ProjectActivityListRead(BaseModel):
    items: list[ProjectActivity]
    page: int
    page_size: int
    has_more: bool
