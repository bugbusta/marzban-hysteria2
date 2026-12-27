"""hysteria2 support: settings table + 'Hysteria2' proxy type

Revision ID: h2a1b3c4d5e6
Revises: 2b231de97dc3
Create Date: 2026-11-06 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'h2a1b3c4d5e6'
down_revision = '2b231de97dc3'
branch_labels = None
depends_on = None

enum_name = "proxytypes"
temp_enum_name = f"temp_{enum_name}"
old_values = ("VMess", "VLESS", "Trojan", "Shadowsocks")
new_values = (*old_values, "Hysteria2")
old_type = sa.Enum(*old_values, name=enum_name)
new_type = sa.Enum(*new_values, name=enum_name)
temp_type = sa.Enum(*new_values, name=temp_enum_name)
temp_down_type = sa.Enum(*old_values, name=temp_enum_name)


def _alter(table, column, from_type, to_type, using_enum):
    with op.batch_alter_table(table) as batch_op:
        batch_op.alter_column(
            column,
            existing_type=from_type,
            type_=to_type,
            existing_nullable=False,
            postgresql_using=f"{column}::text::{using_enum}",
        )


def upgrade() -> None:
    op.create_table(
        'hysteria2_settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('state', sa.JSON(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'hysteria2_user_stats',
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('upload', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('download', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('last_activity', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id'),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        temp_type.create(bind, checkfirst=False)
        _alter("proxies", "type", old_type, temp_type, temp_enum_name)
        old_type.drop(bind, checkfirst=False)
        new_type.create(bind, checkfirst=False)
        _alter("proxies", "type", temp_type, new_type, enum_name)
        temp_type.drop(bind, checkfirst=False)
    else:
        # MySQL: ENUM is altered in place. SQLite: batch mode rebuilds the table
        # (existing rows, including user credentials, are copied unchanged).
        with op.batch_alter_table("proxies") as batch_op:
            batch_op.alter_column(
                "type",
                existing_type=old_type,
                type_=new_type,
                existing_nullable=False,
            )


def downgrade() -> None:
    bind = op.get_bind()
    # Hysteria2 proxies cannot exist in the old enum: drop them first.
    op.execute("DELETE FROM proxies WHERE type = 'Hysteria2'")
    if bind.dialect.name == "postgresql":
        temp_down_type.create(bind, checkfirst=False)
        _alter("proxies", "type", new_type, temp_down_type, temp_enum_name)
        new_type.drop(bind, checkfirst=False)
        old_type.create(bind, checkfirst=False)
        _alter("proxies", "type", temp_down_type, old_type, enum_name)
        temp_down_type.drop(bind, checkfirst=False)
    else:
        with op.batch_alter_table("proxies") as batch_op:
            batch_op.alter_column(
                "type",
                existing_type=new_type,
                type_=old_type,
                existing_nullable=False,
            )
    op.drop_table('hysteria2_user_stats')
    op.drop_table('hysteria2_settings')
