"""要件定義schemaを定義するモジュール。"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field, model_validator

from app.schemas.change_log import (
    ChangeLogUserRead,
    ChangeLogValue,
    RequirementChangeLogActionCode,
    RequirementChangeLogFieldName,
    RequirementChangeLogTargetTypeCode,
)
from app.schemas.comment_image import CommentImageCreateFields, CommentImageReadFields
from app.schemas.comment_mention import CommentMentionOccurrence
from app.schemas.design_content import validate_document_tree
from app.schemas.project_objective import ObjectiveFields
from app.schemas.user import UserSummary


def _limited_tree(value: dict) -> dict:
    """保存後に応答へ変換できなくなる深さや要素数の値を、保存前に拒否する。"""
    validate_document_tree(value)
    return value


JsonObject = Annotated[dict, AfterValidator(_limited_tree)]


class RequirementDocumentBase(ObjectiveFields):
    """要件定義書schemaの共通フィールドを定義する基底schema。"""

    title: str
    document_code: str
    status: str = "draft"
    purpose: str | None = None
    target_system_name: str | None = None
    client_name: str | None = None
    vendor_name: str | None = None
    author_id: int | None = None
    reviewer_id: int | None = None
    approver_id: int | None = None
    approved_at: datetime | None = None


class RequirementDocumentCreate(RequirementDocumentBase):
    """要件定義書作成リクエストで受け取るschema。"""


class StandardRequirementDocumentCreate(RequirementDocumentCreate):
    """版を固定した標準7章と文書を一度に作成する。"""

    request_key: UUID
    template_version: Literal["standard_v1"] = "standard_v1"
    model_config = {"extra": "forbid"}


class RequirementDocumentUpdate(ObjectiveFields):
    """要件定義書更新リクエストで受け取るschema。"""

    version: int
    title: str | None = None
    document_code: str | None = None
    status: str | None = None
    purpose: str | None = None
    target_system_name: str | None = None
    client_name: str | None = None
    vendor_name: str | None = None
    author_id: int | None = None
    reviewer_id: int | None = None
    approver_id: int | None = None
    approved_at: datetime | None = None


class RequirementDocumentRead(RequirementDocumentBase):
    """要件定義書読み取り時に返すschema。"""

    id: int
    project_id: int
    version: int
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime
    author: UserSummary | None = None
    reviewer: UserSummary | None = None
    approver: UserSummary | None = None

    model_config = {"from_attributes": True}


class StandardRequirementDocumentResult(BaseModel):
    """新規作成と同じ送信の再開を区別する。"""

    document: RequirementDocumentRead
    replayed: bool


class RequirementDocumentListResponse(BaseModel):
    """要件定義書一覧レスポンスschema。"""

    items: list[RequirementDocumentRead]
    total: int
    page: int
    page_size: int


class RequirementDocumentExportCreate(BaseModel):
    """要件定義書出力リクエストで受け取るschema。"""

    format: str = "markdown"
    include_comments: bool = False
    include_change_logs: bool = False
    section_ids: list[int] | None = None


class RequirementDocumentExportRead(BaseModel):
    """要件定義書出力レスポンスschema。"""

    format: str
    content: str


class RequirementSectionBase(BaseModel):
    """要件定義セクションschemaの共通フィールドを定義する基底schema。"""

    title: str
    section_type: str
    content: str | None = None
    sort_order: int = 0
    status: str = "draft"


class RequirementSectionCreate(RequirementSectionBase):
    """要件定義セクション作成リクエストで受け取るschema。"""


class RequirementSectionUpdate(BaseModel):
    """要件定義セクション更新リクエストで受け取るschema。"""

    version: int
    title: str | None = None
    section_type: str | None = None
    content: str | None = None
    sort_order: int | None = None
    status: str | None = None


class RequirementSectionSortItem(BaseModel):
    """要件定義セクションの並び順更新項目schema。"""

    section_id: int
    sort_order: int
    version: int


class RequirementSectionSortUpdate(BaseModel):
    """要件定義セクションの並び順更新リクエストschema。"""

    items: list[RequirementSectionSortItem]


class RequirementSectionRead(RequirementSectionBase):
    """要件定義セクション読み取り時に返すschema。"""

    id: int
    document_id: int
    version: int
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RequirementBase(BaseModel):
    """要件schemaの共通フィールドを定義する基底schema。"""

    section_id: int | None = None
    requirement_code: str
    requirement_type: str
    category: str | None = None
    title: str
    description: str | None = None
    rationale: str | None = None
    acceptance_criteria: str | None = None
    priority: str = "must"
    status: str = "draft"
    source: str | None = None
    owner_id: int | None = None
    approved_by: int | None = None
    approved_at: datetime | None = None


class RequirementCreate(RequirementBase):
    """要件作成リクエストで受け取るschema。"""

    document_id: int
    requirement_code: str | None = None


class RequirementUpdate(BaseModel):
    """要件更新リクエストで受け取るschema。"""

    version: int
    section_id: int | None = None
    requirement_type: str | None = None
    category: str | None = None
    title: str | None = None
    description: str | None = None
    rationale: str | None = None
    acceptance_criteria: str | None = None
    priority: str | None = None
    status: str | None = None
    source: str | None = None
    owner_id: int | None = None
    approved_by: int | None = None
    approved_at: datetime | None = None
    change_summary: str | None = None
    reason: str | None = None


class RequirementRead(RequirementBase):
    """要件読み取り時に返すschema。"""

    id: int
    document_id: int
    version: int
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime
    owner: UserSummary | None = None

    model_config = {"from_attributes": True}


class RequirementSectionItemCount(BaseModel):
    """章にある有効な個別要件の件数。"""

    section_id: int
    count: int


class RequirementItemCounts(BaseModel):
    """定義書全体・未分類・章別の要件件数。"""

    total: int
    unclassified: int
    sections: list[RequirementSectionItemCount]


class RequirementListResponse(BaseModel):
    """要件一覧レスポンスschema。"""

    items: list[RequirementRead]
    total: int
    page: int
    page_size: int


class RequirementOpenIssueBase(BaseModel):
    """未決事項schemaの共通フィールドを定義する基底schema。"""

    related_requirement_id: int | None = None
    issue_code: str
    title: str
    description: str | None = None
    impact_scope: str | None = None
    assignee_id: int | None = None
    due_date: date | None = None
    status: str = "open"
    resolution: str | None = None
    blocks_approval: bool = True


class RequirementOpenIssueCreate(RequirementOpenIssueBase):
    """未決事項作成リクエストで受け取るschema。"""

    document_id: int
    issue_code: str | None = None


class RequirementOpenIssueUpdate(BaseModel):
    """未決事項更新リクエストで受け取るschema。"""

    version: int
    related_requirement_id: int | None = None
    title: str | None = None
    description: str | None = None
    impact_scope: str | None = None
    assignee_id: int | None = None
    due_date: date | None = None
    status: str | None = None
    resolution: str | None = None
    blocks_approval: bool | None = None
    reason: str | None = None


class RequirementOpenIssuePromoteCreate(BaseModel):
    """未決事項を要件へ昇格するリクエストで受け取るschema。"""

    version: int
    requirement_type: str = "functional"
    section_id: int | None = None
    category: str | None = None
    title: str | None = None
    description: str | None = None
    rationale: str | None = None
    acceptance_criteria: str | None = None
    priority: str = "must"
    status: str = "draft"
    source: str | None = None
    owner_id: int | None = None
    resolution: str | None = None
    reason: str | None = None


class RequirementOpenIssueRead(RequirementOpenIssueBase):
    """未決事項読み取り時に返すschema。"""

    id: int
    document_id: int
    version: int
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime
    # Q&Aへ移行済みの場合だけ持つ（OI-002）。移行済みの未決事項は読み取り専用。
    migrated_qa_id: int | None = None
    migrated_qa_code: str | None = None

    model_config = {"from_attributes": True}


class RequirementOpenIssueListResponse(BaseModel):
    """未決事項一覧レスポンスschema。"""

    items: list[RequirementOpenIssueRead]
    total: int
    page: int
    page_size: int


class RequirementChangeLogRead(BaseModel):
    """要件定義変更履歴読み取り時に返すschema。"""

    id: int
    document_id: int | None = None
    target_type: RequirementChangeLogTargetTypeCode
    target_id: int
    action: RequirementChangeLogActionCode
    field_name: RequirementChangeLogFieldName | None = None
    old_value: ChangeLogValue = None
    new_value: ChangeLogValue = None
    reason: str | None = None
    changed_by: int | None = None
    changed_by_user: ChangeLogUserRead | None = None
    changed_at: datetime


class RequirementChangeLogListResponse(BaseModel):
    """要件定義変更履歴一覧レスポンスschema。"""

    items: list[RequirementChangeLogRead]
    total: int
    page: int
    page_size: int


class RequirementApprovalRequestCreate(BaseModel):
    """要件定義承認申請リクエストで受け取るschema。"""

    target_type: str
    target_id: int
    approver_id: int
    comment: str | None = None


class RequirementApprovalDecisionCreate(BaseModel):
    """要件定義承認判断リクエストで受け取るschema。"""

    comment: str | None = None


class RequirementApprovalRead(BaseModel):
    """要件定義承認読み取り時に返すschema。"""

    id: int
    document_id: int
    target_type: str
    target_id: int
    status: str
    approver_id: int
    requested_by: int
    requested_at: datetime
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    comment: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RequirementApprovalListResponse(BaseModel):
    """要件定義承認一覧レスポンスschema。"""

    items: list[RequirementApprovalRead]
    total: int
    page: int
    page_size: int


class RequirementTargetCommentCreate(CommentImageCreateFields):
    """要件定義対象コメント作成リクエストで受け取るschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    target_type: str
    target_id: int
    target_anchor: JsonObject | None = None
    parent_comment_id: int | None = None
    body: str


