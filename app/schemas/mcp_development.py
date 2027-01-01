"""開発用接続だけで利用する文書の操作。既存28入力とは分離する。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.document import DocumentCreate, DocumentLinkCreate, DocumentUpdate
from app.schemas.mcp_tools import PageInput, ToolInput, WriteInput
from app.schemas.project_objective import ObjectiveFields
from app.schemas.task import TaskCommentTextCreate, TaskCommentTextRead


class TaskCommentListInput(PageInput):
    """同じ作業のコメントを新しい順で上限付き取得する。"""

    task_id: int = Field(gt=0)
    page_size: int = Field(default=20, ge=1, le=50)


class DevelopmentTaskCommentCreate(TaskCommentTextCreate):
    """既存コメント入力に、開発用MCPだけの上限を設ける。"""

    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=8000)
    parent_comment_id: int | None = Field(default=None, gt=0)

    @field_validator("body")
    @classmethod
    def validate_body(cls, value: str) -> str:
        """メンション位置を変えず、空白だけの本文とDB非対応文字を拒否する。"""
        if not value.strip() or "\x00" in value:
            raise ValueError("コメント本文を入力してください")
        return value


class TaskCommentCreateInput(WriteInput):
    """作業本文を変更せず、一つのコメントを再送防止付きで追記する。"""

    task_id: int = Field(gt=0)
    data: DevelopmentTaskCommentCreate


class DevelopmentTaskCommentRead(TaskCommentTextRead):
    """旧APIの長い本文は切詰めの有無と原文長を明示する。"""

    body_length: int = Field(description="切詰め前の本文のUnicode code point数")
    body_truncated: bool = Field(description="本文が8000 code pointで切り詰められたか")
    mentions_truncated: bool = Field(
        description="返却本文に完全に含まれないUTF-16位置のメンションを除外したか"
    )


class TaskCommentPageRead(BaseModel):
    """本文未取得とページ件数0を混同しない。"""

    items: list[DevelopmentTaskCommentRead]
    total: int
    page: int
    page_size: int


class TaskCommentCreatedRead(BaseModel):
    """追記結果は本文を重複させず、安定IDと版を返す。"""

    id: int
    task_id: int
    parent_comment_id: int | None
    version: int
    is_resolved: bool
    created_by: int | None
    created_at: datetime


class ProjectDocumentListInput(PageInput):
    """本文を返さず、必要な文書だけを検索する。"""

    q: str | None = Field(default=None, max_length=200)


class ProjectDocumentGetInput(ToolInput):
    """一覧で取得した文書のIDを指定する。"""

    document_id: int = Field(gt=0)


class ProjectDocumentContentInput(ProjectDocumentGetInput):
    """本文を上限付きで取得する。offsetはUnicode code point単位。"""

    mode: Literal["outline", "text", "search"] = "outline"
    version: int | None = Field(default=None, ge=1)
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=2000, ge=1, le=8000)
    query: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_mode(self):
        """版をまたいだ分割読込と、無視される引数を拒否する。"""
        if (self.mode != "outline" or self.offset > 0) and self.version is None:
            raise ValueError("本文取得・検索には取得対象のversionを指定してください")
        if self.mode == "search":
            if self.query is None or "length" in self.model_fields_set:
                raise ValueError("検索文字列を指定し、lengthは指定しないでください")
        elif self.query is not None:
            raise ValueError("queryはsearchでのみ指定できます")
        if self.mode == "outline" and "length" in self.model_fields_set:
            raise ValueError("見出し索引ではlengthを指定しないでください")
        return self


class DocumentTextEdit(BaseModel):
    """取得した原文への一つの編集。範囲は元の版に対して指定する。"""

    model_config = ConfigDict(extra="forbid")
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    expected_text: str = Field(max_length=8000)
    replacement: str = Field(max_length=8000)

    @model_validator(mode="after")
    def validate_range(self):
        """空範囲は挿入、非空範囲は期待する原文の長さと一致させる。"""
        if self.end < self.start or self.end - self.start != len(self.expected_text):
            raise ValueError("範囲と期待する原文の文字数が一致しません")
        return self


class ProjectDocumentPatchInput(WriteInput):
    """本文の必要部分だけを送信する。既存の版・履歴・再送防止を維持する。"""

    document_id: int = Field(gt=0)
    version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    edits: list[DocumentTextEdit] = Field(default_factory=list, max_length=20)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value):
        if value is not None and not value.strip():
            raise ValueError("タイトルを入力してください")
        return value.strip() if value is not None else value

    @model_validator(mode="after")
    def validate_patch(self):
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("タイトルは省略か文字列で指定してください")
        if not self.edits and self.title is None:
            raise ValueError("更新する箇所を指定してください")
        if sum(len(e.expected_text) + len(e.replacement) for e in self.edits) > 16000:
            raise ValueError("部分更新の文字数上限を超えています")
        return self


class ProjectDocumentCreateInput(WriteInput):
    """一般文書を作成し、テスト設計とは区別する。"""

    data: DocumentCreate


class ProjectDocumentUpdateInput(WriteInput):
    """現在のversionと本文全体で文書を更新する。"""

    document_id: int = Field(gt=0)
    data: DocumentUpdate


class ProjectDocumentLinkInput(WriteInput):
    """文書を同じProjectの要件・作業・テスト設計へ関連付ける。"""

    document_id: int = Field(gt=0)
    data: DocumentLinkCreate


class DevelopmentObjectiveUpdate(ObjectiveFields):
    """省略は維持、明示nullは解除。purposeや承認状態は受け付けない。"""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_change(self) -> "DevelopmentObjectiveUpdate":
        """空の変更を誤って更新扱いにしない。"""
        if not self.model_fields_set:
            raise ValueError("更新する目標項目を指定してください")
        return self


class RequirementObjectivesInput(WriteInput):
    """要件定義書の専用3項目だけを、版を確認して更新する。"""

    document_id: int = Field(gt=0)
    version: int = Field(ge=1)
    data: DevelopmentObjectiveUpdate


class DevelopmentRequirementUpdate(BaseModel):
    """本文と優先度だけを扱う。状態・承認・担当・所属は受け付けない。"""

    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=100_000)
    rationale: str | None = Field(default=None, max_length=100_000)
    acceptance_criteria: str | None = Field(default=None, max_length=100_000)
    priority: Literal["must", "should", "could", "won't"] | None = None

    @model_validator(mode="after")
    def validate_change(self) -> "DevelopmentRequirementUpdate":
        """空の変更と、必須項目の解除を拒否する。"""
        require_text_change(self, ("title", "priority"))
        return self


class RequirementUpdateInput(WriteInput):
    """取得した版を照合し、指定した要件の項目だけを更新する。"""

    requirement_id: int = Field(gt=0)
    version: int = Field(ge=1)
    data: DevelopmentRequirementUpdate
    reason: str | None = Field(default=None, max_length=2000)


class DevelopmentSectionUpdate(BaseModel):
    """章の題名と本文だけを扱う。状態・種別・並び順は受け付けない。"""

    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=255)
    content: str | None = Field(default=None, max_length=100_000)

    @model_validator(mode="after")
    def validate_change(self) -> "DevelopmentSectionUpdate":
        """空の変更と、題名の解除を拒否する。"""
        require_text_change(self, ("title",))
        return self


class RequirementSectionUpdateInput(WriteInput):
    """取得した版を照合し、指定した章の項目だけを更新する。"""

    section_id: int = Field(gt=0)
    version: int = Field(ge=1)
    data: DevelopmentSectionUpdate


def require_text_change(data: BaseModel, required: tuple[str, ...]) -> None:
    """省略は維持。必須項目のnull・空白とDB非対応文字を保存前に拒否する。"""
    if not data.model_fields_set:
        raise ValueError("更新する項目を指定してください")
    for name in data.model_fields_set:
        value = getattr(data, name)
        if name in required and (value is None or not value.strip()):
            raise ValueError(f"{name}は空にできません")
        if value is not None and "\x00" in value:
            raise ValueError("使用できない文字が含まれています")
