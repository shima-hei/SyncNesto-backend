"""画面遷移図の指摘と対象版。"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.comment_image import CommentImageCreateFields, CommentImageReadFields


class ScreenDiagramCommentCreate(CommentImageCreateFields):
    diagram_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    parent_id: int | None = Field(default=None, ge=1)
    body: str = Field(min_length=1, max_length=5000)


class ScreenDiagramCommentRead(CommentImageReadFields):
    model_config = ConfigDict(from_attributes=True)

    id: int
    parent_id: int | None
    diagram_revision: str
    author_id: int
    author_name: str = "メンバー"
    author_avatar_url: str | None = None
    body: str
    is_resolved: bool
    version: int
    created_at: datetime


class ScreenDiagramReviewRead(BaseModel):
    diagram_revision: str
    comments: list[ScreenDiagramCommentRead]
    total: int
