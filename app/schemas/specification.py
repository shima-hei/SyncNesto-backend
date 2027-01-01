"""API・画面の項目型と設計レビュー契約。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    StringConstraints,
    model_validator,
)

from app.schemas.comment_image import CommentImageCreateFields, CommentImageReadFields
from app.schemas.design_content import (
    ArtifactKind,
    DatabaseSpecification,
    DesignMapping,
    HtmlMockup,
    LayoutAnnotation,
    ProcessingStep,
    ScreenKind,
    ScreenLayoutImage,
    ScreenTransition,
    SharedLayoutAssignment,
    WireframeArtboard,
    ensure_unique_design_ids,
    json_size,
)


class SpecificationField(BaseModel):
    """順番を変えても指摘先が変わらない入出力項目。"""

    model_config = ConfigDict(extra="forbid")
    id: UUID = Field(default_factory=uuid4)
    name: str = Field(default="", max_length=200)
    logical_id: str = Field(default="", max_length=100)
    parent_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    category: (
        Literal["input", "select", "display", "action", "list", "decoration"] | None
    ) = Field(default=None, exclude_if=lambda value: value is None)
    options_api_id: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )
    ui_component: str = Field(default="", max_length=100)
    default_value: str = Field(default="", max_length=1000)
    constraints: str = Field(default="", max_length=3000)
    minimum: float | None = Field(
        default=None, allow_inf_nan=False, exclude_if=lambda value: value is None
    )
    maximum: float | None = Field(
        default=None, allow_inf_nan=False, exclude_if=lambda value: value is None
    )
    min_length: int | None = Field(
        default=None, ge=0, le=100000, exclude_if=lambda value: value is None
    )
    max_length: int | None = Field(
        default=None, ge=0, le=100000, exclude_if=lambda value: value is None
    )
    format: str = Field(default="", max_length=100, exclude_if=lambda value: not value)
    pattern: str = Field(
        default="", max_length=1000, exclude_if=lambda value: not value
    )
    choices: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=100, exclude_if=lambda value: not value
    )
    visibility: str = Field(default="", max_length=1000)
    enabled_when: str = Field(default="", max_length=1000)
    error_message: str = Field(default="", max_length=1000)
    data_type: str = Field(default="string", max_length=100)
    required: bool = False
    description: str = Field(default="", max_length=5000)
    example: str = Field(default="", max_length=5000)
    validation: str = Field(default="", max_length=5000)
    location: Literal[
        "path", "query", "header", "cookie", "body", "display", "action"
    ] = "body"

    @model_validator(mode="after")
    def validate_bounds(self):
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("最小値は最大値以下にしてください")
        if (
            self.min_length is not None
            and self.max_length is not None
            and self.min_length > self.max_length
        ):
            raise ValueError("最小文字数は最大文字数以下にしてください")
        return self


class SpecificationRule(BaseModel):
    """レスポンス、画面操作・遷移、状態を説明する行。"""

    model_config = ConfigDict(extra="forbid")
    id: UUID = Field(default_factory=uuid4)
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=5000)
    destination: str = Field(default="", max_length=1000)


class ScreenEvent(SpecificationRule):
    """画面イベントの処理と分岐。"""

    trigger: str = Field(default="", max_length=200)
    field_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    steps: list[ProcessingStep] = Field(default_factory=list, max_length=100)


class ScreenState(SpecificationRule):
    """設計対象システムの画面状態と利用者区分。"""

    audience: str = Field(default="", max_length=200)
    audience_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    event_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    message: str = Field(default="", max_length=1000)
    field_id: UUID | None = None
    display: Literal["unchanged", "visible", "hidden"] = "unchanged"
    access: Literal["unchanged", "enabled", "disabled", "read_only"] = "unchanged"
    value: str = Field(default="", max_length=1000)


class ApiSpecification(BaseModel):
    """設計段階のAPI契約。外部へのAPI実行は行わない。"""

    model_config = ConfigDict(extra="forbid")
    type: Literal["api"] = "api"
    collection_id: UUID | None = None
    operation: dict | None = None
    provisional: bool = Field(default=False, exclude_if=lambda value: not value)
    superseded_by_id: int | None = Field(
        default=None, gt=0, exclude_if=lambda value: value is None
    )
    detail_confirmed: bool = Field(default=False, exclude_if=lambda value: not value)
    mappings: list[DesignMapping] = Field(default_factory=list, max_length=100)
    processing_steps: list[ProcessingStep] = Field(default_factory=list, max_length=100)
    method: (
        Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"]
        | None
    ) = "GET"
    path: str = Field(default="", max_length=1000)
    authentication: str = Field(default="", max_length=5000)
    authorization: str = Field(default="", max_length=5000)
    request_fields: list[SpecificationField] = Field(
        default_factory=list, max_length=200
    )
    response_fields: list[SpecificationField] = Field(
        default_factory=list, max_length=200
    )
    responses: list[SpecificationRule] = Field(default_factory=list, max_length=100)
    notes: str = Field(default="", max_length=20000)


class RepresentativePreview(BaseModel):
    """保存済みのモックアップ、ワイヤーフレーム、参考画像を指す。"""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["wireframe", "html", "image"]
    target_id: UUID


class ScreenSpecification(BaseModel):
    """画面項目、振る舞い、遷移、例外時の表示。"""

    model_config = ConfigDict(extra="forbid")
    type: Literal["screen"] = "screen"
    screen_kind: ScreenKind = "other"
    transitions: list[ScreenTransition] = Field(default_factory=list, max_length=150)
    artboards: list[WireframeArtboard] = Field(default_factory=list, max_length=20)
    mappings: list[DesignMapping] = Field(default_factory=list, max_length=100)
    mockups: list[HtmlMockup] = Field(default_factory=list, max_length=15)
    layout_images: list[ScreenLayoutImage] = Field(
        default_factory=list, max_length=15, exclude_if=lambda value: not value
    )
    annotations: list[LayoutAnnotation] = Field(
        default_factory=list, max_length=150, exclude_if=lambda value: not value
    )
    shared_layouts: list[SharedLayoutAssignment] = Field(
        default_factory=list, max_length=15, exclude_if=lambda value: not value
    )
    representative_preview: RepresentativePreview | None = None
    route: str = Field(default="", max_length=1000)
    audience: str = Field(default="", max_length=5000)
    reference_url: HttpUrl | None = None
    fields: list[SpecificationField] = Field(default_factory=list, max_length=200)
    actions: list[ScreenEvent] = Field(default_factory=list, max_length=100)
    states: list[ScreenState] = Field(default_factory=list, max_length=100)
    notes: str = Field(default="", max_length=20000)

    @model_validator(mode="after")
    def validate_item_references(self):
        """画面内で消失した項目への参照を検出する。"""
        preview = self.representative_preview
        if preview is not None and preview.kind != "image":
            candidates = self.artboards if preview.kind == "wireframe" else self.mockups
            if all(item.id != preview.target_id for item in candidates):
                raise ValueError("代表プレビューのアートボード・HTMLが見つかりません")
        field_ids = {item.id for item in self.fields}
        event_ids = {item.id for item in self.actions}
        state_ids = {item.id for item in self.states}
        if any(
            layout.state_id and layout.state_id not in state_ids
            for layout in [*self.mockups, *self.layout_images]
        ):
            raise ValueError("HTML・画像の状態は同じ画面から選択してください")
        if len({item.image_id for item in self.layout_images}) != len(
            self.layout_images
        ):
            raise ValueError("同じ参考画像を重複して登録できません")
        transitions = {item.id: item for item in self.transitions}
        if any(item.field_id not in field_ids for item in self.annotations):
            raise ValueError("注釈が参照する画面項目が見つかりません")
        if len({item.target_id for item in self.shared_layouts}) != len(
            self.shared_layouts
        ):
            raise ValueError("同じ共通レイアウトを重複して適用できません")
        parents = {item.id: item.parent_id for item in self.fields}
        for item in self.fields:
            parent, seen = item.parent_id, {item.id}
            while parent is not None:
                if parent in seen or parent not in parents:
                    raise ValueError("項目の親子関係を確認してください")
                seen.add(parent)
                parent = parents[parent]
        for event in self.actions:
            if event.field_id is not None and event.field_id not in field_ids:
                raise ValueError("イベントの対象項目が見つかりません")
            for step in event.steps:
                if step.transition_id is not None:
                    transition = transitions.get(step.transition_id)
                    if transition is None or transition.event_id not in {
                        None,
                        event.id,
                    }:
                        raise ValueError(
                            "処理の遷移は同じ画面とイベントから選択してください"
                        )
                if step.api_use and any(
                    set(item.field_ids) - field_ids for item in step.api_use.items
                ):
                    raise ValueError("API利用要求の画面項目が見つかりません")
        for transition in self.transitions:
            if transition.event_id is not None and transition.event_id not in event_ids:
                raise ValueError("遷移のイベントが見つかりません")
        for state in self.states:
            if state.field_id is not None and state.field_id not in field_ids:
                raise ValueError("状態の対象項目が見つかりません")
            if state.event_id is not None and (
                state.event_id not in event_ids or state.field_id is not None
            ):
                raise ValueError(
                    "ルールの対象には画面項目またはイベントを指定してください"
                )
            if state.audience_id is not None and not state.audience.strip():
                raise ValueError("固定版に残す利用者区分名を指定してください")
        for board in self.artboards:
            if board.state_id is not None and board.state_id not in state_ids:
                raise ValueError("アートボードの状態が見つかりません")
            for item in board.components:
                if item.field_id is not None and item.field_id not in field_ids:
                    raise ValueError("ワイヤーフレームの画面項目が見つかりません")
                if item.event_id is not None and item.event_id not in event_ids:
                    raise ValueError("ワイヤーフレームのイベントが見つかりません")
        return self


SpecificationContent = Annotated[
    ApiSpecification | ScreenSpecification | DatabaseSpecification,
    Field(discriminator="type"),
]
SpecificationStatus = Literal["draft", "in_review", "changes_requested", "approved"]
ImplementationStatus = Literal["not_implemented", "implemented", "deprecated"]
# activeは廃止以外（未設定を含む）、unsetは未設定だけを表す。
# plannedは改修予定、neededは実装が必要なもの（未実装と改修予定）を表す。
ImplementationFilter = Literal[
    "active",
    "not_implemented",
    "implemented",
    "deprecated",
    "unset",
    "planned",
    "needed",
]
# 改修案、記載の編集、改修の取りやめ。
SpecificationChangeKind = Literal["revision", "wording", "withdrawn"]
DesignChangeKind = Literal["added", "changed", "removed"]
SpecificationTarget = Literal[
    "requirement", "task", "test_item", "specification", "document"
]


class SpecificationCreate(BaseModel):
    """名前だけから下書きを開始できる構造化文書。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=10000)
    content: SpecificationContent

    @model_validator(mode="after")
    def unique_item_ids(self):
        """同じ指摘先UUIDを複数の行に割り当てない。"""
        content = self.content.model_dump(mode="json")
        ensure_unique_design_ids(content)
        if json_size(content) > 500_000:
            raise ValueError("設計書の本文は500KB以内にしてください")
        return self


