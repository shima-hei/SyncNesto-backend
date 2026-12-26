"""担当者などに選ばれた利用者が、案件の参加者かを確認する。"""

from collections.abc import Iterable

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import BadRequestError
from app.repositories.project import ProjectMemberRepository


def ensure_project_users(
    db: Session,
    project_id: int,
    data: BaseModel,
    fields: Iterable[str],
    *,
    current: object | None = None,
) -> None:
    """案件外の利用者を新しく選び、氏名やメールを表示させる入力を拒否する。

    画面は変更のない項目も送り返すため、保存済みの値はそのまま受け付ける。
    案件を離れた人が担当のまま残っていても、ほかの項目を編集できる。
    """
    selected = {
        user_id
        for field in fields
        if field in data.model_fields_set
        and (user_id := getattr(data, field)) is not None
        and (current is None or getattr(current, field) != user_id)
    }
    members = ProjectMemberRepository()
    if any(
        not members.is_active_member_user(db, project_id=project_id, user_id=user_id)
        for user_id in selected
    ):
        raise BadRequestError(error_messages.PROJECT_USER_INVALID)
