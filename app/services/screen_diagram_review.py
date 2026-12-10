"""画面遷移図を案件の指摘対象として扱う。"""

from hashlib import sha256

from sqlalchemy import String, cast, func, literal, select, union_all
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError, NotFoundError, VersionConflictError
from app.models.design_workspace import DesignCollection
from app.models.specification import Specification, SpecificationComment
from app.models.user import User
from app.presenters.user import build_comment_author_avatar_url
from app.schemas.screen_diagram_review import (
    ScreenDiagramCommentCreate,
    ScreenDiagramCommentRead,
    ScreenDiagramReviewRead,
)
from app.schemas.specification import SpecificationCommentUpdate
from app.services.comment_image import bind_comment_images
from app.services.conflict import raise_if_version_conflict
from app.services.design_workspace import lock_project
from app.services.storage import StorageService


def revision(db: Session, project_id: int) -> str:
    """図の業務仕様を、元の画面版と分類版から識別する。"""
    sources = union_all(
        select(
            literal("screen").label("kind"),
            cast(Specification.id, String).label("id"),
            Specification.version,
        ).where(
            Specification.project_id == project_id,
            Specification.kind == "screen",
            Specification.deleted_at.is_(None),
        ),
        select(
            literal("group"),
            cast(DesignCollection.id, String),
            DesignCollection.version,
        ).where(
            DesignCollection.project_id == project_id, DesignCollection.kind == "group"
        ),
    ).subquery()
    value = sha256(f"screen-diagram:{project_id}\n".encode())
    for kind, identifier, version in db.execute(
        select(sources).order_by(sources.c.kind, sources.c.id)
    ):
        value.update(f"{kind}:{identifier}:{version}\n".encode())
    return value.hexdigest()


def _query(project_id: int):
    return select(SpecificationComment).where(
        SpecificationComment.diagram_project_id == project_id
    )


def _count(db: Session, project_id: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(SpecificationComment)
            .where(SpecificationComment.diagram_project_id == project_id)
        )
        or 0
    )


def listing(
    db: Session, project_id: int, page: int, page_size: int
) -> ScreenDiagramReviewRead:
    rows = db.scalars(
        _query(project_id)
        .order_by(SpecificationComment.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    authors = {
        user.id: user
        for user in db.scalars(
            select(User).where(User.id.in_({row.author_id for row in rows}))
        )
    }
    storage = StorageService().for_session(db)
    return ScreenDiagramReviewRead(
        diagram_revision=revision(db, project_id),
        total=_count(db, project_id),
        comments=[
            ScreenDiagramCommentRead.model_validate(row).model_copy(
                update={
                    "author_name": authors[row.author_id].name
                    if row.author_id in authors
                    else "メンバー",
                    "author_avatar_url": build_comment_author_avatar_url(
                        authors.get(row.author_id), storage
                    ),
                }
            )
            for row in rows
        ],
    )


def post(
    db: Session,
    project_id: int,
    data: ScreenDiagramCommentCreate,
    actor: User,
    *,
    commit: bool = True,
) -> ScreenDiagramCommentRead:
    lock_project(db, project_id)
    current = revision(db, project_id)
    if data.parent_id is not None:
        parent = db.scalar(
            _query(project_id).where(SpecificationComment.id == data.parent_id)
        )
        if parent is None or parent.parent_id is not None:
            raise NotFoundError()
        current = parent.diagram_revision
    if current != data.diagram_revision:
        raise VersionConflictError(current={"diagram_revision": current})
    if not data.body.strip():
        raise BadRequestError("指摘の本文を入力してください")
    if _count(db, project_id) >= 500:
        raise BadRequestError("図への指摘は返信を含め500件まで登録できます")
    row = SpecificationComment(
        diagram_project_id=project_id,
        diagram_revision=current,
        parent_id=data.parent_id,
        author_id=actor.id,
        field_path="diagram",
        field_snapshot="画面遷移図",
        field_digest=current,
        body=data.body.strip(),
        is_resolved=data.parent_id is not None,
    )
    db.add(row)
    db.flush()
    bind_comment_images(
        db,
        project_id=project_id,
        kind="specification",
        images=row.images,
        actor_id=actor.id,
        image_ids=data.image_ids,
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return ScreenDiagramCommentRead.model_validate(row)


def resolve(
    db: Session,
    project_id: int,
    comment_id: int,
    data: SpecificationCommentUpdate,
    *,
    commit: bool = True,
) -> ScreenDiagramCommentRead:
    row = db.scalar(
        _query(project_id)
        .where(SpecificationComment.id == comment_id)
        .with_for_update()
    )
    if row is None or row.parent_id is not None:
        raise NotFoundError()
    raise_if_version_conflict(
        current_version=row.version,
        requested_version=data.version,
        current=ScreenDiagramCommentRead.model_validate(row).model_dump(mode="json"),
    )
    row.version += 1
    row.is_resolved = data.is_resolved
    if commit:
        db.commit()
    else:
        db.flush()
    return ScreenDiagramCommentRead.model_validate(row)