class RequirementTargetCommentUpdate(BaseModel):
    """要件定義対象コメント更新リクエストで受け取るschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    version: int
    body: str
    reason: str | None = None


class DocumentPreviewQuote(BaseModel):
    """表示テキストに対する半開区間とその前後文脈。"""

    model_config = {"extra": "forbid"}

    anchor_format: Literal["rendered-text-v1"]
    scope: Literal["document_preview"]
    source_view: Literal["requirement_document_overview_tab"]
    preview_target_type: Literal["document", "section", "unassigned_requirements"]
    preview_target_id: int | None
    document_id: int = Field(gt=0)
    document_version: int = Field(gt=0)
    section_id: int | None = None
    section_version: int | None = None
    field: Literal["purpose", "section"]
    label: str = Field(max_length=1000)
    quote: str = Field(min_length=1, max_length=1000)
    source_value: str = Field(min_length=1, max_length=150_000)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    offset_unit: Literal["unicode_code_point"]
    prefix: str = Field(max_length=48)
    suffix: str = Field(max_length=48)

    @model_validator(mode="after")
    def check_offsets(self):
        """前後文脈と引用範囲が同じテキストから得られたことを確認する。"""
        start, end, text = self.start_offset, self.end_offset, self.source_value
        if (
            end - start != len(self.quote)
            or end > len(text)
            or not self.quote.strip()
            or text[start:end] != self.quote
            or self.prefix != text[max(0, start - 48) : start]
            or self.suffix != text[end : end + 48]
        ):
            raise ValueError("引用範囲と本文が一致しません。")
        return self


class RequirementTargetCommentReanchor(BaseModel):
    """最新版の本文上で引用だけを更新する。"""

    version: int = Field(gt=0)
    anchor: DocumentPreviewQuote


class RequirementTargetCommentStateUpdate(BaseModel):
    """要件定義対象コメント状態更新リクエストで受け取るschema。"""

    version: int
    reason: str | None = None


class RequirementTargetCommentRead(CommentImageReadFields):
    """要件定義対象コメント読み取り時に返すschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    id: int
    document_id: int
    target_type: str
    target_id: int
    target_anchor: dict | None = None
    parent_comment_id: int | None = None
    body: str
    author_id: int
    author: ChangeLogUserRead | None = None
    is_resolved: bool
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RequirementRevisionRead(BaseModel):
    """要件改訂履歴読み取り時に返すschema。"""

    id: int
    requirement_id: int
    version: int
    changed_by: int | None = None
    change_summary: str | None = None
    before_value: dict | None = None
    after_value: dict | None = None
    reason: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class RequirementDetailCreate(BaseModel):
    """要件詳細作成リクエストで受け取るschema。"""

    detail_type: str
    detail_json: JsonObject


