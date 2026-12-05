"""タスク管理schemaを定義するモジュール。"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.change_log import (
    ChangeLogUserRead,
    ChangeLogValue,
    TaskChangeLogActionCode,
    TaskChangeLogFieldName,
    TaskChangeLogTargetTypeCode,
)
from app.schemas.comment_image import CommentImageCreateFields, CommentImageReadFields
from app.schemas.comment_mention import CommentMentionOccurrence
from app.schemas.task_phase import (
    EffortBasis,
    EffortTotals,
    PhaseAssignment,
    PhaseScope,
)

TaskHierarchyFilter = Literal[
    "parent", "root_parent", "middle_parent", "leaf", "standalone"
]


class TaskBase(BaseModel):
    """タスクschemaの共通フィールドを定義する基底schema。"""

    parent_task_id: int | None = None
    task_code: str
    title: str
    description: str | None = None
    task_type: str = "other"
    status: str = "backlog"
    priority: str = "medium"
    assignee_id: int | None = None
    reporter_id: int | None = None
    start_date: date | None = None
    due_date: date | None = None
    actual_start_date: date | None = None
    actual_end_date: date | None = None
    progress_percent: int = Field(default=0, ge=0, le=100)
    estimated_minutes: int | None = Field(default=None, ge=0)
    actual_minutes: int | None = Field(default=None, ge=0)
    estimated_basis: EffortBasis = "own"
    actual_basis: EffortBasis = "own"
    sort_order: int = 0
    tags: list[str] = Field(default_factory=list)


class TaskCreate(TaskBase):
    """タスク作成リクエストで受け取るschema。"""

    task_code: str | None = None
    phase_assignment: PhaseAssignment | None = None
    requirement_id: int | None = None
    relation_type: str = "implements"


class TaskUpdate(BaseModel):
    """タスク更新リクエストで受け取るschema。"""

    version: int
    phase_assignment: PhaseAssignment | None = None
    estimated_basis: EffortBasis | None = None
    actual_basis: EffortBasis | None = None
    parent_task_id: int | None = None
    task_code: str | None = None
    title: str | None = None
    description: str | None = None
    task_type: str | None = None
    status: str | None = None
    priority: str | None = None
    assignee_id: int | None = None
    reporter_id: int | None = None
    start_date: date | None = None
    due_date: date | None = None
    actual_start_date: date | None = None
    actual_end_date: date | None = None
    progress_percent: int | None = Field(default=None, ge=0, le=100)
    estimated_minutes: int | None = Field(default=None, ge=0)
    actual_minutes: int | None = Field(default=None, ge=0)
    planned_minutes: int | None = Field(
        default=None, ge=0, le=2_147_483_647, strict=True
    )
    remaining_minutes: int | None = Field(
        default=None, ge=0, le=2_147_483_647, strict=True
    )
    sort_order: int | None = None
    tags: list[str] | None = None
    change_reason: str | None = None

    @model_validator(mode="after")
    def validate_basis(self):
        """省略は保持、根拠のnull解除は拒否する。"""
        if any(
            key in self.model_fields_set and getattr(self, key) is None
            for key in ("estimated_basis", "actual_basis")
        ):
            raise ValueError("工数の根拠にnullは指定できません")
        return self


class TaskPlanningUpdate(BaseModel):
    """状態や実績を変更しない、Task行単位の計画更新schema。"""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1, strict=True)
    assignee_id: int | None = Field(default=None, strict=True)
    start_date: date | None = None
    due_date: date | None = None
    estimated_minutes: int | None = Field(
        default=None, ge=0, le=2_147_483_647, strict=True
    )
    planned_minutes: int | None = Field(
        default=None, ge=0, le=2_147_483_647, strict=True
    )
    remaining_minutes: int | None = Field(
        default=None, ge=0, le=2_147_483_647, strict=True
    )
    change_reason: str | None = None

    @model_validator(mode="after")
    def validate_planning_fields(self):
        """省略と解除を区別し、変更対象のない更新を拒否する。"""
        if not self.model_fields_set & {
            "assignee_id",
            "start_date",
            "due_date",
            "estimated_minutes",
            "planned_minutes",
            "remaining_minutes",
        }:
            raise ValueError("計画の変更対象を1項目以上指定してください")
        return self


class TaskRequirementSummary(BaseModel):
    """タスクに紐づく要件の概要を返すschema。"""

    id: int
    requirement_code: str
    title: str
    relation_id: int
    relation_type: str


class TaskParentSummary(BaseModel):
    """一覧の表示範囲外でも親Taskを名称で識別する軽量参照。"""

    id: int
    title: str
    task_code: str


class TaskRead(TaskBase):
    """タスク読み取り時に返すschema。"""

    id: int
    project_id: int
    version: int
    planned_minutes: int | None = None
    remaining_minutes: int | None = None
    task_type_name: str | None = None
    parent_summary: TaskParentSummary | None = None
    has_children: bool = False
    phase_scope: PhaseScope = "unclassified"
    phase_id: int | None = None
    phase_name: str | None = None
    phase_archived: bool = False
    effort_totals: EffortTotals | None = None
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime
    is_overdue: bool = False
    is_blocked: bool = False
    requirements: list[TaskRequirementSummary] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class TaskBulkUpdateTarget(BaseModel):
    """一括更新するタスクと編集時点の版。"""

    id: int = Field(gt=0)
    version: int = Field(gt=0)


class TaskBulkUpdateFields(BaseModel):
    """一覧の一括操作で編集できるフィールド。"""

    model_config = ConfigDict(extra="forbid")

    status: str | None = None
    assignee_id: int | None = None
    due_date: date | None = None
    change_reason: str | None = None

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set & {"status", "assignee_id", "due_date"}:
            raise ValueError("更新項目を指定してください")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("ステータスにnullは指定できません")
        return self


class TaskBulkUpdate(BaseModel):
    """同じ変更を案件内の複数タスクに適用する。"""

    tasks: list[TaskBulkUpdateTarget] = Field(min_length=1, max_length=100)
    changes: TaskBulkUpdateFields

    @model_validator(mode="after")
    def validate_unique_tasks(self):
        if len({task.id for task in self.tasks}) != len(self.tasks):
            raise ValueError("同じタスクを複数回指定できません")
        return self


class TaskBulkUpdateFailure(BaseModel):
    """保存されなかった行の理由。"""

    id: int
    code: str
    message: str


class TaskBulkUpdateResponse(BaseModel):
    """確定した更新内容と、更新できなかった行を返す。"""

    saved: list[TaskRead]
    failed: list[TaskBulkUpdateFailure]


class TaskListResponse(BaseModel):
    """タスク一覧レスポンスschema。"""

    items: list[TaskRead]
    total: int
    page: int
    page_size: int


class TaskBoardPreviewQuery(BaseModel):
    """ボード初回表示または単一列の追加ページの条件。"""

    page: int = Field(default=1, ge=1, le=2_147_483_647)
    page_size: int = Field(default=20, ge=1, le=20)
    fold_completed: bool = True
    status: str | None = None
    statuses: list[str] | None = Field(default=None, max_length=50)
    exclude_statuses: list[str] | None = Field(default=None, max_length=50)
    hierarchy: TaskHierarchyFilter | None = None
    assignee_id: int | None = None
    requirement_id: int | None = None
    parent_task_id: int | None = None
    phase_scope: PhaseScope | None = None
    phase_id: int | None = Field(default=None, gt=0)
    root_only: bool | None = None
    start_date_from: date | None = None
    due_date_to: date | None = None
    overdue: bool | None = None
    task_type: str | None = None
    priority: str | None = None
    tag: str | None = None
    sort: str | None = None
    q: str | None = None

    @model_validator(mode="after")
    def require_status_for_later_pages(self) -> "TaskBoardPreviewQuery":
        if self.page > 1 and not self.status:
            raise ValueError("追加ページでは状態を指定してください")
        return self


class TaskBoardColumnPreview(BaseModel):
    """状態の総件数、表示カード、子が存在するカードの直接の子件数。"""

    total: int
    items: list[TaskRead]
    child_counts: dict[int, int]


class TaskBoardPreviewResponse(BaseModel):
    """状態別の初回表示。該当タスクがない状態は省略する。"""

    columns: dict[str, TaskBoardColumnPreview]


class TaskTagListResponse(BaseModel):
    """プロジェクト内タスクタグ候補一覧レスポンスschema。"""

    items: list[str]


class TaskCommentTextCreate(BaseModel):
    """タスクコメント作成リクエストで受け取るschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    parent_comment_id: int | None = None
    body: str


