"""公開MCPの作業管理・要件設計リンク。業務入力は通常APIの検証を共有する。"""

from typing import Annotated, Literal

from pydantic import AliasChoices, BeforeValidator, Field, PositiveInt, StrictBool

from app.schemas import qa, todo
from app.schemas.mcp_tools import PageInput, ToolInput, WriteInput


def _explicit_confirmation(value: object) -> bool:
    """数値の1や文字列を削除の同意として扱わない。"""
    if value is not True:
        raise ValueError("削除には利用者の明示確認が必要です")
    return True


Confirmation = Annotated[Literal[True], BeforeValidator(_explicit_confirmation)]


class TodoListInput(PageInput):
    state: todo.TodoState = "all"
    assignee_id: PositiveInt | None = None
    q: str | None = Field(default=None, min_length=1, max_length=100)


class TodoGet(ToolInput):
    todo_id: PositiveInt


class TodoCreate(WriteInput):
    data: todo.TodoCreate


class TodoWrite(WriteInput):
    todo_id: PositiveInt


class TodoUpdate(TodoWrite):
    data: todo.TodoUpdate


class TodoComplete(TodoWrite):
    version: PositiveInt
    is_done: StrictBool


class TodoPromote(TodoWrite):
    data: todo.TodoPromote


class TodoDelete(TodoWrite):
    version: PositiveInt
    confirmed: Confirmation = Field(
        description="対象のIDと件名を提示し削除の明示確認を得た場合のみtrue"
    )


class QaListInput(PageInput):
    q: str | None = Field(default=None, min_length=1, max_length=100)
    status: qa.QaStatus | None = None
    visibility: qa.QaVisibility | None = None
    answerer_id: PositiveInt | None = None
    asker_id: PositiveInt | None = None
    sort: qa.QaSort = "-updated_at"


class QaGet(ToolInput):
    qa_id: PositiveInt


class QaPage(PageInput):
    qa_id: PositiveInt


class QaCreate(WriteInput):
    data: qa.QaItemCreate
    customer_confirmed: StrictBool = False


class QaWrite(WriteInput):
    qa_id: PositiveInt
    customer_confirmed: StrictBool = Field(
        default=False,
        description="顧客公開の対象と操作を提示し、利用者が確認した場合のみtrue",
    )


class QaUpdate(QaWrite):
    data: qa.QaItemUpdate


class QaDelete(QaWrite):
    version: PositiveInt
    confirmed: Confirmation = Field(
        description="対象のQAコードと件名を提示し削除の明示確認を得た場合のみtrue"
    )


class QaAnswer(QaWrite):
    data: qa.QaAnswer


class QaAccept(QaWrite):
    data: qa.QaAccept


class QaReturn(QaWrite):
    data: qa.QaReturn


class QaWithdraw(QaWrite):
    data: qa.QaWithdraw


class QaReopen(QaWrite):
    data: qa.QaReopen


class QaComment(QaWrite):
    version: PositiveInt
    data: qa.QaCommentCreate


class QaAddLink(QaWrite):
    version: PositiveInt
    data: qa.QaLinkCreate


# ホストが接続選択に使う link_id を公開入力から外す。旧クライアントの入力と
# 再送判定用の model_dump は従来の link_id を維持する。
_RELATION_ID = AliasChoices("relation_id", "link_id")


class QaRemoveLink(QaWrite):
    version: PositiveInt
    link_id: PositiveInt = Field(
        validation_alias=_RELATION_ID,
        description="list_qa_links が返した対象の関連ID（id）",
    )


class DesignRequirement(WriteInput):
    design_id: PositiveInt
    version: PositiveInt = Field(description="設計の現在版")
    requirement_id: PositiveInt


class UnlinkRequirement(DesignRequirement):
    link_id: PositiveInt = Field(
        validation_alias=_RELATION_ID,
        description="get_design_links が返した対象要件への関連ID（id）",
    )
