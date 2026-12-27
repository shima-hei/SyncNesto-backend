"""fixed_approval_history の読み取りクエリ。"""

from sqlalchemy import func, select

from app.models.requirement import RequirementApproval
from app.models.user import User


def count_native(db, native):
    return db.scalar(select(func.count()).select_from(native.subquery()))


def count_legacy(db, legacy):
    return db.scalar(select(func.count()).select_from(legacy.subquery()))


def count_archive(db, archive):
    return db.scalar(select(func.count()).select_from(archive.subquery()))


def visible_requests(db, fixed, shown):
    return db.scalars(select(fixed).where(fixed.id.in_(shown)))


def native_head(db, native, fixed, limit):
    return db.execute(
        native.with_only_columns(fixed.id, fixed.created_at)
        .order_by(fixed.created_at.desc(), fixed.id.desc())
        .limit(limit)
    )


def legacy_head(db, legacy, limit):
    return db.scalars(
        legacy.order_by(
            RequirementApproval.requested_at.desc(),
            RequirementApproval.id.desc(),
        ).limit(limit)
    )


def archive_head(db, archive, archive_model, requested_at, limit):
    return db.execute(
        archive.with_only_columns(
            archive_model.id,
            archive_model.legacy_approval_id,
            requested_at,
        )
        .order_by(requested_at.desc())
        .limit(limit)
    )


def actor_names(db, user_ids):
    return db.execute(
        select(User.id, User.name).where(
            User.id.in_(user_ids), User.deleted_at.is_(None)
        )
    )
