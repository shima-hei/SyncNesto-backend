"""設計のグループ・図・概要をやり取りする契約。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.design_content import (
    ArtifactKind,
    DatabaseColumn,
    json_size,
    validate_document_tree,
)
from app.schemas.specification import SpecificationListItem

DdlScope = Literal["table", "dependencies", "model"]

CollectionKind = Literal["group", "api_set", "db_model", "screen_audience"]
OpenApiComponentKind = Literal[
    "schemas",
    "parameters",
    "responses",
    "requestBodies",
    "headers",
    "securitySchemes",
    "examples",
    "callbacks",
    "links",
    "pathItems",
]


class CollectionInput(BaseModel):
    """グループ・仕様セット・DBモデル・利用者区分の設定。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: CollectionKind
    name: str = Field(min_length=1, max_length=200)
    parent_id: UUID | None = None
    configuration: dict = Field(default_factory=dict)
    version: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_configuration(self):
        """仕様セットの定義と入れ子サイズを検証する。"""
        validate_document_tree(self.configuration)
        if json_size(self.configuration) > 200_000:
            raise ValueError("設定は200KB以内にしてください")
        if self.kind != "group" and self.parent_id is not None:
            raise ValueError("親グループを指定できるのは機能グループだけです")
        return self


class CollectionRead(CollectionInput):
    """版付きの設計コレクション。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID


class OpenApiUsageItem(BaseModel):
    """共通コンポーネントを使用中の設計の概要。"""

    id: int
    title: str
    path: str
    method: str | None
    version: int


class OpenApiUsageRead(BaseModel):
    """使用中のAPIをセット内からページ取得する。"""

    items: list[OpenApiUsageItem]
    total: int
    page: int
    page_size: int


class MembershipUpdate(BaseModel):
    """案件内の機能グループへの所属を置換する。"""

    version: int = Field(ge=1)
    group_ids: set[UUID] = Field(max_length=40)


class PlacementInput(BaseModel):
    """図ごとの座標または配置解除。"""

    model_config = ConfigDict(extra="forbid")
    specification_id: int = Field(ge=1)
    x: int = Field(ge=0, le=100000)
    y: int = Field(ge=0, le=100000)
    hidden: bool = False
    version: int = Field(default=0, ge=0)


class PlacementRead(PlacementInput):
    """保存済みの図の配置。"""

    model_config = ConfigDict(from_attributes=True)


class PlacementUpdate(BaseModel):
    """複数ノードを同一トランザクションで移動する。"""

    group_id: UUID | None = None
    screen_id: int | None = Field(default=None, ge=1)
    placements: list[PlacementInput] = Field(min_length=1, max_length=100)


DiagramPort = Literal["top", "right", "bottom", "left"]


class DiagramPoint(BaseModel):
    x: int = Field(ge=0, le=110000)
    y: int = Field(ge=0, le=110000)


class ScreenEdgeRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_port: DiagramPort
    target_port: DiagramPort
    points: list[DiagramPoint] = Field(min_length=2, max_length=80)

    @model_validator(mode="after")
    def validate_segments(self):
        for a, b in zip(self.points, self.points[1:], strict=False):
            if (a.x == b.x) == (a.y == b.y):
                raise ValueError("経路には水平または垂直な線分を指定してください")
        return self


class ScreenEdgePlacementRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    route: ScreenEdgeRoute | None
    version: int


class ScreenEdgePlacementUpdate(ScreenEdgePlacementRead):
    model_config = ConfigDict(extra="forbid")
    source_id: int = Field(ge=1)
    transition_id: UUID
    group_id: UUID | None = None
    screen_id: int | None = Field(default=None, ge=1)
    version: int = Field(ge=0)


class ScreenThumbnailLayer(BaseModel):
    x: float
    y: float
    width: float
    height: float
    kind: str


class GroupRemovalImpact(BaseModel):
    version: int
    members: int
    children: int


class DictionaryColumns(BaseModel):
    """対象ページのカラム定義とキー制約の投影。"""

    columns: list[DatabaseColumn]
    primary_keys: list[UUID]
    foreign_keys: list[UUID]
    not_null: list[UUID]


DesignExplorerKind = Literal["api", "database"]


class DesignExplorerNode(BaseModel):
    """分類ツリーで必要な識別子と所属だけを取得する。"""

    id: int
    kind: DesignExplorerKind
    title: str
    identifier: str
    subtype: str
    collection_id: UUID | None
    group_ids: list[UUID]
    tags: list[str]


class DesignNode(SpecificationListItem):
    """詳細文書を含めずに図・一覧を表示する。"""

    identifier: str = ""
    subtype: str = ""
    collection_id: UUID | None = None
    group_ids: list[UUID] = Field(default_factory=list)
    placement: PlacementRead | None = None
    field_labels: list[str] = Field(default_factory=list)
    dictionary_columns: DictionaryColumns | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    column_count: int | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    foreign_key_count: int | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    logical_relation_count: int | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    pending_count: int = Field(default=0, exclude_if=lambda value: value == 0)
    tags: list[str] = Field(default_factory=list)
    thumbnail: list[ScreenThumbnailLayer] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    thumbnail_html: bool = Field(default=False, exclude_if=lambda value: not value)
    thumbnail_image_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class DesignEdge(BaseModel):
    """遷移・外部キー・論理関連から導出した接続線。"""

    id: UUID
    source_id: int
    target_id: int
    name: str
    kind: Literal["transition", "foreign_key", "logical"]
    condition: str = ""
    mode: Literal["page", "modal", "drawer", "new_tab", "other"] | None = Field(
        default=None, exclude_if=lambda value: value in {None, "page"}
    )
    common: bool = Field(default=False, exclude_if=lambda value: not value)
    event_pending: bool = Field(default=False, exclude_if=lambda value: not value)
    source_columns: list[str] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    target_columns: list[str] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    route_placement: ScreenEdgePlacementRead | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class DesignDiagram(BaseModel):
    """図と一覧の共通プロジェクション。"""

    kind: ArtifactKind
    nodes: list[DesignNode]
    edges: list[DesignEdge]
    total: int
    reference_ids: list[int] = Field(default_factory=list)
    has_more_references: bool = False


class DesignCount(BaseModel):
    """種類と状態の組み合わせごとの件数。"""

    kind: ArtifactKind
    status: str
    count: int


class DesignOverview(BaseModel):
    """最近の変更と対応対象を返す。"""

    counts: list[DesignCount]
    implementation_counts: list[DesignCount] = Field(
        default_factory=list,
        description="実装状態ごとの件数。改修予定はplanned、未設定はunsetで、"
        "implementedは改修予定を含まない",
    )
    implementation_needed: list[SpecificationListItem] = Field(default_factory=list)
    recent: list[SpecificationListItem]
    pending: list[SpecificationListItem]
    unresolved_reviews: list[SpecificationListItem] = Field(default_factory=list)
    impact_candidates: list[SpecificationListItem] = Field(default_factory=list)
    undefined_operations: list[SpecificationListItem] = Field(default_factory=list)
    unmapped_requirements: list[SpecificationListItem] = Field(default_factory=list)
    groups: list[CollectionRead]
    group_counts: dict[str, dict[str, int]]
    linked_requirements: int


class OpenApiImport(BaseModel):
    """OpenAPI差分の取得と選択した操作の反映。"""

    collection_id: UUID
    collection_version: int = Field(ge=1)
    document: dict
    selections: dict[str, int] | None = None


class OpenApiChange(BaseModel):
    """既存の設計IDと版を対応付けた取込候補。"""

    key: str
    action: Literal["add", "edit", "same", "retain"]
    title: str
    specification_id: int | None = None
    version: int = 0


class OpenApiResult(BaseModel):
    """取込差分と反映件数。"""

    changes: list[OpenApiChange]
    applied: int = 0


class FormatExport(BaseModel):
    """設計出力と検証結果。"""

    document: dict | None = None
    sql: str = ""
    table_count: int | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    prerequisites: list[str] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    warnings: list[str] = Field(default_factory=list)


class MockupPreviewRead(BaseModel):
    """許可リストを通過した隔離プレビュー文書。"""

    document: str
    css_blocked: bool


class DesignImpactItem(BaseModel):
    """確認する設計・タスク・要件・テストと変更の理由。"""

    key: str
    level: Literal["error", "warning", "review"]
    title: str
    target_type: str
    target_id: str
    container_id: int | None = None
    target_version: int | None = None
    target_paths: list[str] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    detail: str
    status: Literal["pending", "confirmed", "needs_action"] = "pending"
    change: "DesignImpactDifference | None" = Field(
        default=None, exclude_if=lambda value: value is None
    )


class DesignImpactDifference(BaseModel):
    base_version: int
    current_version: int
    before: str
    after: str
    subject: str = ""
    source_path: str | None = None


class ScreenDatabaseReference(BaseModel):
    """画面から呼ぶAPIと、そのAPIが参照するデータベース設計。"""

    api_id: int
    api_title: str
    database_id: int
    database_title: str


class ScreenDesignReference(BaseModel):
    id: int
    title: str
    kind: ArtifactKind
    paths: list[str]


class DesignImpactRead(BaseModel):
    """比較元と現在版を明示した変更影響。"""

    source_version: int
    base_version: int | None
    items: list[DesignImpactItem]
    changes: list[DesignImpactDifference] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    database_uses: list[ScreenDatabaseReference] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    related_designs: list[ScreenDesignReference] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )


class DesignImpactUpdate(BaseModel):
    """最新の設計版に紐付けて確認結果を保存する。"""

    source_version: int = Field(ge=1)
    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    status: Literal["confirmed", "needs_action"]
