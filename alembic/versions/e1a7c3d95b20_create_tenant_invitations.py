"""組織への追加を、本人の承諾を待つ招待にする。"""

import sqlalchemy as sa

from alembic import op

revision = "e1a7c3d95b20"
down_revision = "d7e2b9c4f051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """招待のテーブルを追加する。既存の所属は変更しない。"""
    op.create_table(
        "tenant_invitations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False
        ),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("role_id", sa.Integer(), sa.ForeignKey("roles.id"), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("department", sa.String(255)),
        sa.Column("position", sa.String(255)),
        sa.Column(
            "invited_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("delivery_state", sa.String(20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("responded_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('pending','accepted','declined','canceled')",
            name="ck_tenant_invitation_status",
        ),
        comment="組織への招待: 本人の承諾を待つ組織への招待",
    )
    op.create_index("ix_tenant_invitations_email", "tenant_invitations", ["email"])
    op.create_index(
        "uq_tenant_invitation_pending",
        "tenant_invitations",
        ["tenant_id", "email"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    """未承諾の招待は破棄する。承諾済みの所属は残す。"""
    op.drop_table("tenant_invitations")