class RequirementDetailUpdate(BaseModel):
    """要件詳細更新リクエストで受け取るschema。"""

    detail_type: str | None = None
    detail_json: JsonObject | None = None


class RequirementDetailRead(BaseModel):
    """要件詳細読み取り時に返すschema。"""

    id: int
    requirement_id: int
    detail_type: str
    detail_json: dict
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RequirementLinkCreate(BaseModel):
    """要件リンク作成リクエストで受け取るschema。"""

    linked_type: str
    linked_id: str
    linked_url: str | None = None
    status: str = "unknown"


class RequirementLinkUpdate(BaseModel):
    """要件リンク更新リクエストで受け取るschema。"""

    linked_type: str | None = None
    linked_id: str | None = None
    linked_url: str | None = None
    status: str | None = None


class RequirementLinkRead(BaseModel):
    """要件リンク読み取り時に返すschema。"""

    id: int
    requirement_id: int
    linked_type: str
    linked_id: str
    linked_url: str | None = None
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class RequirementRelationCreate(BaseModel):
    """要件関連作成リクエストで受け取るschema。"""

    target_type: str
    target_id: str
    relation_type: str
    description: str | None = None


class RequirementRelationTargetSummaryRead(BaseModel):
    """要件関連の関連先表示に使う軽量schema。"""

    id: str
    code: str | None = None
    title: str


