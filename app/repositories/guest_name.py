"""ゲストが自分で決めた氏名に、ゲストであることと招待側の呼び名を添える。"""

from collections.abc import Mapping

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.artifact_publication_access import ProjectGuestParticipation
from app.models.project import Project
from app.models.tenant import TenantMember
from app.models.user import User


def guest_name(name: str, label: str | None) -> str:
    """氏名だけでは社員や別のゲストを名乗れるため、招待側の呼び名を並べる。"""
    return f"{name}（ゲスト：{label}）" if label else f"{name}（ゲスト）"


def mark_guest_names(
    db: Session,
    project_id: int,
    names: Mapping[int, str],
    *,
    show_label: bool = True,
) -> dict[int, str]:
    """案件の外部参加者だけに印を付ける。失効した参加者の過去の記録にも付ける。

    呼び名は招待した組織の内部の手掛かりなので、ゲストへの表示では付けない。
    """
    if not names:
        return {}
    part = ProjectGuestParticipation.__table__.c
    users, members, projects = (
        model.__table__.c for model in (User, TenantMember, Project)
    )
    latest = (
        select(part.user_id, part.display_label)
        .where(part.project_id == project_id, part.user_id.in_(names))
        .distinct(part.user_id)
        .order_by(part.user_id, part.generation.desc())
        .subquery()
    )
    belongs = (
        select(members.id)
        .join(Project.__table__, projects.tenant_id == members.tenant_id)
        .where(
            projects.id == project_id,
            members.user_id == users.id,
            members.status == "active",
        )
        .exists()
    )
    rows = db.execute(
        select(users.id, latest.c.display_label)
        .outerjoin(latest, latest.c.user_id == users.id)
        .where(
            users.id.in_(names),
            or_(users.user_type == "guest", latest.c.user_id.is_not(None) & ~belongs),
        )
    )
    marked = dict(names)
    for user_id, label in rows:
        marked[user_id] = guest_name(names[user_id], label if show_label else None)
    return marked
