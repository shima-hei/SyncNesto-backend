"""デモ専用の容量予約と期限管理。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    DemoLimitError,
    InvalidTokenError,
    TokenExpiredError,
)
from app.models.demo import DemoUpload
from app.repositories.demo import DemoRepository


class DemoUploadService:
    """デモ環境専用の容量予約。"""

    def __init__(self) -> None:
        self.repository = DemoRepository()

    def reserve_upload(
        self,
        db: Session,
        key: str,
        byte_size: int,
        expires_at: datetime,
        upload_id: UUID | None = None,
    ) -> None:
        """URL発行やS3書込より先に、容量・件数と終了時刻をDBへ確定する。"""
        demo_id = db.info.get("demo_id")
        if demo_id is None:
            return
        demo = self.repository.lock(db, demo_id)
        if (
            demo is None
            or demo.status != "active"
            or demo.expires_at <= datetime.now(UTC)
        ):
            raise TokenExpiredError()
        count, size = db.execute(
            select(
                func.count(), func.coalesce(func.sum(DemoUpload.byte_size), 0)
            ).where(DemoUpload.demo_id == demo_id)
        ).one()
        existing = db.scalar(select(DemoUpload).where(DemoUpload.key == key))
        reservation = db.info.get("demo_upload_reservation")
        if existing is None and reservation is not None:
            existing = db.get(DemoUpload, reservation)
            if existing is None or existing.demo_id != demo_id:
                raise InvalidTokenError()
            existing.key = key
            db.info.pop("demo_upload_reservation", None)
        if existing is None:
            if (
                byte_size > 5 * 1024 * 1024
                or count >= 10
                or size + byte_size > 20 * 1024 * 1024
            ):
                raise DemoLimitError()
            db.add(
                DemoUpload(
                    id=upload_id or uuid4(),
                    demo_id=demo_id,
                    key=key,
                    byte_size=byte_size,
                    expires_at=expires_at,
                )
            )
        else:
            if size - existing.byte_size + byte_size > 20 * 1024 * 1024:
                raise DemoLimitError()
            existing.byte_size = byte_size
            existing.expires_at = max(existing.expires_at, expires_at)
        db.commit()
