"""画面内の仮登録とAPI利用情報をやり取りする。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.design_content import ApiUse, ScreenTransitionInput
from app.schemas.specification import (
    ApiSpecification,
    SpecificationListItem,
    SpecificationRead,
    SpecificationUpdate,
)


class ApiCandidate(BaseModel):
    id: int
    title: str
    summary: str
    method: str | None
    path: str
    operation_id: str
    group_ids: list[UUID]
    collection_id: UUID | None
    maturity: Literal["provisional", "requested", "contract", "detailed"]
    screen_count: int


class ApiCandidates(BaseModel):
    items: list[ApiCandidate]
    total: int
    page: int
    page_size: int


class ApiUseRead(BaseModel):
    screen_id: int
    screen_title: str
    event_id: UUID
    event_name: str
    step_id: UUID
    step_name: str
    use: ApiUse | None


class ApiUses(BaseModel):
    items: list[ApiUseRead]
    total: int
    page: int
    page_size: int
    screen_count: int
    pending_count: int
    requirement_count: int = 0
    reviewing_screen_count: int = 0
    approved_screen_count: int = 0
    api: ApiCandidate


class SharedLayoutUse(BaseModel):
    screen_id: int
    screen_title: str
    layout_version: int


class SharedLayoutUses(BaseModel):
    items: list[SharedLayoutUse]
    total: int
    page: int
    page_size: int


class ApiMergeScreen(BaseModel):
    id: int
    title: str
    status: str
    version: int
    calls: int
    option_sources: int
    requirements: int


class ApiMergePlan(BaseModel):
    source: SpecificationListItem
    target: SpecificationListItem
    screens: list[ApiMergeScreen]
    manual_references: list[SpecificationListItem]
    fingerprint: str


class ApiMergeApply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: int = Field(gt=0)
    target_id: int = Field(gt=0)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: UUID


class RelatedDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    source_id: int = Field(gt=0)
    source: SpecificationUpdate
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=10000)
    assignee_id: int | None = Field(default=None, gt=0)
    group_ids: set[UUID] = Field(default_factory=set, max_length=40)
    kind: Literal["screen", "api"]
    event_id: UUID | None = None
    step_id: UUID | None = None
    field_id: UUID | None = None
    api: ApiSpecification | None = None
    transition: ScreenTransitionInput | None = None
    create_transition_event: bool = False

    @model_validator(mode="after")
    def check_target(self):
        if self.source.content.type != "screen":
            raise ValueError("作業中の画面を指定してください")
        if self.kind == "screen" and (
            self.api or self.event_id or self.step_id or self.field_id
        ):
            raise ValueError("画面追加では遷移を同時に作成します")
        if self.kind == "api" and (
            self.transition is not None
            or self.create_transition_event
            or bool(self.field_id) == bool(self.event_id and self.step_id)
        ):
            raise ValueError("APIを使う項目またはイベントと処理を指定してください")
        if self.create_transition_event and (
            self.transition is None or self.transition.event_id is None
        ):
            raise ValueError("新規イベントを紐付ける遷移を指定してください")
        return self


class RelatedDraftRead(BaseModel):
    source: SpecificationRead
    created: SpecificationListItem
