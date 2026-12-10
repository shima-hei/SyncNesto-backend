"""案件内カレンダーと日程策定に必要な前提。"""

from datetime import date, datetime

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.comments import db_comment


class ProjectCalendarEvent(Base):
    __tablename__ = "project_calendar_events"
    __table_args__ = (
        Index("ix_project_calendar_event_date", "project_id", "event_date"),
        {"comment": db_comment("案件カレンダー", "案件内で参照する予定と非稼働日")},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    event_date: Mapped[date]
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(160))
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectScheduleAssumption(Base):
    __tablename__ = "project_schedule_assumptions"
    __table_args__ = {
        "comment": db_comment(
            "日程の前提", "案件内で追跡する外部回答や仕様確定などの前提"
        ),
    }

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(240))
    needed_on: Mapped[date | None]
    contact: Mapped[str | None] = mapped_column(String(160))
    state: Mapped[str] = mapped_column(String(16))
    source_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL")
    )
    source_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("project_documents.id", ondelete="SET NULL")
    )
    source_requirement_id: Mapped[int | None] = mapped_column(
        ForeignKey("requirements.id", ondelete="SET NULL")
    )
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectScheduleAssumptionTask(Base):
    __tablename__ = "project_schedule_assumption_tasks"
    __table_args__ = {"comment": db_comment("前提の影響先", "既存Taskへの参照")}

    assumption_id: Mapped[int] = mapped_column(
        ForeignKey("project_schedule_assumptions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    task_id: Mapped[int] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True, index=True
    )
