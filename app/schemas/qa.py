"""Q&A（質問票）APIの入出力。"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.comment_image import CommentImageCreateFields, CommentImageReadFields
from app.schemas.comment_mention import CommentMentionOccurrence
from app.schemas.smart_link import SmartLinkRead

QaStatus = Literal["awaiting_answer", "awaiting_confirmation", "resolved", "withdrawn"]
QaVisibility = Literal["internal", "customer"]
QaCommentAudience = Literal["internal", "customer"]
QaListScope = Literal["all", "assigned_to_me", "asked_by_me"]
QaSort = Literal["code", "-code", "due_date", "-due_date", "updated_at", "-updated_at"]
QaRelationType = Literal["related", "task_created", "requirement_created"]
# プロジェクト自体・添付は関連付けの対象にしない。
QaLinkKind = Literal[
    "specification",
    "requirement_document",
    "requirement",
    "task",
    "test_design",
    "test_item",
    "test_case",
    "document",
]


def _strip_required(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("Enter a value")
    return value


class QaUserRead(BaseModel):
    """一覧・詳細に表示する軽量ユーザー。"""

    id: int
    name: str


class QaCategoryRead(BaseModel):
    """分類。"""

    id: int
    name: str
    sort_order: int
    version: int

    model_config = {"from_attributes": True}


class QaCategoryCreate(BaseModel):
    """分類の追加。"""

    name: str = Field(min_length=1, max_length=100)
    sort_order: int = Field(default=0, ge=0, le=100000)

    _name = field_validator("name")(_strip_required)


class QaCategoryUpdate(BaseModel):
    """分類の名称変更・並べ替え。"""

    version: int
    name: str | None = Field(default=None, min_length=1, max_length=100)
    sort_order: int | None = Field(default=None, ge=0, le=100000)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value)


class QaCategoryList(BaseModel):
    """分類一覧。"""

    items: list[QaCategoryRead]


class QaItemCreate(BaseModel):
    """詳細登録とクイック登録の入力。件名以外は省略できる。"""

    title: str = Field(min_length=1, max_length=255)
    question: str = Field(default="", max_length=20000)
    answerer_id: int | None = None
    due_date: date | None = None
    category_id: int | None = None
    visibility: QaVisibility = "internal"
    # 未決事項の役割（OI-001）。設定には requirement:update が必要。
    requirement_document_id: int | None = None
    blocks_approval: bool = False
    impact_scope: str | None = Field(default=None, max_length=2000)
    # 設計画面などの「質問する」から、その項目を関連付けた状態で登録する（QA-005）。
    link: "QaLinkCreate | None" = None

    _title = field_validator("title")(_strip_required)


class QaItemUpdate(BaseModel):
    """質問の項目・回答・公開範囲の編集。状態は操作APIで変える。"""

    version: int
    title: str | None = Field(default=None, min_length=1, max_length=255)
    question: str | None = Field(default=None, max_length=20000)
    answerer_id: int | None = None
    due_date: date | None = None
    category_id: int | None = None
    visibility: QaVisibility | None = None
    answer: str | None = Field(default=None, max_length=20000)
    requirement_document_id: int | None = None
    blocks_approval: bool | None = None
    impact_scope: str | None = Field(default=None, max_length=2000)

    @field_validator("title")
    @classmethod
    def strip_title(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value)


class QaAnswer(BaseModel):
    """回答する。"""

    version: int
    answer: str = Field(min_length=1, max_length=20000)

    _answer = field_validator("answer")(_strip_required)


class QaAccept(BaseModel):
    """了承する。質問者以外の代理解決では理由が必要。"""

    version: int
    reason: str | None = Field(default=None, max_length=2000)


class QaReturn(BaseModel):
    """差し戻す・追加質問する。内容はコメントとして残す。"""

    version: int
    comment: str = Field(min_length=1, max_length=20000)

    _comment = field_validator("comment")(_strip_required)


class QaWithdraw(BaseModel):
    """取り下げる。"""

    version: int
    reason: str = Field(min_length=1, max_length=2000)

    _reason = field_validator("reason")(_strip_required)


class QaReopen(BaseModel):
    """解決済み・取り下げを回答待ちへ戻す。"""

    version: int
    reason: str | None = Field(default=None, max_length=2000)


class QaRequirementDocumentRead(BaseModel):
    """紐付いた要件定義書。ゴミ箱にある場合は返さない。"""

    id: int
    title: str


class QaItemRead(BaseModel):
    """Q&Aの詳細と一覧の行。"""

    id: int
    project_id: int
    qa_code: str
    title: str
    question: str
    status: QaStatus
    visibility: QaVisibility
    asker: QaUserRead | None
    answerer: QaUserRead | None
    due_date: date | None
    is_overdue: bool
    category: QaCategoryRead | None
    answer: str | None
    answered_by: QaUserRead | None
    answered_at: datetime | None
    resolved_by: QaUserRead | None
    resolved_at: datetime | None
    withdrawn_reason: str | None
    withdrawn_at: datetime | None
    requirement_document_id: int | None
    requirement_document: QaRequirementDocumentRead | None
    blocks_approval: bool
    impact_scope: str | None
    # 未決事項から移行したQ&Aの元のIDとコード（OI-002・OI-003）。ゲストには返さない。
    # 旧IDは、未決事項を対象にした過去のレビューコメントを引くために使う。
    legacy_open_issue_id: int | None = None
    legacy_open_issue_code: str | None = None
    version: int
    created_at: datetime
    updated_at: datetime


class QaItemList(BaseModel):
    """ページ単位の一覧。"""

    items: list[QaItemRead]
    total: int
    page: int
    page_size: int


class QaSummary(BaseModel):
    """一覧上部の件数。"""

    total: int
    awaiting_answer: int
    awaiting_confirmation: int
    resolved: int
    withdrawn: int
    overdue: int


class QaLinkCreate(BaseModel):
    """スマートリンクと同じ参照形式で関連付ける。"""

    kind: QaLinkKind
    id: str = Field(min_length=1, max_length=36)
    container_id: int | None = Field(default=None, gt=0, le=2147483647)


class QaLinkRead(BaseModel):
    """閲覧できる関連だけを返す。"""

    id: int
    relation_type: QaRelationType
    target: SmartLinkRead
    created_at: datetime


class QaLinkList(BaseModel):
    """関連一覧。"""

    items: list[QaLinkRead]


class QaReverseLinkList(BaseModel):
    """対象から見た関連Q&Aと未解決件数。"""

    items: list[QaItemRead]
    unresolved_count: int


class QaCommentCreate(BaseModel):
    """コメント。顧客公開の質問だけ顧客向けを選べる。"""

    body: str = Field(min_length=1, max_length=20000)
    parent_comment_id: int | None = None
    audience: QaCommentAudience = "internal"
    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    _body = field_validator("body")(_strip_required)


class QaCommentPost(QaCommentCreate, CommentImageCreateFields):
    """画面からの投稿。MCPの入力には画像を含めない。"""


class QaCommentUpdate(BaseModel):
    """本文の編集。公開先は変えられない。"""

    version: int
    body: str = Field(min_length=1, max_length=20000)
    mentions: list[CommentMentionOccurrence] = Field(
        default_factory=list, max_length=100
    )

    _body = field_validator("body")(_strip_required)


class QaCommentRead(CommentImageReadFields):
    """コメント。"""

    id: int
    qa_item_id: int
    parent_comment_id: int | None
    audience: QaCommentAudience
    body: str
    mentions: list[CommentMentionOccurrence]
    is_resolved: bool
    version: int
    created_by: QaUserRead | None
    created_at: datetime
    updated_at: datetime


class QaCommentList(BaseModel):
    """コメント一覧。"""

    items: list[QaCommentRead]


class QaChangeLogRead(BaseModel):
    """変更履歴の1件。"""

    id: int
    action: str
    field_name: str | None
    old_value: object | None
    new_value: object | None
    reason: str | None
    changed_by: QaUserRead | None
    created_at: datetime


class QaChangeLogList(BaseModel):
    """変更履歴一覧。"""

    items: list[QaChangeLogRead]


class QaTaskCreate(BaseModel):
    """Q&Aからタスクを起票する。省略時はQ&Aの件名・回答者・回答希望日を使う。"""

    version: int
    title: str | None = Field(default=None, min_length=1, max_length=255)
    assignee_id: int | None = None
    due_date: date | None = None
    task_type: str = "other"


class QaTodoCreate(BaseModel):
    """Q&AからToDoを作る。省略時は件名を使い、担当は自分にする。"""

    title: str | None = Field(default=None, min_length=1, max_length=255)
    assignee_id: int | None = None
    due_date: date | None = None


class QaRequirementCreate(BaseModel):
    """要件へ反映する。未決事項の「要件へ昇格」と同じ入力。省略時はQ&Aの件名と質問・回答を使う。"""

    version: int
    requirement_type: str = "functional"
    section_id: int | None = None
    category: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    rationale: str | None = None
    acceptance_criteria: str | None = None
    priority: str = "must"
    status: str = "draft"
    source: str | None = None
    owner_id: int | None = None


class QaRequirementCreated(BaseModel):
    """作成した要件と更新後のQ&A。"""

    requirement_id: int
    requirement_code: str
    document_id: int
    item: QaItemRead


class QaTaskCreated(BaseModel):
    """作成したタスクと更新後のQ&A。"""

    task_id: int
    task_code: str
    item: QaItemRead


class GuestQaCreate(BaseModel):
    """招待ゲストの起票。公開範囲は顧客公開に固定し、回答者・分類は社内側が決める。"""

    title: str = Field(min_length=1, max_length=255)
    question: str = Field(default="", max_length=20000)
    due_date: date | None = None

    _title = field_validator("title")(_strip_required)


class GuestQaCommentCreate(BaseModel):
    """招待ゲストのコメント。常に顧客向けで、メンションは扱わない。"""

    body: str = Field(min_length=1, max_length=20000)
    parent_comment_id: int | None = None

    _body = field_validator("body")(_strip_required)


class QaGuestAnswererRead(BaseModel):
    """顧客公開の質問の回答者にできる、有効な参加中の招待ゲスト。"""

    id: int
    name: str
    display_label: str
    expires_at: datetime


class QaGuestAnswererList(BaseModel):
    items: list[QaGuestAnswererRead]


# ---- CSV取り込み（QA-009） ----

QA_IMPORT_MAX_CHARS = 2_000_000
QaImportOnError = Literal["skip", "abort"]


class QaImportRequest(BaseModel):
    """取り込むCSVの本文。文字コードは画面側でUTF-8へ変換して送る。"""

    content: str = Field(min_length=1, max_length=QA_IMPORT_MAX_CHARS)


class QaImportCommit(QaImportRequest):
    """登録方法。``skip`` は誤りのない行だけを登録する。

    ``abort`` は誤りが1行でもあれば何も登録しない。
    """

    on_error: QaImportOnError = "abort"


class QaImportRow(BaseModel):
    """CSVの1行を検証した結果。``line`` は見出しを1行目とする行番号。"""

    line: int
    title: str
    question: str
    category: str | None
    answerer: QaUserRead | None
    due_date: date | None
    visibility: QaVisibility
    errors: list[str]


class QaImportPreview(BaseModel):
    rows: list[QaImportRow]
    total: int
    valid: int
    invalid: int


class QaImportCreated(BaseModel):
    line: int
    id: int
    qa_code: str


class QaImportResult(BaseModel):
    created: list[QaImportCreated]
    skipped: list[QaImportRow]
