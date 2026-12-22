"""
SQLAlchemy models for Pourakarmika (Sanitation Worker) recurring work schedules
and date-specific attendance overrides.
"""

import uuid
from datetime import datetime, date, timezone
from typing import Optional, TYPE_CHECKING, List
from sqlalchemy import (
    String,
    Integer,
    Boolean,
    DateTime,
    Date,
    ForeignKey,
    CheckConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.enums import DailyScheduleStatus

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.ward import Ward
    from app.models.route import CollectionRoute
    from app.models.vehicle import Vehicle
    from app.models.attendance import MusterPoint


def utc_now() -> datetime:
    """Returns current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class WorkerSchedule(Base):
    """
    Recurring weekly work schedule for sanitation workers.
    Enforces shift windows, check-in windows, assigned ward, and optional collection route.
    """
    __tablename__ = "worker_schedules"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )
    worker_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    ward_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wards.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    route_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collection_routes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Days of week: stored as JSON array of ISO weekday integers [1..7] (1=Monday, 6=Saturday, 7=Sunday)
    days_of_week: Mapped[List[int]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: [1, 2, 3, 4, 5, 6],
    )
    shift_start_time: Mapped[str] = mapped_column(
        String(10),  # e.g. "07:00"
        nullable=False,
        default="07:00",
    )
    shift_end_time: Mapped[str] = mapped_column(
        String(10),  # e.g. "14:00"
        nullable=False,
        default="14:00",
    )
    check_in_start_time: Mapped[str] = mapped_column(
        String(10),  # e.g. "06:45"
        nullable=False,
        default="06:45",
    )
    check_in_end_time: Mapped[str] = mapped_column(
        String(10),  # e.g. "07:30"
        nullable=False,
        default="07:30",
    )
    check_out_start_time: Mapped[Optional[str]] = mapped_column(
        String(10),  # e.g. "13:45"
        nullable=True,
    )
    check_out_end_time: Mapped[Optional[str]] = mapped_column(
        String(10),  # e.g. "15:00"
        nullable=True,
    )
    grace_period_minutes: Mapped[int] = mapped_column(
        Integer,
        default=10,
        server_default=text("10"),
        nullable=False,
    )
    timezone: Mapped[str] = mapped_column(
        String(50),
        default="Asia/Kolkata",
        server_default=text("'Asia/Kolkata'"),
        nullable=False,
    )
    effective_from: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=date.today,
    )
    effective_to: Mapped[Optional[date]] = mapped_column(
        Date,
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    # Relationships
    worker: Mapped["User"] = relationship("User", foreign_keys=[worker_id])
    ward: Mapped["Ward"] = relationship("Ward", foreign_keys=[ward_id])
    route: Mapped[Optional["CollectionRoute"]] = relationship("CollectionRoute", foreign_keys=[route_id])
    creator: Mapped[Optional["User"]] = relationship("User", foreign_keys=[created_by])

    def __repr__(self) -> str:
        return f"<WorkerSchedule id={self.id} worker_id={self.worker_id} shift={self.shift_start_time}-{self.shift_end_time} active={self.is_active}>"


class ScheduleOverride(Base):
    """
    Date-specific schedule override (Day off, Holiday, Leave, Special shift).
    Takes precedence over recurring weekly schedule.
    """
    __tablename__ = "schedule_overrides"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )
    worker_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    override_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        index=True,
    )
    # Types: DAY_OFF, HOLIDAY, LEAVE, SPECIAL_SHIFT
    override_type: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )
    shift_start_time: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    shift_end_time: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    check_in_start_time: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    check_in_end_time: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    worker: Mapped["User"] = relationship("User", foreign_keys=[worker_id])
    creator: Mapped[Optional["User"]] = relationship("User", foreign_keys=[created_by])

    def __repr__(self) -> str:
        return f"<ScheduleOverride id={self.id} worker_id={self.worker_id} date={self.override_date} type={self.override_type}>"


class DailyWorkSchedule(Base):
    """
    Date-specific operational daily work schedule for a crew (driver, vehicle,
    route, muster station, and zero or more sanitation workers).
    """
    __tablename__ = "daily_work_schedules"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )
    ward_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wards.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    work_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        index=True,
    )
    shift_start_time: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )
    shift_end_time: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )
    is_overnight: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    is_recurring: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
        index=True,
    )
    recurrence_end_date: Mapped[Optional[date]] = mapped_column(
        Date,
        nullable=True,
    )
    recurrence_days_of_week: Mapped[Optional[List[int]]] = mapped_column(
        ARRAY(Integer),
        nullable=True,
    )
    parent_schedule_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("daily_work_schedules.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    driver_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    vehicle_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vehicles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    route_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collection_routes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    muster_point_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("muster_points.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default=DailyScheduleStatus.DRAFT.value,
        server_default=text("'DRAFT'"),
        nullable=False,
        index=True,
    )
    notes: Mapped[Optional[str]] = mapped_column(
        String(500),
        nullable=True,
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    ward: Mapped["Ward"] = relationship("Ward", foreign_keys=[ward_id])
    driver: Mapped[Optional["User"]] = relationship("User", foreign_keys=[driver_id])
    vehicle: Mapped[Optional["Vehicle"]] = relationship("Vehicle", foreign_keys=[vehicle_id])
    route: Mapped[Optional["CollectionRoute"]] = relationship("CollectionRoute", foreign_keys=[route_id])
    muster_point: Mapped[Optional["MusterPoint"]] = relationship("MusterPoint", foreign_keys=[muster_point_id])
    creator: Mapped[Optional["User"]] = relationship("User", foreign_keys=[created_by])
    worker_assignments: Mapped[List["DailyScheduleWorker"]] = relationship(
        "DailyScheduleWorker",
        back_populates="daily_schedule",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'PUBLISHED', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED')",
            name="ck_daily_work_schedules_valid_status",
        ),
        Index(
            "uq_daily_schedule_parent_date",
            "parent_schedule_id",
            "work_date",
            unique=True,
            postgresql_where=text("parent_schedule_id IS NOT NULL"),
        ),
    )

    def __repr__(self) -> str:
        return f"<DailyWorkSchedule id={self.id} date={self.work_date} status={self.status}>"


class DailyScheduleWorker(Base):
    """
    Join table assigning sanitation workers to a DailyWorkSchedule.
    Enforces uniqueness per (daily_schedule_id, worker_id).
    """
    __tablename__ = "daily_schedule_workers"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )
    daily_schedule_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("daily_work_schedules.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    worker_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    daily_schedule: Mapped["DailyWorkSchedule"] = relationship(
        "DailyWorkSchedule",
        back_populates="worker_assignments",
    )
    worker: Mapped["User"] = relationship("User", foreign_keys=[worker_id])

    __table_args__ = (
        UniqueConstraint("daily_schedule_id", "worker_id", name="uq_daily_schedule_worker"),
    )

    def __repr__(self) -> str:
        return f"<DailyScheduleWorker schedule_id={self.daily_schedule_id} worker_id={self.worker_id}>"