class TaskCommentCreate(TaskCommentTextCreate, CommentImageCreateFields):
    """Webからコメントと画像を作成する。"""


class TaskCommentUpdate(BaseModel):
    """タスクコメント更新リクエストで受け取るschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    version: int
    body: str


class TaskCommentStateUpdate(BaseModel):
    """タスクコメント状態更新リクエストで受け取るschema。"""

    version: int


class TaskCommentTextRead(BaseModel):
    """タスクコメント読み取り時に返すschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    id: int
    task_id: int
    parent_comment_id: int | None = None
    body: str
    is_resolved: bool
    version: int
    created_by: int | None = None
    created_by_user: ChangeLogUserRead | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TaskCommentRead(TaskCommentTextRead, CommentImageReadFields):
    """Web表示用の添付メタデータを含む。"""


class TaskChangeLogRead(BaseModel):
    """タスク変更履歴読み取り時に返すschema。"""

    id: int
    task_id: int
    target_type: TaskChangeLogTargetTypeCode = "task"
    action: TaskChangeLogActionCode
    field_name: TaskChangeLogFieldName | None = None
    old_value: ChangeLogValue = None
    new_value: ChangeLogValue = None
    reason: str | None = None
    created_by: int | None = None
    created_by_user: ChangeLogUserRead | None = None
    created_at: datetime


