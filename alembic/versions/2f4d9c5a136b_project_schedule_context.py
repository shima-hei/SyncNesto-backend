"""案件カレンダーと日程の前提を追加する。"""

import sqlalchemy as sa

from alembic import op

revision = "2f4d9c5a136b"
down_revision = "7d85a4c319be"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_calendar_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        comment="案件内で参照する予定と非稼働日",
    )
    op.create_index(
        "ix_project_calendar_event_date",
        "project_calendar_events",
        ["project_id", "event_date"],
    )
    op.create_table(
        "project_schedule_assumptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("needed_on", sa.Date()),
        sa.Column("contact", sa.String(160)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column(
            "source_task_id",
            sa.Integer(),
            sa.ForeignKey("tasks.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "source_document_id",
            sa.Integer(),
            sa.ForeignKey("project_documents.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "source_requirement_id",
            sa.Integer(),
            sa.ForeignKey("requirements.id", ondelete="SET NULL"),
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        comment="案件内で追跡する外部回答や仕様確定などの前提",
    )
    op.create_table(
        "project_schedule_assumption_tasks",
        sa.Column(
            "assumption_id",
            sa.Integer(),
            sa.ForeignKey("project_schedule_assumptions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "task_id",
            sa.Integer(),
            sa.ForeignKey("tasks.id", ondelete="CASCADE"),
            primary_key=True,
            index=True,
        ),
        comment="既存Taskへの参照",
    )


def downgrade() -> None:
    db = op.get_bind()
    db.execute(
        sa.text(
            "LOCK TABLE project_calendar_events, project_schedule_assumptions, "
            "project_schedule_assumption_tasks IN ACCESS EXCLUSIVE MODE"
        )
    )
    if db.scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM project_calendar_events) "
            "OR EXISTS(SELECT 1 FROM project_schedule_assumptions)"
        )
    ):
        raise RuntimeError(
            "案件カレンダーまたは前提に記録があるため、追加テーブルを削除できません"
        )
    op.drop_table("project_schedule_assumption_tasks")
    op.drop_table("project_schedule_assumptions")
    op.drop_table("project_calendar_events")