class RequirementRelationRead(BaseModel):
    """要件関連読み取り時に返すschema。"""

    id: int
    document_id: int
    source_requirement_id: int
    target_type: str
    target_id: str
    relation_type: str
    description: str | None = None
    created_by: int | None = None
    created_by_user: ChangeLogUserRead | None = None
    target_summary: RequirementRelationTargetSummaryRead | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class RequirementCommentCreate(BaseModel):
    """要件コメント作成リクエストで受け取るschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    comment: str


class RequirementCommentRead(BaseModel):
    """要件コメント読み取り時に返すschema。"""

    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    id: int
    requirement_id: int
    user_id: int
    user: ChangeLogUserRead | None = None
    comment: str
    created_at: datetime

    model_config = {"from_attributes": True}


class RequirementReviewCreate(BaseModel):
    """要件レビュー作成リクエストで受け取るschema。"""

    reviewer_id: int
    status: str = "pending"
    comment: str | None = None
    reviewed_at: datetime | None = None


class RequirementReviewUpdate(BaseModel):
    """要件レビュー更新リクエストで受け取るschema。"""

    reviewer_id: int | None = None
    status: str | None = None
    comment: str | None = None
    reviewed_at: datetime | None = None


class RequirementReviewRead(BaseModel):
    """要件レビュー読み取り時に返すschema。"""

    id: int
    requirement_id: int
    reviewer_id: int
    status: str
    comment: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RequirementSummaryRead(BaseModel):
    """要件詳細画面用の集約レスポンスschema。"""

    requirement: RequirementRead
    details: list[RequirementDetailRead]
    links: list[RequirementLinkRead]
    comments: list[RequirementCommentRead]
    reviews: list[RequirementReviewRead]
    revisions: list[RequirementRevisionRead]
