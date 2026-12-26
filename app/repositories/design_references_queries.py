"""design_references の読み取りクエリ。"""

from sqlalchemy import select, tuple_

from app.models.design_workspace import DesignCollection
from app.models.specification import Specification


def configuration(db, project_id, identifier, kind):
    return db.scalar(
        select(DesignCollection.configuration).where(
            DesignCollection.project_id == project_id,
            DesignCollection.id == identifier,
            DesignCollection.kind == kind,
        )
    )


def audiences(db, project_id, audiences):
    return db.scalars(
        select(DesignCollection.id).where(
            DesignCollection.project_id == project_id,
            DesignCollection.kind == "screen_audience",
            DesignCollection.id.in_(audiences),
        )
    )


def target_contents(db, project_id, ids):
    return db.execute(
        select(Specification.id, Specification.kind, Specification.content).where(
            Specification.project_id == project_id,
            Specification.id.in_(ids),
            Specification.deleted_at.is_(None),
        )
    )


def lock_api_targets(db, project_id, used_api_ids, source_id):
    return db.execute(
        select(Specification.id, Specification.content["superseded_by_id"].as_integer())
        .where(
            Specification.project_id == project_id,
            Specification.id.in_(used_api_ids - {source_id}),
            Specification.kind == "api",
            Specification.deleted_at.is_(None),
        )
        .order_by(Specification.id)
        .with_for_update(read=True, key_share=True)
    )


def layout_revisions(db, revision, project_id, references):
    return db.execute(
        select(
            Specification.id,
            revision.number,
            revision.snapshot["content"]["artboards"],
        )
        .join(revision, revision.specification_id == Specification.id)
        .where(
            Specification.project_id == project_id,
            Specification.kind == "screen",
            Specification.deleted_at.is_(None),
            tuple_(Specification.id, revision.number).in_(references.items()),
            revision.snapshot["content"]["screen_kind"].as_string() == "layout",
        )
    )
