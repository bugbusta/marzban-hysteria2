"""performance indexes for the background jobs (review / usage recording / user list)

Adds plain, non-unique indexes only (no data is touched, safe to run on a live database):
users.status, users.expire, users.admin_id, users.online_at. Idempotent: an index that already exists is skipped.

Revision ID: h2b2c3d4e5f6
Revises: h2a1b3c4d5e6
Create Date: 2026-11-20 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'h2b2c3d4e5f6'
down_revision = 'h2a1b3c4d5e6'
branch_labels = None
depends_on = None

INDEXES = {
    "ix_users_status": ["status"],
    "ix_users_expire": ["expire"],
    "ix_users_admin_id": ["admin_id"],
    "ix_users_online_at": ["online_at"],
}


def _existing():
    insp = sa.inspect(op.get_bind())
    return {i["name"] for i in insp.get_indexes("users")}


def upgrade() -> None:
    have = _existing()
    for name, cols in INDEXES.items():
        if name not in have:
            op.create_index(name, "users", cols, unique=False)


def downgrade() -> None:
    have = _existing()
    for name in INDEXES:
        if name in have:
            op.drop_index(name, table_name="users")
