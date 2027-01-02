"""開発用MCPの上限付き読取契約。既存28操作のschemaから分離する。"""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.schemas.home import HomeTimezone
from app.schemas.mcp_tools import PageInput, ToolInput
from app.schemas.my_work import (
    MyWorkDue,
    MyWorkGroupCounts,
    MyWorkItem,
    MyWorkKind,
    MyWorkKindCounts,
)
from app.schemas.search import SearchKind, SearchQuery

ReadState = Literal["loaded", "not_requested", "unavailable", "disabled", "unsupported"]
RelationKind = Literal["designs", "tasks", "tests", "documents"]
ChangeKind = Literal["requirement", "task", "qa", "document", "specification"]
Timezone = Annotated[HomeTimezone, Field(max_length=64)]
# 一般文書には保存された分類がない。題名からは推測せず未分類とする。
Classification = Literal["screen", "api", "database", "unclassified"]


class ProjectSearchInput(ToolInput):
    """既存検索と同じ8種を検索する。本文全文や履歴は返さない。"""

    query: SearchQuery = Field(pattern=r"^[^\x00]*$")
    entity_types: list[SearchKind] | None = Field(
        default=None, min_length=1, max_length=8
    )
    status: str | None = Field(
        default=None, min_length=1, max_length=50, pattern=r"^[^\x00]*$"
    )
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=50)


class RequirementContextInput(ToolInput):
    """現在の要件と正式関連を読む。全件/過去の固定版は返さない。"""

    requirement_id: int = Field(gt=0)
    include: list[RelationKind | Literal["review"]] = Field(
        default_factory=lambda: ["designs", "tasks", "tests", "documents"],
        max_length=5,
        description="reviewを加えると、この要件への指摘の件数と未解決の指摘への参照を返す。",
    )
    detail_level: Literal["summary", "standard", "full"] = "standard"
    relation_page: int = Field(default=1, ge=1, le=10000)
    relation_page_size: int = Field(default=10, ge=1, le=20)


class ProjectBriefInput(ToolInput):
    """基本情報と指定した集計だけを取得する。現在工程は推測しない。"""

    include: list[Literal["objectives", "tasks", "milestones"]] = Field(
        default_factory=lambda: ["objectives", "tasks", "milestones"], max_length=3
    )
    limit: int = Field(default=5, ge=1, le=20)
    as_of_date: date | None = Field(
        default=None,
        description="期限超過の比較日。省略時はtimezoneの当日、"
        "timezoneも省略した場合はUTC当日。",
    )
    timezone: Timezone | None = Field(
        default=None,
        description="「今日」を決めるIANAタイムゾーン。例：Asia/Tokyo。"
        "利用者の日付で尋ねられた場合に指定する。as_of_dateを優先する。",
    )


class TestCaseGetInput(ToolInput):
    """検索結果のテストケースIDで1件を読む。"""

    case_id: UUID


class WorkQueueInput(PageInput):
    """本人の識別子は受け取らず、接続した本人の作業だけを返す。"""

    timezone: Timezone = Field(
        default="UTC",
        description="期限の区分に使うIANAタイムゾーン。例：Asia/Tokyo。"
        "省略時はUTC。利用者の日付に合わせて指定する。",
    )
    kind: MyWorkKind | None = None
    due: MyWorkDue | None = Field(
        default=None, description="期限の区分。soonは明日から7日以内。"
    )


class ProjectChangesInput(ToolInput):
    """保存済みの変更記録を新しい順に読む。現在値から変更を作らない。"""

    kinds: list[ChangeKind] = Field(
        default_factory=lambda: [
            "requirement",
            "task",
            "qa",
            "document",
            "specification",
        ],
        min_length=1,
        max_length=5,
    )
    since: AwareDatetime | None = Field(
        default=None, description="この日時以後。タイムゾーンを含むISO 8601。"
    )
    until: AwareDatetime | None = Field(default=None, description="この日時より前。")
    cursor: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="前の結果のnext_cursor。同じ条件で続きを読む。",
    )
    page_size: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def validate_range(self) -> "ProjectChangesInput":
        """空になる期間を、記録なしと取り違えさせない。"""
        if self.since and self.until and self.since >= self.until:
            raise ValueError("sinceはuntilより前の日時を指定してください")
        return self


class ReadReference(BaseModel):
    """実在する追加読取ツールと識別引数。ツールがない対象はnullとする。"""

    tool: str
    arguments: dict[str, Any]


class ReadEntity(BaseModel):
    """種別の異なる数値/UUIDのIDを文字列へ正規化する。"""

    entity_type: str
    id: str
    project_id: int
    code: str | None = None
    title: str
    status: str | None = None
    version: int | None = None
    updated_at: datetime | None = None
    container_id: int | None = None
    container_version: int | None = None
    target_date: date | None = None
    classification: Classification | None = None
    read: ReadReference | None = None


class ReadPage(BaseModel):
    """live読取のため、複数ページをまたぐsnapshotの保証はしない。"""

    page: int
    page_size: int
    total: int
    has_more: bool
    next_page: int | None
    consistency: Literal["live"] = "live"


class ReadCollection(BaseModel):
    """未取得/権限外では件数とhas_moreを返さない。"""

    state: ReadState
    items: list[ReadEntity] = Field(default_factory=list)
    pagination: ReadPage | None = None
    read: ReadReference | None = None

    @model_validator(mode="after")
    def validate_unloaded(self):
        """取得前/権限外の関連へデータや件数を混入させない。"""
        if self.state != "loaded" and (self.items or self.pagination is not None):
            raise ValueError("未取得の関連へ結果や件数を設定できません")
        return self


