"""Q&Aのコメントと本文に画像を付けられるようにする。"""

import sqlalchemy as sa

from alembic import op

revision = "c4d8f1a6e932"
down_revision = "a9c4e2d7b518"
branch_labels = None
depends_on = None

TABLE = "comment_images"
OWNERS = {
    "task_comment_id": "task",
    "requirement_comment_id": "requirement",
    "specification_comment_id": "specification",
    "test_comment_id": "test_design",
}
BODY_KINDS = (
    "body_task",
    "body_requirement",
    "body_specification",
    "body_test_design",
    "body_document",
)


def replace_checks(owners: dict[str, str], body_kinds: tuple[str, ...]) -> None:
    """所属と用途の組み合わせの制約を、列の構成に合わせて作り直す。"""
    kinds = ", ".join(f"'{kind}'" for kind in (*owners.values(), *body_kinds))
    for name, condition in (
        (
            "ck_comment_images_one_owner",
            " + ".join(
                f"(CASE WHEN {column} IS NULL THEN 0 ELSE 1 END)" for column in owners
            )
            + " <= 1",
        ),
        (
            "ck_comment_images_owner_kind",
            f"kind IN ({kinds})"
            + "".join(
                f" AND ({column} IS NULL OR kind = '{kind}')"
                for column, kind in owners.items()
            ),
        ),
    ):
        op.drop_constraint(name, TABLE, type_="check")
        op.create_check_constraint(name, TABLE, condition)


def upgrade() -> None:
    """既存の画像の所属と用途は変えない。"""
    op.add_column(
        TABLE,
        sa.Column(
            "qa_comment_id",
            sa.Integer(),
            sa.ForeignKey(
                "qa_comments.id",
                name="fk_comment_images_qa_comment_id",
                ondelete="CASCADE",
            ),
            comment="Q&Aコメント",
        ),
    )
    op.create_index("ix_comment_images_qa_comment_id", TABLE, ["qa_comment_id"])
    replace_checks({**OWNERS, "qa_comment_id": "qa"}, (*BODY_KINDS, "body_qa"))


def downgrade() -> None:
    """Q&Aの画像が残っている場合は制約で止め、データを失わない。"""
    replace_checks(OWNERS, BODY_KINDS)
    op.drop_index("ix_comment_images_qa_comment_id", table_name=TABLE)
    op.drop_column(TABLE, "qa_comment_id")
