"""Q&Aに移行元の未決事項IDを持たせる（未決事項統合の段階2、OI-002）。

データの移行はこのmigrationでは行わない。利用者の了承を得てから
``scripts/migrate_open_issues_to_qa.py`` で試行・本移行・ロールバックする。
"""

import sqlalchemy as sa

from alembic import op
from app.models.comments import db_comment

revision = "d4e8f1a2b3c5"
down_revision = "c7d1e4a9b25f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "qa_items",
        sa.Column(
            "legacy_open_issue_id",
            sa.Integer(),
            sa.ForeignKey(
                "requirement_open_issues.id",
                name="fk_qa_items_legacy_open_issue_id",
            ),
            nullable=True,
            comment=db_comment(
                "移行元の未決事項ID",
                "未決事項から移行したQ&Aだけが持つ。移行済みの未決事項は読み取り専用",
            ),
        ),
    )
    op.create_index(
        "uq_qa_items_legacy_open_issue_id",
        "qa_items",
        ["legacy_open_issue_id"],
        unique=True,
        postgresql_where=sa.text("legacy_open_issue_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_qa_items_legacy_open_issue_id", table_name="qa_items")
    op.drop_column("qa_items", "legacy_open_issue_id")
