"""画面一覧の表示項目と、複数行を同じ版照合で保存する契約。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.design_content import ScreenKind
from app.schemas.specification import (
    ImplementationFilter,
    ImplementationStatus,
    ScreenSpecification,
    SpecificationStatus,
)

ScreenListSort = Literal[
    "id",
    "title",
    "route",
    "screen_kind",
    "status",
    "implementation_status",
    "updated_at",
    "assignee",
]


class ScreenListQuery(BaseModel):
    q: str = Field(default="", max_length=200)
    group_id: UUID | None = None
    filter_group_id: UUID | None = None
    unclassified: bool = False
    screen_kind: ScreenKind | None = None
    status: SpecificationStatus | None = None
    implementation: ImplementationFilter | None = None
    assignee_id: int | None = Field(default=None, ge=0)
    sort: ScreenListSort = "id"
    direction: Literal["asc", "desc"] = "asc"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)


class ScreenListReference(BaseModel):
    id: int
    title: str
    code: str
    container_id: int | None = None
    provisional: bool | None = None
    method: str | None = None
    path: str | None = None


class ScreenListGroup(BaseModel):
    id: UUID
    name: str


class ScreenListMember(BaseModel):
    id: int
    name: str
    avatar_url: str | None = None


class ScreenListRow(BaseModel):
    id: int
    title: str
    route: str
    screen_kind: ScreenKind
    status: SpecificationStatus
    implementation_status: ImplementationStatus | None = None
    implemented_version: int | None = None
    change_count: int = 0
    version: int
    updated_at: datetime
    groups: list[ScreenListGroup]
    related_apis: list[ScreenListReference]
    related_requirements: list[ScreenListReference]
    related_requirements_available: bool = True
    assignee: ScreenListMember | None
    field_count: int = 0
    pending_count: int = 0


class ScreenListRead(BaseModel):
    items: list[ScreenListRow]
    total: int
    page: int
    page_size: int


class ScreenListDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    summary: str = Field(default="", max_length=10000)
    content: ScreenSpecification


class ScreenListEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: int | None = Field(default=None, gt=0)
    version: int | None = Field(default=None, gt=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    draft: ScreenListDraft | None = None
    route: str | None = Field(default=None, max_length=1000)
    screen_kind: ScreenKind | None = None
    assignee_id: int | None = Field(default=None, gt=0)
    group_ids: list[UUID] | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def validate_edit(self):
        if (self.id is None) != (self.version is None):
            raise ValueError("既存行の更新にはIDと版を指定してください")
        if self.draft is not None and (
            self.id is not None
            or self.route is not None
            or self.screen_kind is not None
        ):
            raise ValueError("画面仕様の一括入力は新規登録でのみ指定できます")
        if self.id is None and self.title is None:
            raise ValueError("新しい画面の名前を指定してください")
        return self


class ScreenListBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    edits: list[ScreenListEdit] = Field(min_length=1, max_length=100)
    new_group_name: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def distinct_rows(self):
        ids = [edit.id for edit in self.edits if edit.id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("同じ画面を重複して更新できません")
        if self.new_group_name is not None:
            self.new_group_name = self.new_group_name.strip()
            if not self.new_group_name or any(
                edit.id is None
                or edit.group_ids is None
                or len(set(edit.group_ids)) >= 40
                for edit in self.edits
            ):
                raise ValueError(
                    "新しいグループには既存の画面と保存する所属を指定してください"
                )
        return self


class ScreenListSaved(BaseModel):
    id: int
    version: int
    title: str


class ScreenListDuplicate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    source_version: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    route: str = Field(default="", max_length=1000)
    assignee_id: int | None = Field(default=None, gt=0)
    group_ids: list[UUID] = Field(default_factory=list, max_length=40)
    include_api: bool = True
    include_relations: bool = False
    include_transitions: bool = False


class ScreenListGroupCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    name: str = Field(min_length=1, max_length=200)
    parent_id: UUID | None = None


class ScreenListImportRow(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    route: str = Field(default="", max_length=1000)
    summary: str = Field(default="", max_length=10000)
    screen_kind: ScreenKind = "other"
    assignee_id: int | None = Field(default=None, gt=0)
    group_ids: list[UUID] = Field(default_factory=list, max_length=40)


class ScreenListImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    rows: list[ScreenListImportRow] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def require_bounded_input(self):
        data = self.model_dump_json(exclude_unset=True)
        if len(data.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("取り込めるデータは2 MiBまでです。")
        return self


class ScreenListImportResult(BaseModel):
    saved: list[ScreenListSaved] = Field(default_factory=list)
    matching_names: list[str] = Field(default_factory=list)
    matching_routes: list[str] = Field(default_factory=list)