class SearchMatch(ReadEntity):
    """本文の一致箇所は240文字以内。"""

    excerpt: str = Field(max_length=240)


class ProjectSearchRead(BaseModel):
    """summary専用の検索結果。"""

    project_id: int
    items: list[SearchMatch]
    pagination: ReadPage
    warnings: list[str] = Field(default_factory=list)


class RequirementContent(BaseModel):
    """summary時は本文未取得。nullの本文と未取得をstateで区別する。"""

    state: ReadState
    description: str | None = None
    acceptance_criteria: str | None = None
    rationale: str | None = None
    truncated_fields: list[str] = Field(default_factory=list)


class ReviewThread(BaseModel):
    """未解決の指摘の所在。本文は返さない。"""

    comment_id: int
    version: int
    field: str | None
    target_version: int | None
    replies: int
    created_at: datetime


class ReviewSummary(BaseModel):
    """返信を除く指摘を1件と数え、未取得と0件を区別する。"""

    state: ReadState
    unresolved: int | None = None
    resolved: int | None = None
    unresolved_by_field: dict[str, int] | None = None
    threads: list[ReviewThread] = Field(default_factory=list)
    threads_truncated: bool = False
    basis: str | None = None


class RequirementContextRead(BaseModel):
    """現在値の文脈であり、正式承認や要件合格を再計算しない。"""

    entity: ReadEntity
    document: ReadEntity
    section: ReadEntity | None
    content: RequirementContent
    relations: dict[RelationKind, ReadCollection]
    review: ReadCollection
    review_summary: ReviewSummary
    consistency: Literal["live"] = "live"
    warnings: list[str] = Field(default_factory=list)


class ObjectiveContext(BaseModel):
    """選択されている正本だけを参照し、説明から自動補完しない。"""

    state: ReadState
    source_state: Literal["selected", "unselected", "unavailable"] | None = None
    source_version: int | None = None
    document: ReadEntity | None = None
    goal: str | None = None
    scope: str | None = None
    completion_criteria: str | None = None
    truncated_fields: list[str] = Field(default_factory=list)
    # 正本の未選択と、選択した文書の目標が空であることを区別する。
    next_action: (
        Literal["ask_user_to_select_goal_source", "ask_user_to_set_goal"] | None
    ) = None
    guidance: str | None = None
    candidates: ReadCollection | None = None


class TaskCounts(BaseModel):
    """親と子を含む有効Task行の保存状態を数える。"""

    state: ReadState
    total: int | None = None
    by_status: dict[str, int] | None = None
    statuses_truncated: bool = False
    overdue: int | None = None
    as_of_date: date | None = None
    date_source: Literal["caller", "timezone", "default_utc"] | None = None
    timezone: str | None = None
    basis: str | None = None


class ProjectBriefRead(BaseModel):
    """全タスク本文を展開せず、出典と集計条件を返す。"""

    entity: ReadEntity
    description: str | None = None
    description_truncated: bool = False
    objectives: ObjectiveContext
    tasks: TaskCounts
    milestones: ReadCollection
    current_phase: ReadState = "unsupported"
    review_and_approvals: ReadState = "not_requested"
    warnings: list[str] = Field(default_factory=list)


class TestCaseDetailRead(BaseModel):
    """ケース生成時の内容と、現在の結果・変更影響。"""

    entity: ReadEntity
    design: ReadEntity
    item: ReadReference | None
    source: dict[str, Any]
    acknowledged_source: dict[str, Any] | None
    source_state: Literal["current", "changed", "inactive"]
    actual_result: str
    notes: str
    executed_by: str | None
    executed_at: datetime | None
    warnings: list[str] = Field(default_factory=list)


class WorkQueueItem(MyWorkItem):
    """その場で読める詳細の参照を加える。"""

    read: ReadReference | None = None


class WorkQueueRead(BaseModel):
    """接続した本人が次に対応する作業。種類ごとの取得可否も返す。"""

    project_id: int
    today: date
    timezone: str
    availability: dict[MyWorkKind | Literal["mentions"], ReadState]
    kind_counts: MyWorkKindCounts
    due_counts: MyWorkGroupCounts
    waiting_on_others: int
    items: list[WorkQueueItem]
    pagination: ReadPage
    warnings: list[str] = Field(default_factory=list)


class ProjectChange(BaseModel):
    """変更された項目名まで。変更前後の値と理由は返さない。"""

    kind: ChangeKind
    change_id: int
    target_type: str
    target_id: str
    action: str
    field: str | None = None
    version: int | None = None
    changed_by: str | None = None
    changed_at: datetime
    read: ReadReference | None = None


class ChangeCoverage(BaseModel):
    """記録がない期間や対象を、変更なしと取り違えないための範囲。"""

    state: ReadState
    recorded: str | None = None
    oldest_record_at: datetime | None = None


class ProjectChangesRead(BaseModel):
    """新しい順の変更記録と、種類ごとの取得範囲。"""

    project_id: int
    items: list[ProjectChange]
    has_more: bool
    next_cursor: str | None
    coverage: dict[ChangeKind, ChangeCoverage]
    warnings: list[str] = Field(default_factory=list)