class SpecificationUpdate(SpecificationCreate):
    """読み込んだ版で本文を更新する。"""

    version: int = Field(ge=1)
    change_kind: Literal["revision", "wording"] = Field(
        default="revision",
        description="実装済みの設計だけで使う。revisionは改修案として保存し、今の実装を残す。"
        "wordingは実装を変えない記載の直しで、保存した版を今の実装とする",
    )


class SpecificationWithdraw(BaseModel):
    """確認した版から、改修案をすべて取りやめる。"""

    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class DesignChangeDetail(BaseModel):
    """項目の中で値が違う場所。見本は原本を返さず、種類だけを示す。"""

    path: str
    kind: DesignChangeKind = "changed"
    before: JsonValue = None
    after: JsonValue = None


class DesignChange(BaseModel):
    """利用者が1件として読む変更点。追加・削除では項目全体を持つ。"""

    section: str
    item_id: str | None = None
    name: str = ""
    kind: DesignChangeKind
    before: JsonValue = None
    after: JsonValue = None
    details: list[DesignChangeDetail] = Field(default_factory=list)


class DesignChangesRead(BaseModel):
    """2つの版の違い。"""

    base_version: int
    version: int
    changes: list[DesignChange]


class ImplementedVersionFields(BaseModel):
    """今動いている内容の版と、そこから変わった項目の数。"""

    implemented_version: int | None = None
    change_count: int = Field(
        default=0, description="実装済みの版から変わった項目の数。1以上が改修予定"
    )


