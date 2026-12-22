"""add_daily_schedule_recurrence

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-22 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'e5f6a7b8c9d0'
down_revision: Union[str, None] = 'd4e5f6a7b8c9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'daily_work_schedules',
        sa.Column('is_recurring', sa.Boolean(), nullable=False, server_default=sa.text('false')),
    )
    op.add_column(
        'daily_work_schedules',
        sa.Column('recurrence_end_date', sa.Date(), nullable=True),
    )
    op.add_column(
        'daily_work_schedules',
        sa.Column('recurrence_days_of_week', postgresql.ARRAY(sa.Integer()), nullable=True),
    )
    op.add_column(
        'daily_work_schedules',
        sa.Column('parent_schedule_id', postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        'fk_daily_work_schedules_parent_schedule_id',
        'daily_work_schedules',
        'daily_work_schedules',
        ['parent_schedule_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_index(
        op.f('ix_daily_work_schedules_is_recurring'),
        'daily_work_schedules',
        ['is_recurring'],
        unique=False,
    )
    op.create_index(
        op.f('ix_daily_work_schedules_parent_schedule_id'),
        'daily_work_schedules',
        ['parent_schedule_id'],
        unique=False,
    )
    op.create_index(
        'uq_daily_schedule_parent_date',
        'daily_work_schedules',
        ['parent_schedule_id', 'work_date'],
        unique=True,
        postgresql_where=sa.text('parent_schedule_id IS NOT NULL'),
    )


def downgrade() -> None:
    op.drop_index('uq_daily_schedule_parent_date', table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_parent_schedule_id'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_is_recurring'), table_name='daily_work_schedules')
    op.drop_constraint('fk_daily_work_schedules_parent_schedule_id', 'daily_work_schedules', type_='foreignkey')
    op.drop_column('daily_work_schedules', 'parent_schedule_id')
    op.drop_column('daily_work_schedules', 'recurrence_days_of_week')
    op.drop_column('daily_work_schedules', 'recurrence_end_date')
    op.drop_column('daily_work_schedules', 'is_recurring')
