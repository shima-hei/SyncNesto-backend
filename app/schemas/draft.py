"""下書き保存API schemaを定義するモジュール。"""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, PositiveInt, model_validator


class DraftFields(BaseModel):
    """保存対象と入力内容。"""

    resource_type: str
    resource_id: int | None = None
    project_id: int | None = None
    schema_version: int = 1
    content: dict


class DraftUpsert(DraftFields):
    """下書き作成・更新リクエストschema。"""

    version: int | None = None


class ConditionalDraftWrite(DraftFields):
    """初回作成時は両方null、更新時は取得した下書きのIDと版を必須とする。"""

    version: PositiveInt | None
    draft_id: PositiveInt | None

    @model_validator(mode="after")
    def validate_base(self) -> Self:
        if (self.draft_id is None) != (self.version is None):
            raise ValueError("下書きIDと版は両方指定するか、両方nullにしてください。")
        return self


class DraftRead(BaseModel):
    """下書き読み取りschema。"""

    id: int
    owner_user_id: int
    scope_key: str
    resource_type: str
    resource_id: int | None = None
    project_id: int | None = None
    schema_version: int
    content: dict
    version: int
    updated_at: datetime
    expires_at: datetime

    model_config = {"from_attributes": True}


class DraftListResponse(BaseModel):
    """下書き一覧レスポンスschema。"""

    items: list[DraftRead]
    total: int
