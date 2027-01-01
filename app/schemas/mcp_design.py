"""画面・API・DBの設計を扱うMCP入力。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.design_content import (
    ArtifactKind,
    ScreenKind,
    json_size,
    validate_document_tree,
)
from app.schemas.design_review_request import DesignReviewCreate, DesignReviewDecision
from app.schemas.design_workspace import (
    CollectionInput,
    CollectionKind,
    DesignImpactUpdate,
    MembershipUpdate,
    ScreenEdgePlacementUpdate,
)
from app.schemas.mcp_tools import PageInput, ToolInput, WriteInput
from app.schemas.screen_design_v3 import ApiMergeApply, RelatedDraftCreate
from app.schemas.screen_diagram_review import ScreenDiagramCommentCreate
from app.schemas.screen_list import ScreenListBatch, ScreenListQuery
from app.schemas.specification import (
    ImplementationFilter,
    ImplementationStatus,
    SpecificationCommentCreate,
    SpecificationCommentUpdate,
    SpecificationCreate,
    SpecificationImplementationUpdate,
    SpecificationListItem,
    SpecificationUpdate,
)


class DesignListInput(PageInput):
    """設計本文を読み出さず、案件内の設計を検索する。"""

    kind: ArtifactKind | None = None
    q: str = Field(default="", max_length=200)
    implementation: ImplementationFilter | None = Field(
        default=None,
        description="実装状態。activeは廃止以外（未設定を含む）、unsetは未設定、"
        "plannedは改修予定、neededは実装が必要なもの（未実装と改修予定）",
    )


class DesignDiagramInput(PageInput):
    """設計図の対象を指定する。"""

    kind: ArtifactKind
    q: str = Field(default="", max_length=200)
    group_id: UUID | None = None
    collection_id: UUID | None = None
    include_references: bool = False
    screen_id: int | None = Field(default=None, ge=1)
    screen_kind: ScreenKind | None = None
    namespace: str = Field(default="", max_length=63)


class DesignScreenListInput(ToolInput):
    filters: ScreenListQuery = Field(default_factory=ScreenListQuery)


class DesignScreenListEditInput(WriteInput):
    data: ScreenListBatch


class DesignApiSearchInput(PageInput):
    q: str = Field(default="", max_length=200)
    group_id: UUID | None = None
    maturity: Literal["all", "provisional", "contract"] = "all"
    api_ids: list[Annotated[int, Field(ge=1, le=2_147_483_647)]] | None = Field(
        default=None, max_length=100
    )


class DesignApiUsesInput(PageInput):
    api_id: int = Field(ge=1)


class DesignSharedLayoutUsesInput(PageInput):
    layout_id: int = Field(ge=1)


class DesignApiMergePreviewInput(ToolInput):
    source_id: int = Field(ge=1)
    target_id: int = Field(ge=1)


class DesignApiMergeApplyInput(WriteInput):
    data: ApiMergeApply


class DesignRelatedDraftInput(WriteInput):
    data: RelatedDraftCreate


class DesignEdgePlacementInput(WriteInput):
    data: ScreenEdgePlacementUpdate


class DesignMembershipsInput(WriteInput):
    design_id: int = Field(ge=1)
    data: MembershipUpdate


class DesignImplementationStatusInput(WriteInput):
    """選んだ設計の実装状態。nullは未設定に戻す。"""

    design_ids: list[Annotated[int, Field(ge=1, le=2_147_483_647)]] = Field(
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
        description="1件を実装済みにするとき、最新より前の版を今の実装とする場合に指定する",
    )

    @model_validator(mode="after")
    def validate_versions(self):
        """画面のAPIと同じ条件で、版の指定を検証する。"""
        self.command()
        return self

    def command(self) -> SpecificationImplementationUpdate:
        """画面と共通の入力へ変換する。"""
        return SpecificationImplementationUpdate(
            specification_ids=self.design_ids,
            implementation_status=self.implementation_status,
            versions=self.versions,
            implemented_version=self.implemented_version,
        )


class DesignChangesInput(PageInput):
    """今の実装（または指定した版）と、現在の設計を比べる。"""

    design_id: int = Field(ge=1)
    base_version: int | None = Field(default=None, ge=1)


class DesignWithdrawInput(WriteInput):
    """確認した版から、改修案をすべて取りやめる。"""

    design_id: int = Field(ge=1)
    version: int = Field(ge=1)


class DesignReviewCreateInput(WriteInput):
    data: DesignReviewCreate


class DesignReviewDecisionInput(WriteInput):
    request_id: UUID
    data: DesignReviewDecision


class ScreenDiagramCommentWrite(WriteInput):
    data: ScreenDiagramCommentCreate


class ScreenDiagramCommentResolve(WriteInput):
    comment_id: int = Field(ge=1)
    data: SpecificationCommentUpdate


class DesignCommentListInput(PageInput):
    design_id: int = Field(ge=1)


class DesignCommentCreateInput(WriteInput):
    design_id: int = Field(ge=1)
    data: SpecificationCommentCreate


class DesignCommentUpdateInput(WriteInput):
    design_id: int = Field(ge=1)
    comment_id: int = Field(ge=1)
    data: SpecificationCommentUpdate


class DesignArtifactInput(ToolInput):
    """指定した設計・版の必要部分を取得する。"""

    design_id: int = Field(gt=0)
    revision: int | None = Field(default=None, gt=0)
    section: Literal["summary", "structure", "mockups", "openapi", "ddl"] = "summary"


class DesignArtifactSummary(SpecificationListItem):
    """既存の設計概要の応答項目を本文の読み込みなしで検証する。"""

    model_config = ConfigDict(str_strip_whitespace=True)
    project_id: int
    implemented_at: datetime | None = None
    created_by: int
    updated_by: int
    assignee_id: int | None = None


class DesignArtifactCreate(WriteInput):
    """設計の下書き作成。"""

    data: SpecificationCreate


class DesignArtifactUpdate(WriteInput):
    """取得した版を指定した下書きの更新。"""

    design_id: int = Field(gt=0)
    data: SpecificationUpdate


DesignItemSection = Literal[
    "fields",
    "actions",
    "steps",
    "api_use_items",
    "states",
    "transitions",
    "artboards",
    "components",
    "mockups",
    "layout_images",
    "annotations",
    "shared_layouts",
    "request_fields",
    "response_fields",
    "responses",
    "processing_steps",
    "columns",
    "constraints",
    "indexes",
    "relationships",
    "mappings",
]


# 子の構成は親のIDで絞る。親の構成で取得したIDを渡す。
PARENT_SECTIONS: dict[str, str] = {
    "components": "artboards",
    "steps": "actions",
    "api_use_items": "steps",
}
PARENT_ID_DESCRIPTION = (
    "componentsはartboards、stepsはactions、api_use_itemsはstepsで取得した親のID。"
    "この3構成では必須、それ以外の構成では指定しない。"
)


def validate_parent_id(section: str, parent_id: UUID | None) -> None:
    """親が必要な構成と不要な構成を、次に取得する構成が分かる文で拒否する。"""
    parent = PARENT_SECTIONS.get(section)
    if parent is not None and parent_id is None:
        raise ValueError(
            f"{section}にはparent_idが必要です。"
            f"先に{parent}を取得し、親のIDを指定してください"
        )
    if parent is None and parent_id is not None:
        raise ValueError(f"{section}ではparent_idを指定しないでください")


class DesignItemsInput(PageInput):
    """指定した構成項目だけを下書きまたは固定版からページ取得する。"""

    design_id: int = Field(gt=0)
    revision: int | None = Field(default=None, gt=0)
    section: DesignItemSection
    parent_id: UUID | None = Field(default=None, description=PARENT_ID_DESCRIPTION)
    item_ids: set[UUID] | None = Field(default=None, max_length=50)
    include_html: bool = Field(
        default=False,
        description="mockupsだけで使う。item_idsで選んだ3件までのhtmlとcssを含めて返す",
    )

    @model_validator(mode="after")
    def validate_parent(self):
        validate_parent_id(self.section, self.parent_id)
        if self.include_html and (
            self.section != "mockups" or not 1 <= len(self.item_ids or ()) <= 3
        ):
            raise ValueError(
                "include_htmlはmockupsで使い、item_idsに1〜3件を指定してください"
            )
        return self


class MockupReplacement(BaseModel):
    """保存済みのHTMLまたはCSSの一か所だけを置き換える。"""

    model_config = ConfigDict(extra="forbid")
    field: Literal["html", "css"]
    old_text: str = Field(
        min_length=1,
        description="置き換える前の文字列。一か所だけに一致する長さで指定する",
    )
    new_text: str = Field(description="置き換えた後の文字列。空にすると削除する")


class DesignItemEdit(BaseModel):
    """レコードのUUIDを保持し、項目単位で追加・更新・削除する。"""

    model_config = ConfigDict(extra="forbid")
    section: DesignItemSection
    parent_id: UUID | None = Field(default=None, description=PARENT_ID_DESCRIPTION)
    item_id: UUID
    mode: Literal["add", "update", "remove"]
    values: dict = Field(default_factory=dict)
    replacements: list[MockupReplacement] = Field(
        default_factory=list,
        max_length=50,
        description="mockupsのupdateだけで使う。htmlとcssの一部を順に置き換え、全文を送り直さない",
    )

    @model_validator(mode="after")
    def validate_edit(self):
        validate_parent_id(self.section, self.parent_id)
        if self.replacements:
            if self.section != "mockups" or self.mode != "update":
                raise ValueError("replacementsはmockupsのupdateだけで使えます")
            if self.values.keys() & {item.field for item in self.replacements}:
                raise ValueError(
                    "同じhtml・cssをvaluesとreplacementsで同時に指定できません"
                )
        if "id" in self.values or (self.mode == "remove" and self.values):
            raise ValueError("項目IDは変更できません。削除には値を指定しないでください")
        return self


class DesignArtifactPatch(BaseModel):
    """設計の版を指定して、必要なフィールドだけを差し替える。"""

    model_config = ConfigDict(extra="forbid")
    design_id: int = Field(gt=0)
    version: int = Field(gt=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=10000)
    change_kind: Literal["revision", "wording"] = Field(
        default="revision",
        description="実装済みの設計だけで使う。revisionは改修案として保存し、今の実装を残す。"
        "wordingは利用者が実装は変わらないと確認した記載の直しだけに使う",
    )
    settings: dict = Field(default_factory=dict)
    items: list[DesignItemEdit] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_edits(self):
        if not (
            self.title is not None
            or self.summary is not None
            or self.settings
            or self.items
        ):
            raise ValueError("変更内容を指定してください")
        if "type" in self.settings:
            raise ValueError("設計種別を変更できません")
        if {item.section for item in self.items} & self.settings.keys() or (
            "artboards" in self.settings
            and any(item.section == "components" for item in self.items)
        ):
            raise ValueError("同じ構成を一括置換と項目操作で同時に指定できません")
        return self


class DesignArtifactPatchBatch(WriteInput):
    """複数設計の差分を1トランザクションで下書きへ保存する。"""

    updates: list[DesignArtifactPatch] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_batch(self):
        if len({item.design_id for item in self.updates}) != len(self.updates):
            raise ValueError("一括更新に同じ設計を複数指定できません")
        data = self.model_dump(mode="json")
        validate_document_tree(data)
        if json_size(data) > 600_000:
            raise ValueError("一括更新は600KB以内にしてください")
        return self


class DesignLinksInput(PageInput):
    design_id: int = Field(gt=0)


class DesignImpactInput(DesignLinksInput):
    base_version: int | None = Field(default=None, gt=0)


class DesignImpactWrite(WriteInput):
    design_id: int = Field(gt=0)
    data: DesignImpactUpdate


class DesignCollectionInput(ToolInput):
    collection_id: UUID
    kind: CollectionKind


class DesignCollectionCreate(WriteInput):
    data: CollectionInput


class DesignCollectionUpdate(DesignCollectionCreate):
    collection_id: UUID


class DesignGroupRemovalImpact(ToolInput):
    group_id: UUID


class DesignGroupRemove(WriteInput):
    group_id: UUID
    version: int = Field(ge=1)


class DesignReviewListInput(ToolInput):
    pending_only: bool = True