class SpecificationRead(ImplementedVersionFields, SpecificationCreate):
    """現在の設計書。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    kind: ArtifactKind
    status: SpecificationStatus
    implementation_status: ImplementationStatus | None = None
    implemented_at: datetime | None = None
    version: int
    created_by: int
    updated_by: int
    assignee_id: int | None = None
    updated_at: datetime


class SpecificationListItem(ImplementedVersionFields):
    """本文をロードしない一覧項目。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: ArtifactKind
    title: str
    summary: str
    status: SpecificationStatus
    implementation_status: ImplementationStatus | None = None
    version: int
    updated_at: datetime


class SpecificationList(BaseModel):
    items: list[SpecificationListItem]
    total: int
    page: int
    page_size: int


class SpecificationStatusUpdate(BaseModel):
    version: int = Field(ge=1)
    status: SpecificationStatus
    pending_api_acknowledged: bool = False
    proxy_reason: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None
    ) = Field(
        default=None,
        description="承認依頼の依頼先以外が承認を記録する場合に必須。それ以外では使わない",
    )


class SpecificationImplementationUpdate(BaseModel):
    """選んだ設計の実装状態をまとめて変える。nullは未設定に戻す。"""

    model_config = ConfigDict(extra="forbid")
    specification_ids: list[Annotated[int, Field(ge=1, le=2_147_483_647)]] = Field(
        min_length=1, max_length=100
    )
    implementation_status: ImplementationStatus | None
    versions: dict[int, int] | None = Field(
        default=None,
        max_length=100,
        description="設計IDごとの、利用者が確認した最新版。1件でも違えば全件を変えない",
    )
    implemented_version: int | None = Field(
        default=None,
        ge=1,
        description="1件を実装済みにするとき、最新より前の版を今の実装として記録する場合に指定する",
    )

    @model_validator(mode="after")
    def validate_versions(self):
        """版の指定漏れと、対象のない版の指定を区別する。"""
        if self.versions is not None and set(self.versions) != set(
            self.specification_ids
        ):
            raise ValueError("確認した版は、選んだ設計のすべてに指定してください")
        if self.implemented_version is not None and (
            self.implementation_status != "implemented"
            or len(set(self.specification_ids)) != 1
        ):
            raise ValueError("実装済みの版は、1件を実装済みにするときだけ指定できます")
        return self


