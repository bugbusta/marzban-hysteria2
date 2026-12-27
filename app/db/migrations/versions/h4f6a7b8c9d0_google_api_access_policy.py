"""Google API section + access policy (active-time timer, hour/day schedule)

Additive only: five NEW tables, no existing table or row is touched. Fully reversible.

Revision ID: h4f6a7b8c9d0
Revises: h3e5f6a7b8c9
Create Date: 2026-12-01 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'h4f6a7b8c9d0'
down_revision = 'h3e5f6a7b8c9'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    have = _tables()
    if "google_api_settings" not in have:
        op.create_table(
            "google_api_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("updated_by", sa.String(64), nullable=True),
        )
    if "google_api_mirror" not in have:
        op.create_table(
            "google_api_mirror",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(24), nullable=False),
            sa.Column("key", sa.String(128), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("kind", "key", name="uq_google_api_mirror_kind_key"),
        )
        op.create_index("ix_google_api_mirror_kind", "google_api_mirror", ["kind"])
        op.create_index("ix_google_api_mirror_user_id", "google_api_mirror", ["user_id"])
    if "user_access_policy" not in have:
        op.create_table(
            "user_access_policy",
            sa.Column("user_id", sa.Integer(), primary_key=True),
            sa.Column("user_created_at", sa.DateTime(), nullable=True),
            sa.Column("timer_limit_seconds", sa.Integer(), nullable=True),
            sa.Column("timer_reset", sa.String(8), nullable=True),
            sa.Column("timer_used_seconds", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("timer_seen_at", sa.DateTime(), nullable=True),
            sa.Column("timer_period", sa.String(16), nullable=True),
            sa.Column("schedule", sa.JSON(), nullable=True),
            sa.Column("auto_disabled_reason", sa.String(16), nullable=True),
            sa.Column("auto_disabled_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )
    if "group_access_policy" not in have:
        op.create_table(
            "group_access_policy",
            sa.Column("group_id", sa.Integer(), primary_key=True),
            sa.Column("timer_limit_seconds", sa.Integer(), nullable=True),
            sa.Column("timer_reset", sa.String(8), nullable=True),
            sa.Column("schedule", sa.JSON(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )
    if "access_events" not in have:
        op.create_table(
            "access_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("username", sa.String(34), nullable=True),
            sa.Column("type", sa.String(24), nullable=False),
            sa.Column("detail", sa.String(255), nullable=True),
            sa.Column("actor", sa.String(34), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_access_events_user_id", "access_events", ["user_id"])
        op.create_index("ix_access_events_created_at", "access_events", ["created_at"])


def downgrade() -> None:
    have = _tables()
    for name in ("access_events", "group_access_policy", "user_access_policy", "google_api_mirror", "google_api_settings"):
        if name in have:
            op.drop_table(name)
