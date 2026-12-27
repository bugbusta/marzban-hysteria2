"""users.sub_branding: per-user subscription look (Happ title / announcement / buttons), nullable JSON

Additive only; no existing row is touched. Fully reversible.

Revision ID: h3e5f6a7b8c9
Revises: h2d4e5f6a7b8
Create Date: 2026-12-01 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'h3e5f6a7b8c9'
down_revision = 'h2d4e5f6a7b8'
branch_labels = None
depends_on = None


def _cols(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "sub_branding" not in _cols("users"):
        op.add_column("users", sa.Column("sub_branding", sa.JSON(), nullable=True))


def downgrade() -> None:
    if "sub_branding" in _cols("users"):
        with op.batch_alter_table("users") as b:
            b.drop_column("sub_branding")
