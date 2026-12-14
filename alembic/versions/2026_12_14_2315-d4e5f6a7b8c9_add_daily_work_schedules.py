"""add_daily_work_schedules

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-14 23:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd4e5f6a7b8c9'
down_revision: Union[str, None] = 'c3d4e5f6a7b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'daily_work_schedules',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('ward_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('wards.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('work_date', sa.Date(), nullable=False),
        sa.Column('shift_start_time', sa.String(length=10), nullable=False),
        sa.Column('shift_end_time', sa.String(length=10), nullable=False),
        sa.Column('is_overnight', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('driver_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('vehicle_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('vehicles.id', ondelete='SET NULL'), nullable=True),
        sa.Column('route_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('collection_routes.id', ondelete='SET NULL'), nullable=True),
        sa.Column('muster_point_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('muster_points.id', ondelete='SET NULL'), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False, server_default=sa.text("'DRAFT'")),
        sa.Column('notes', sa.String(length=500), nullable=True),
        sa.Column('created_by', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'PUBLISHED', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED')",
            name='ck_daily_work_schedules_valid_status',
        ),
    )
    op.create_index(op.f('ix_daily_work_schedules_ward_id'), 'daily_work_schedules', ['ward_id'], unique=False)
    op.create_index(op.f('ix_daily_work_schedules_work_date'), 'daily_work_schedules', ['work_date'], unique=False)
    op.create_index(op.f('ix_daily_work_schedules_driver_id'), 'daily_work_schedules', ['driver_id'], unique=False)
    op.create_index(op.f('ix_daily_work_schedules_vehicle_id'), 'daily_work_schedules', ['vehicle_id'], unique=False)
    op.create_index(op.f('ix_daily_work_schedules_route_id'), 'daily_work_schedules', ['route_id'], unique=False)
    op.create_index(op.f('ix_daily_work_schedules_muster_point_id'), 'daily_work_schedules', ['muster_point_id'], unique=False)
    op.create_index(op.f('ix_daily_work_schedules_status'), 'daily_work_schedules', ['status'], unique=False)

    op.create_table(
        'daily_schedule_workers',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('daily_schedule_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('daily_work_schedules.id', ondelete='CASCADE'), nullable=False),
        sa.Column('worker_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('daily_schedule_id', 'worker_id', name='uq_daily_schedule_worker'),
    )
    op.create_index(op.f('ix_daily_schedule_workers_daily_schedule_id'), 'daily_schedule_workers', ['daily_schedule_id'], unique=False)
    op.create_index(op.f('ix_daily_schedule_workers_worker_id'), 'daily_schedule_workers', ['worker_id'], unique=False)

    op.add_column(
        'attendance_records',
        sa.Column('daily_schedule_id', postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        'fk_attendance_records_daily_schedule_id',
        'attendance_records',
        'daily_work_schedules',
        ['daily_schedule_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_index(op.f('ix_attendance_records_daily_schedule_id'), 'attendance_records', ['daily_schedule_id'], unique=False)
    op.create_unique_constraint(
        'uq_attendance_worker_daily_schedule',
        'attendance_records',
        ['worker_id', 'daily_schedule_id'],
    )


def downgrade() -> None:
    op.drop_constraint('uq_attendance_worker_daily_schedule', 'attendance_records', type_='unique')
    op.drop_index(op.f('ix_attendance_records_daily_schedule_id'), table_name='attendance_records')
    op.drop_constraint('fk_attendance_records_daily_schedule_id', 'attendance_records', type_='foreignkey')
    op.drop_column('attendance_records', 'daily_schedule_id')

    op.drop_index(op.f('ix_daily_schedule_workers_worker_id'), table_name='daily_schedule_workers')
    op.drop_index(op.f('ix_daily_schedule_workers_daily_schedule_id'), table_name='daily_schedule_workers')
    op.drop_table('daily_schedule_workers')

    op.drop_index(op.f('ix_daily_work_schedules_status'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_muster_point_id'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_route_id'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_vehicle_id'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_driver_id'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_work_date'), table_name='daily_work_schedules')
    op.drop_index(op.f('ix_daily_work_schedules_ward_id'), table_name='daily_work_schedules')
    op.drop_table('daily_work_schedules')