class TaskChangeLogListResponse(BaseModel):
    """タスク変更履歴一覧レスポンスschema。"""

    items: list[TaskChangeLogRead]
    total: int
    page: int
    page_size: int


class RequirementTaskRelationCreate(BaseModel):
    """要件タスク関連作成リクエストで受け取るschema。"""

    task_id: int
    relation_type: str = "implements"


class RequirementTaskCreate(TaskCreate):
    """要件配下からタスクを作成するリクエストschema。"""


class RequirementTaskRelationRead(BaseModel):
    """要件タスク関連読み取り時に返すschema。"""

    id: int
    requirement_id: int
    task_id: int
    relation_type: str
    created_by: int | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class RequirementTaskProgressRead(BaseModel):
    """要件に紐づくタスク進捗読み取りschema。"""

    requirement_id: int
    task_count: int
    progress_percent: int
    status: str


class TaskDependencyCreate(BaseModel):
    """タスク依存関係作成リクエストで受け取るschema。"""

    predecessor_task_id: int
    successor_task_id: int
    dependency_type: str = "finish_to_start"
    lag_days: int = 0


class TaskDependencyUpdate(BaseModel):
    """タスク依存関係更新リクエストで受け取るschema。"""

    version: int
    dependency_type: str | None = None
    lag_days: int | None = None


class TaskDependencyRead(BaseModel):
    """タスク依存関係読み取り時に返すschema。"""

    id: int
    predecessor_task_id: int
    successor_task_id: int
    dependency_type: str
    lag_days: int
    version: int
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class MilestoneBase(BaseModel):
    """マイルストーンschemaの共通フィールドを定義する基底schema。"""

    title: str
    description: str | None = None
    target_date: date
    status: str = "planned"


class MilestoneCreate(MilestoneBase):
    """マイルストーン作成リクエストで受け取るschema。"""


class MilestoneUpdate(BaseModel):
    """マイルストーン更新リクエストで受け取るschema。"""

    version: int
    title: str | None = None
    description: str | None = None
    target_date: date | None = None
    status: str | None = None


class MilestoneRead(MilestoneBase):
    """マイルストーン読み取り時に返すschema。"""

    id: int
    project_id: int
    version: int
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BoardBase(BaseModel):
    """ボードschemaの共通フィールドを定義する基底schema。"""

    name: str
    description: str | None = None
    board_type: str = "kanban"


class BoardCreate(BoardBase):
    """ボード作成リクエストで受け取るschema。"""


class BoardUpdate(BaseModel):
    """ボード更新リクエストで受け取るschema。"""

    version: int
    name: str | None = None
    description: str | None = None
    board_type: str | None = None


class BoardRead(BoardBase):
    """ボード読み取り時に返すschema。"""

    id: int
    project_id: int
    version: int
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BoardColumnBase(BaseModel):
    """ボード列schemaの共通フィールドを定義する基底schema。"""

    name: str
    status_key: str
    sort_order: int = 0
    wip_limit: int | None = Field(default=None, ge=0)
    is_done_column: bool = False


class BoardColumnCreate(BoardColumnBase):
    """ボード列作成リクエストで受け取るschema。"""


class BoardColumnUpdate(BaseModel):
    """ボード列更新リクエストで受け取るschema。"""

    version: int
    name: str | None = None
    status_key: str | None = None
    sort_order: int | None = None
    wip_limit: int | None = Field(default=None, ge=0)
    is_done_column: bool | None = None


class BoardColumnRead(BoardColumnBase):
    """ボード列読み取り時に返すschema。"""

    id: int
    board_id: int
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TaskMoveRequest(BaseModel):
    """ボード上のタスク移動リクエストで受け取るschema。"""

    status: str
    sort_order: int
    version: int
    change_reason: str | None = None


class TaskBoardPlacement(BaseModel):
    """カードを同じ列内または別列の指定位置へ移す。"""

    status: str
    version: int = Field(gt=0)
    anchor_task_id: int | None = Field(default=None, gt=0)
    after_anchor: bool = False
    change_reason: str | None = None


class GanttResponse(BaseModel):
    """ガントチャート取得レスポンスschema。"""

    tasks: list[TaskRead]
    dependencies: list[TaskDependencyRead]
    milestones: list[MilestoneRead]
