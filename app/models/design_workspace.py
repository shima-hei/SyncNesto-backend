"""案件の機能グループ・設計セット・図上の表示位置。"""

from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DesignCollection(Base):
    """グループ、API仕様セット、DBモデル、設計上の利用者区分。"""

    __tablename__ = "design_collections"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "id", name="uq_design_collections_project_id_id"
        ),
        ForeignKeyConstraint(
            ["project_id", "parent_id"],
            ["design_collections.project_id", "design_collections.id"],
            name="fk_design_collections_parent_project",
        ),
        CheckConstraint(
            "kind IN ('group', 'api_set', 'db_model', 'screen_audience')",
            name="ck_design_collections_kind",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    kind: Mapped[str] = mapped_column(String(20))
    parent_id: Mapped[UUID | None]
    name: Mapped[str] = mapped_column(String(200))
    configuration: Mapped[dict] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(default=1)


class DesignMembership(Base):
    """設計対象と機能グループの多対多所属。"""

    __tablename__ = "design_memberships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "group_id"],
            ["design_collections.project_id", "design_collections.id"],
            name="fk_design_memberships_group_project",
        ),
        ForeignKeyConstraint(
            ["project_id", "specification_id"],
            ["specifications.project_id", "specifications.id"],
            name="fk_design_memberships_specification_project",
            ondelete="CASCADE",
        ),
    )

    project_id: Mapped[int] = mapped_column(primary_key=True)
    specification_id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[UUID] = mapped_column(primary_key=True)


class DesignPlacement(Base):
    """同一設計の配置は図ごとに保持する。"""

    __tablename__ = "design_placements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "specification_id"],
            ["specifications.project_id", "specifications.id"],
            name="fk_design_placements_specification_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "group_id"],
            ["design_collections.project_id", "design_collections.id"],
            name="fk_design_placements_group_project",
        ),
        CheckConstraint("x >= 0 AND y >= 0", name="ck_design_placements_coordinates"),
    )

    project_id: Mapped[int] = mapped_column(primary_key=True)
    specification_id: Mapped[int] = mapped_column(primary_key=True)
    view_key: Mapped[str] = mapped_column(String(36), primary_key=True)
    group_id: Mapped[UUID | None]
    x: Mapped[int]
    y: Mapped[int]
    hidden: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(default=1)


class ScreenEdgePlacement(Base):
    """画面遷移の共有経路を図のスコープごとに保持する。"""

    __tablename__ = "screen_edge_placements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "source_id"],
            ["specifications.project_id", "specifications.id"],
            name="fk_screen_edge_placements_source",
            ondelete="CASCADE",
        ),
    )

    project_id: Mapped[int] = mapped_column(primary_key=True)
    view_key: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[int] = mapped_column(primary_key=True)
    transition_id: Mapped[UUID] = mapped_column(primary_key=True)
    route: Mapped[dict | None] = mapped_column(JSONB)
    version: Mapped[int]


class DesignImpactDecision(Base):
    """設計版ごとに影響確認の結果を保持する。"""

    __tablename__ = "design_impact_decisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "specification_id"],
            ["specifications.project_id", "specifications.id"],
            name="fk_design_impact_specification_project",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('confirmed', 'needs_action')", name="ck_design_impact_status"
        ),
    )
    project_id: Mapped[int] = mapped_column(primary_key=True)
    specification_id: Mapped[int] = mapped_column(primary_key=True)
    source_version: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(20))


class WireframePartRevision(Base):
    """共通部品の本文は版を追加する操作でのみ変更する。"""

    __tablename__ = "wireframe_part_revisions"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_wireframe_part_revision_version"),
    )

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    part_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    content: Mapped[dict] = mapped_column(JSONB)


class ScreenListEditReceipt(Base):
    """貼り付けを再送しても新規画面を重複登録しない。"""

    __tablename__ = "screen_list_edit_receipts"

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[list[dict]] = mapped_column(JSONB)
