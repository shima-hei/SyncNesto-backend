"""design_workspace の読み取りクエリ。"""

from sqlalchemy import func, or_, select

from app.models.design_workspace import (
    DesignMembership,
    DesignPlacement,
    ScreenEdgePlacement,
)
from app.models.specification import (
    Specification,
)


def memberships(db, project_id, ids):
    return db.execute(
        select(
            DesignMembership.specification_id,
            DesignMembership.group_id,
        )
        .where(
            DesignMembership.project_id == project_id,
            DesignMembership.specification_id.in_(ids),
        )
        .order_by(DesignMembership.group_id)
    )


def count_rows(db, requested):
    return db.scalar(
        requested.with_only_columns(func.count(), maintain_column_froms=True)
    )


def placements(db, project_id, ids, view_key):
    return db.scalars(
        select(DesignPlacement).where(
            DesignPlacement.project_id == project_id,
            DesignPlacement.specification_id.in_(ids),
            DesignPlacement.view_key == view_key,
        )
    )


def routes(db, project_id, view_key, ids):
    return db.scalars(
        select(ScreenEdgePlacement).where(
            ScreenEdgePlacement.project_id == project_id,
            ScreenEdgePlacement.view_key == view_key,
            ScreenEdgePlacement.source_id.in_(ids),
        )
    )


def page(db, requested, page, page_size):
    return db.execute(
        requested.order_by(Specification.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )


def neighbours(db, projection, primary_ids, outgoing, inbound, limit):
    return db.execute(
        projection.where(
            Specification.id.not_in(primary_ids),
            or_(Specification.id.in_(outgoing), *inbound),
        )
        .order_by(Specification.id)
        .limit(limit + 1)
    )
