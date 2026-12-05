"""案件共通の利用者区分を既存コレクションに追加する。"""

from alembic import op

revision = "a51de37f80c2"
down_revision = "b5a297def431"
branch_labels = None
depends_on = None

_KINDS = "'group', 'api_set', 'db_model'"


def _replace_constraint(kinds: str) -> None:
    op.drop_constraint(
        "ck_design_collections_kind", "design_collections", type_="check"
    )
    op.create_check_constraint(
        "ck_design_collections_kind", "design_collections", f"kind IN ({kinds})"
    )


def upgrade() -> None:
    _replace_constraint(f"{_KINDS}, 'screen_audience'")


def downgrade() -> None:
    # Restoring the prior constraint fails transactionally if shared roles already exist.
    _replace_constraint(_KINDS)