class SpecificationApprovalRequestRead(BaseModel):
    """設計に残っている承認依頼と、代理の記録になるかどうか。"""

    requester_name: str
    reviewer_name: str
    version: int
    created_at: datetime
    requires_proxy_reason: bool


class SpecificationProxyApprovalRead(BaseModel):
    """依頼先の承認を、別の人が代理で記録した内容。"""

    model_config = ConfigDict(from_attributes=True)
    reviewer_name: str
    recorded_by_name: str
    reason: str
    recorded_at: datetime


class SpecificationCommentCreate(CommentImageCreateFields):
    specification_version: int = Field(ge=1)
    field_path: str = Field(min_length=1, max_length=300)
    parent_id: int | None = Field(default=None, ge=1)
    body: str = Field(min_length=1, max_length=5000)
    quote: str | None = Field(default=None, min_length=1, max_length=800)
    quote_start: int | None = Field(default=None, ge=0, le=100000)

    @model_validator(mode="after")
    def validate_quote(self):
        """引用とUnicode code pointで数えた開始位置を同時に指定する。"""
        if (self.quote is None) != (self.quote_start is None):
            raise ValueError("選択範囲の引用と開始位置を両方指定してください")
        return self


class SpecificationCommentUpdate(BaseModel):
    version: int = Field(ge=1)
    is_resolved: bool


class SpecificationCommentRead(CommentImageReadFields):
    model_config = ConfigDict(from_attributes=True)
    id: int
    author_id: int
    author_name: str = "メンバー"
    author_avatar_url: str | None = None
    field_path: str
    parent_id: int | None = None
    field_snapshot: str
    quote_start: int | None = None
    specification_version: int
    body: str
    is_resolved: bool
    version: int
    created_at: datetime
    anchor_changed: bool = False


class SpecificationRevisionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    number: int
    change_kind: SpecificationChangeKind | None = None
    snapshot: dict
    created_by: int
    created_at: datetime
    proxy_approval: SpecificationProxyApprovalRead | None = None


class SpecificationRevisionSummary(BaseModel):
    """一覧では本文を返さない。"""

    model_config = ConfigDict(from_attributes=True)
    number: int
    change_kind: SpecificationChangeKind | None = None
    created_by: int
    created_at: datetime


class SpecificationLinkCreate(BaseModel):
    target_type: SpecificationTarget
    target_id: str = Field(min_length=1, max_length=50)


class SpecificationLinkRead(SpecificationLinkCreate):
    id: int | None = None
    title: str
    container_id: int | None = None
    target_kind: ArtifactKind | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
