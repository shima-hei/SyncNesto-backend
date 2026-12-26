"""Q&Aの分類（QA-010）。初期値は入れず、案件ごとに qa:manage が管理する。"""

from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import NotFoundError
from app.models.qa import QaCategory
from app.repositories.qa import QaRepository
from app.schemas.qa import (
    QaCategoryCreate,
    QaCategoryList,
    QaCategoryRead,
    QaCategoryUpdate,
)
from app.services.conflict import (
    raise_duplicate_after_rollback,
    raise_if_version_conflict,
)


class QaCategoryService:
    """分類を削除しても、既存のQ&Aは分類なしとして表示する。"""

    def __init__(self) -> None:
        self.repository = QaRepository()

    def list(self, db: Session, project_id: int) -> QaCategoryList:
        return QaCategoryList(
            items=[
                QaCategoryRead.model_validate(row)
                for row in self.repository.categories(db, project_id)
            ]
        )

    def create(
        self, db: Session, project_id: int, data: QaCategoryCreate, actor_id: int
    ) -> QaCategoryRead:
        category = QaCategory(
            project_id=project_id,
            name=data.name,
            sort_order=data.sort_order,
            created_by=actor_id,
            updated_by=actor_id,
        )
        db.add(category)
        self._flush(db)
        db.commit()
        return QaCategoryRead.model_validate(category)

    def update(
        self,
        db: Session,
        project_id: int,
        category_id: int,
        data: QaCategoryUpdate,
        actor_id: int,
    ) -> QaCategoryRead:
        category = self._get(db, project_id, category_id)
        raise_if_version_conflict(
            current_version=category.version,
            requested_version=data.version,
            current=QaCategoryRead.model_validate(category).model_dump(mode="json"),
        )
        for field in ("name", "sort_order"):
            value = getattr(data, field)
            if field in data.model_fields_set and value is not None:
                setattr(category, field, value)
        category.version += 1
        category.updated_by = actor_id
        self._flush(db)
        db.commit()
        return QaCategoryRead.model_validate(category)

    def delete(
        self,
        db: Session,
        project_id: int,
        category_id: int,
        version: int,
        actor_id: int,
    ) -> None:
        category = self._get(db, project_id, category_id)
        raise_if_version_conflict(
            current_version=category.version,
            requested_version=version,
            current=QaCategoryRead.model_validate(category).model_dump(mode="json"),
        )
        category.deleted_at = datetime.now(UTC)
        category.version += 1
        category.updated_by = actor_id
        db.commit()

    def _get(self, db: Session, project_id: int, category_id: int) -> QaCategory:
        category = self.repository.get_category(db, project_id, category_id, lock=True)
        if category is None:
            raise NotFoundError(error_messages.QA_CATEGORY_NOT_FOUND)
        return category

    def _flush(self, db: Session) -> None:
        try:
            db.flush()
        except IntegrityError as exc:
            raise_duplicate_after_rollback(
                db, error_messages.QA_CATEGORY_NAME_EXISTS, exc
            )
