"""user groups + panel settings: users.group_id, user_groups, panel_settings

Additive only (one nullable column, two new tables); no existing row is touched. Fully reversible.

Revision ID: h2d4e5f6a7b8
Revises: h2c3d4e5f6a7
Create Date: 2026-11-26 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'h2d4e5f6a7b8'
down_revision = 'h2c3d4e5f6a7'
branch_labels = None
depends_on = None


def _cols(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    have = _tables()
    if "user_groups" not in have:
        op.create_table(
            "user_groups",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("description", sa.String(255), nullable=True),
            sa.Column("device_limit", sa.Integer(), nullable=True),
            sa.Column("protocols", sa.JSON(), nullable=True),
            sa.Column("branding", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("name", name="uq_user_groups_name"),
        )
        op.create_index("ix_user_groups_name", "user_groups", ["name"])
    if "panel_settings" not in have:
        op.create_table(
            "panel_settings",
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column("value", sa.JSON(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )
    if "group_id" not in _cols("users"):
        op.add_column("users", sa.Column("group_id", sa.Integer(), nullable=True))
        op.create_index("ix_users_group_id", "users", ["group_id"])


def downgrade() -> None:
    if "group_id" in _cols("users"):
        op.drop_index("ix_users_group_id", table_name="users")
        with op.batch_alter_table("users") as b:
            b.drop_column("group_id")
    for t in ("panel_settings", "user_groups"):
        if t in _tables():
            op.drop_table(t)
