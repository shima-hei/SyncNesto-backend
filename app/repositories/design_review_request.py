"""設計のレビュー・承認依頼と、対象ごとの承認結果の永続化。"""

from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.orm import Session, aliased

from app.models.design_review_request import (
    DesignReviewRequest,
    DesignReviewRequestTarget,
)
from app.models.user import User


class DesignReviewRequestRepository:
    """commitはせず、呼び出し元のトランザクションに参加する。"""

    @staticmethod
    def _pending_approvals(project_id: int, specification_id: int):
        batch, item = DesignReviewRequest, DesignReviewRequestTarget
        return (
            select(batch)
            .join(
                item,
                (item.project_id == batch.project_id) & (item.request_id == batch.id),
            )
            .where(
                batch.project_id == project_id,
                batch.kind == "approval",
                batch.status == "pending",
                item.specification_id == specification_id,
                item.approved_at.is_(None),
            )
        )

    def pending_approval(
        self, db: Session, project_id: int, specification_id: int
    ) -> DesignReviewRequest | None:
        """依頼後に設計の版が進んでいても、閉じていない承認依頼を返す。"""
        return db.scalar(self._pending_approvals(project_id, specification_id))

    def lock_pending_approval(
        self, db: Session, project_id: int, specification_id: int
    ) -> DesignReviewRequest | None:
        """依頼への判断と同じく、設計より先に依頼の行をロックする。"""
        return db.scalar(
            self._pending_approvals(project_id, specification_id)
            .with_for_update(of=DesignReviewRequest)
            .execution_options(populate_existing=True)
        )

    def target(
        self, db: Session, batch: DesignReviewRequest, specification_id: int
    ) -> DesignReviewRequestTarget:
        return db.get_one(
            DesignReviewRequestTarget, (batch.project_id, batch.id, specification_id)
        )

    def open_targets(
        self, db: Session, project_id: int, request_id: UUID
    ) -> list[DesignReviewRequestTarget]:
        """設計画面からの承認で済んだ対象を除き、判断が残る対象を返す。"""
        item = DesignReviewRequestTarget
        return list(
            db.scalars(
                select(item).where(
                    item.project_id == project_id,
                    item.request_id == request_id,
                    item.approved_at.is_(None),
                )
            ).all()
        )

    def has_open_targets(self, db: Session, batch: DesignReviewRequest) -> bool:
        item = DesignReviewRequestTarget
        return bool(
            db.scalar(
                select(
                    exists().where(
                        item.project_id == batch.project_id,
                        item.request_id == batch.id,
                        item.approved_at.is_(None),
                    )
                )
            )
        )

    def proxy_approval(
        self, db: Session, project_id: int, specification_id: int, version: int
    ):
        """指定した承認版が代理の記録なら、承認者・記録者の名前と理由を返す。"""
        batch, item = DesignReviewRequest, DesignReviewRequestTarget
        reviewer, recorder = aliased(User), aliased(User)
        return db.execute(
            select(
                reviewer.name.label("reviewer_name"),
                recorder.name.label("recorded_by_name"),
                item.proxy_reason.label("reason"),
                item.approved_at.label("recorded_at"),
            )
            .select_from(item)
            .join(
                batch,
                (batch.project_id == item.project_id) & (batch.id == item.request_id),
            )
            .join(reviewer, reviewer.id == batch.reviewer_id)
            .join(recorder, recorder.id == item.approved_by)
            .where(
                item.project_id == project_id,
                item.specification_id == specification_id,
                item.approved_version == version,
                item.proxy_reason.is_not(None),
            )
        ).first()
