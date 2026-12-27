"""device limit: users.device_limit, admins.device_limit, user_devices, device_events, device_limit_settings

Additive only: two nullable columns and three new tables; no existing row is touched. Fully reversible.

Revision ID: h2c3d4e5f6a7
Revises: h2b2c3d4e5f6
Create Date: 2026-11-22 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'h2c3d4e5f6a7'
down_revision = 'h2b2c3d4e5f6'
branch_labels = None
depends_on = None


def _cols(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "device_limit" not in _cols("users"):
        op.add_column("users", sa.Column("device_limit", sa.Integer(), nullable=True))
    if "device_limit" not in _cols("admins"):
        op.add_column("admins", sa.Column("device_limit", sa.Integer(), nullable=True))
    have = _tables()
    if "user_devices" not in have:
        op.create_table(
            "user_devices",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("device_hash", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=True),
            sa.Column("device_type", sa.String(16), nullable=True),
            sa.Column("platform", sa.String(64), nullable=True),
            sa.Column("os_version", sa.String(64), nullable=True),
            sa.Column("model", sa.String(128), nullable=True),
            sa.Column("client", sa.String(255), nullable=True),
            sa.Column("first_seen", sa.DateTime(), nullable=False),
            sa.Column("last_seen", sa.DateTime(), nullable=False),
            sa.Column("last_ip", sa.String(45), nullable=True),
            sa.Column("blocked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("source", sa.String(16), nullable=False, server_default="subscription"),
            sa.UniqueConstraint("user_id", "device_hash", name="uq_user_devices_user_hash"),
        )
        op.create_index("ix_user_devices_user_id", "user_devices", ["user_id"])
        op.create_index("ix_user_devices_last_seen", "user_devices", ["last_seen"])
    if "device_events" not in have:
        op.create_table(
            "device_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("username", sa.String(34), nullable=True),
            sa.Column("device_id", sa.Integer(), nullable=True),
            sa.Column("type", sa.String(24), nullable=False),
            sa.Column("actor", sa.String(34), nullable=True),
            sa.Column("ip", sa.String(45), nullable=True),
            sa.Column("detail", sa.String(255), nullable=True),
        )
        op.create_index("ix_device_events_created_at", "device_events", ["created_at"])
        op.create_index("ix_device_events_user_id", "device_events", ["user_id"])
        op.create_index("ix_device_events_type", "device_events", ["type"])
    if "device_limit_settings" not in have:
        op.create_table(
            "device_limit_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("secret", sa.String(128), nullable=True),
            sa.Column("gateway_keys", sa.JSON(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    have = _tables()
    for t in ("device_limit_settings", "device_events", "user_devices"):
        if t in have:
            op.drop_table(t)
    for table in ("admins", "users"):
        if "device_limit" in _cols(table):
            with op.batch_alter_table(table) as batch:
                batch.drop_column("device_limit")
