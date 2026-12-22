"""
Business logic for Daily Workforce Scheduling, conflict detection, lifecycle
transitions, resource availability, and attendance schedule resolution.
"""

import uuid
from datetime import date, datetime, time, timedelta
from typing import Iterable, List, Optional, Sequence, Tuple

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.attendance import AttendanceRecord, MusterPoint
from app.models.enums import DailyScheduleStatus, UserRole, UserStatus
from app.models.route import CollectionRoute
from app.models.schedule import DailyScheduleWorker, DailyWorkSchedule
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.ward import UserWardAssignment, Ward
from app.schemas.daily_schedule import (
    DailyScheduleAvailabilityResponse,
    DailyScheduleCreateRequest,
    DailyScheduleRecurringUpdateRequest,
    DailyScheduleRecurringUpdateResponse,
    DailyScheduleResponse,
    DailyScheduleUpdateRequest,
    DailyScheduleWorkerSummary,
    MusterPointOptionItem,
    ResourceAvailabilityItem,
    RouteOptionItem,
    VehicleAvailabilityItem,
)
from app.services.schedule_service import KOLKATA_TZ, format_12hr, get_kolkata_now, get_kolkata_today, parse_time_minutes
from app.models.schedule import utc_now

CHECK_IN_WINDOW_MINUTES = 30
MAX_RECURRENCE_MATERIALIZATION_DAYS = 14


ACTIVE_SCHEDULE_STATUSES = (
    DailyScheduleStatus.DRAFT.value,
    DailyScheduleStatus.PUBLISHED.value,
    DailyScheduleStatus.IN_PROGRESS.value,
    DailyScheduleStatus.COMPLETED.value,
)

ATTENDANCE_ELIGIBLE_STATUSES = (
    DailyScheduleStatus.PUBLISHED.value,
    DailyScheduleStatus.IN_PROGRESS.value,
)

EDITABLE_STATUSES = (
    DailyScheduleStatus.DRAFT.value,
    DailyScheduleStatus.PUBLISHED.value,
)


def validate_shift_times(shift_start_time: str, shift_end_time: str) -> Tuple[int, int, bool]:
    """
    Validates 'HH:MM' 24-hour times and returns (start_minutes, end_minutes, is_overnight).
    """
    try:
        sh, sm = (int(p) for p in shift_start_time.strip().split(":"))
        eh, em = (int(p) for p in shift_end_time.strip().split(":"))
    except (ValueError, AttributeError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Shift times must be in HH:MM 24-hour format.",
        )

    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Shift hours must be 00-23 and minutes must be 00-59.",
        )

    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min == end_min:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Shift start time and end time cannot be identical.",
        )

    is_overnight = end_min < start_min
    return start_min, end_min, is_overnight


def get_shift_interval_datetimes(
    work_date: date,
    shift_start_time: str,
    shift_end_time: str,
) -> Tuple[datetime, datetime]:
    """Returns timezone-aware [start_dt, end_dt) in Asia/Kolkata."""
    sh, sm = (int(p) for p in shift_start_time.strip().split(":"))
    eh, em = (int(p) for p in shift_end_time.strip().split(":"))
    start_dt = datetime.combine(work_date, time(sh, sm), tzinfo=KOLKATA_TZ)
    end_date = work_date + timedelta(days=1) if (eh * 60 + em) < (sh * 60 + sm) else work_date
    end_dt = datetime.combine(end_date, time(eh, em), tzinfo=KOLKATA_TZ)
    return start_dt, end_dt


def intervals_overlap(
    a_start: datetime,
    a_end: datetime,
    b_start: datetime,
    b_end: datetime,
) -> bool:
    return a_start < b_end and b_start < a_end


def validate_recurrence(
    is_recurring: bool,
    work_date: date,
    recurrence_end_date: Optional[date],
    recurrence_days_of_week: Optional[List[int]],
) -> Tuple[Optional[date], Optional[List[int]]]:
    """Validates bounded recurrence settings for a daily shift template."""
    if not is_recurring:
        return None, None
    if recurrence_end_date is not None and recurrence_end_date < work_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="recurrence_end_date cannot be earlier than work_date.",
        )
    cleaned_days: Optional[List[int]] = None
    if recurrence_days_of_week:
        unique_days = sorted(set(int(d) for d in recurrence_days_of_week))
        if any(d < 1 or d > 7 for d in unique_days):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="recurrence_days_of_week values must be ISO weekdays between 1 (Mon) and 7 (Sun).",
            )
        cleaned_days = unique_days
    return recurrence_end_date, cleaned_days


def evaluate_daily_check_in_window(
    schedule: DailyWorkSchedule,
    now_kolkata: Optional[datetime] = None,
) -> Tuple[str, str, datetime, datetime]:
    """
    Evaluates the strict half-open check-in window in Asia/Kolkata:
      start_dt <= now_ist < start_dt + 30 minutes
    Returns (window_state, message, window_open_dt, window_close_dt)
    where window_state is 'NOT_OPEN' | 'OPEN' | 'EXPIRED'.
    """
    now_ist = now_kolkata or get_kolkata_now()
    start_dt, _end_dt = get_shift_interval_datetimes(
        schedule.work_date, schedule.shift_start_time, schedule.shift_end_time
    )
    close_dt = start_dt + timedelta(minutes=CHECK_IN_WINDOW_MINUTES)
    open_str = format_12hr(start_dt.strftime("%H:%M"))
    close_str = format_12hr(close_dt.strftime("%H:%M"))

    if now_ist < start_dt:
        return (
            "NOT_OPEN",
            f"Check-in has not opened yet. Permitted window is {open_str}–{close_str} IST.",
            start_dt,
            close_dt,
        )
    if start_dt <= now_ist < close_dt:
        return (
            "OPEN",
            f"Check-in window is open until {close_str} IST.",
            start_dt,
            close_dt,
        )
    return (
        "EXPIRED",
        f"The 30-minute check-in window ended at {close_str} IST. Late arrival requires supervisor exception review.",
        start_dt,
        close_dt,
    )


async def reconcile_expired_schedules(
    db: AsyncSession,
    now_kolkata: Optional[datetime] = None,
    ward_ids: Optional[Sequence[uuid.UUID]] = None,
    user_id: Optional[uuid.UUID] = None,
) -> int:
    """
    Transitions IN_PROGRESS daily schedules whose scheduled end time has passed in IST
    to COMPLETED without creating or modifying any AttendanceRecord.
    """
    now_ist = now_kolkata or get_kolkata_now()
    stmt = select(DailyWorkSchedule).where(
        DailyWorkSchedule.status == DailyScheduleStatus.IN_PROGRESS.value
    )
    if ward_ids is not None:
        if not ward_ids:
            return 0
        stmt = stmt.where(DailyWorkSchedule.ward_id.in_(list(ward_ids)))
    if user_id is not None:
        worker_subq = select(DailyScheduleWorker.daily_schedule_id).where(
            DailyScheduleWorker.worker_id == user_id
        )
        stmt = stmt.where(
            or_(
                DailyWorkSchedule.driver_id == user_id,
                DailyWorkSchedule.id.in_(worker_subq),
            )
        )

    res = await db.execute(stmt)
    in_progress = list(res.scalars().all())
    reconciled_count = 0
    now_utc = utc_now()
    for sched in in_progress:
        _, end_dt = get_shift_interval_datetimes(
            sched.work_date, sched.shift_start_time, sched.shift_end_time
        )
        if now_ist >= end_dt:
            sched.status = DailyScheduleStatus.COMPLETED.value
            sched.completed_at = sched.completed_at or now_utc
            reconciled_count += 1

    if reconciled_count > 0:
        await db.commit()
    return reconciled_count


async def ensure_recurring_occurrences(
    db: AsyncSession,
    target_dates: Sequence[date],
    ward_ids: Optional[Sequence[uuid.UUID]] = None,
    user_id: Optional[uuid.UUID] = None,
) -> int:
    """
    Bounded on-demand materialization of recurring daily shift templates for
    `target_dates` (capped at MAX_RECURRENCE_MATERIALIZATION_DAYS).
    Never overwrites existing occurrences and guards against duplicates with
    the partial unique index (parent_schedule_id, work_date).
    """
    unique_dates = sorted(set(target_dates))[:MAX_RECURRENCE_MATERIALIZATION_DAYS]
    if not unique_dates:
        return 0

    max_date = unique_dates[-1]
    stmt = (
        select(DailyWorkSchedule)
        .options(selectinload(DailyWorkSchedule.worker_assignments))
        .where(
            DailyWorkSchedule.is_recurring.is_(True),
            DailyWorkSchedule.status != DailyScheduleStatus.CANCELLED.value,
            DailyWorkSchedule.work_date < max_date,
        )
    )
    if ward_ids is not None:
        if not ward_ids:
            return 0
        stmt = stmt.where(DailyWorkSchedule.ward_id.in_(list(ward_ids)))
    if user_id is not None:
        worker_subq = select(DailyScheduleWorker.daily_schedule_id).where(
            DailyScheduleWorker.worker_id == user_id
        )
        stmt = stmt.where(
            or_(
                DailyWorkSchedule.driver_id == user_id,
                DailyWorkSchedule.id.in_(worker_subq),
            )
        )

    res = await db.execute(stmt)
    templates = list(res.scalars().unique().all())
    if not templates:
        return 0

    template_ids = [t.id for t in templates]
    existing_res = await db.execute(
        select(DailyWorkSchedule.parent_schedule_id, DailyWorkSchedule.work_date).where(
            DailyWorkSchedule.parent_schedule_id.in_(template_ids),
            DailyWorkSchedule.work_date.in_(unique_dates),
        )
    )
    existing_pairs = {(row[0], row[1]) for row in existing_res.all()}

    created_count = 0
    for tmpl in templates:
        allowed_days = tmpl.recurrence_days_of_week or [1, 2, 3, 4, 5, 6, 7]
        worker_ids = [wa.worker_id for wa in tmpl.worker_assignments]
        # Future occurrences generated from an active/completed template always start as PUBLISHED
        gen_status = (
            DailyScheduleStatus.DRAFT.value
            if tmpl.status == DailyScheduleStatus.DRAFT.value
            else DailyScheduleStatus.PUBLISHED.value
        )
        for d in unique_dates:
            if d <= tmpl.work_date:
                continue
            if tmpl.recurrence_end_date is not None and d > tmpl.recurrence_end_date:
                continue
            if d.isoweekday() not in allowed_days:
                continue
            if (tmpl.id, d) in existing_pairs:
                continue

            try:
                await _check_schedule_conflicts_locked(
                    db=db,
                    work_date=d,
                    shift_start_time=tmpl.shift_start_time,
                    shift_end_time=tmpl.shift_end_time,
                    driver_id=tmpl.driver_id,
                    vehicle_id=tmpl.vehicle_id,
                    worker_ids=worker_ids,
                )
            except HTTPException:
                # Skip conflicting date without failing the listing/resolution request
                continue

            try:
                async with db.begin_nested():
                    occ = DailyWorkSchedule(
                        ward_id=tmpl.ward_id,
                        work_date=d,
                        shift_start_time=tmpl.shift_start_time,
                        shift_end_time=tmpl.shift_end_time,
                        is_overnight=tmpl.is_overnight,
                        is_recurring=False,
                        recurrence_end_date=None,
                        recurrence_days_of_week=None,
                        parent_schedule_id=tmpl.id,
                        driver_id=tmpl.driver_id,
                        vehicle_id=tmpl.vehicle_id,
                        route_id=tmpl.route_id,
                        muster_point_id=tmpl.muster_point_id,
                        status=gen_status,
                        notes=tmpl.notes,
                        created_by=tmpl.created_by,
                        published_at=utc_now() if gen_status == DailyScheduleStatus.PUBLISHED.value else None,
                    )
                    db.add(occ)
                    await db.flush()
                    for wid in worker_ids:
                        db.add(
                            DailyScheduleWorker(
                                daily_schedule_id=occ.id,
                                worker_id=wid,
                            )
                        )
                    await db.flush()
                existing_pairs.add((tmpl.id, d))
                created_count += 1
            except IntegrityError:
                continue

    if created_count > 0:
        await db.commit()
    return created_count


def _dedupe_uuids(items: Iterable[uuid.UUID]) -> List[uuid.UUID]:
    seen = set()
    result: List[uuid.UUID] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


async def _validate_user_ward_and_role(
    db: AsyncSession,
    user_id: uuid.UUID,
    expected_role: UserRole,
    ward_id: uuid.UUID,
    label: str,
) -> User:
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalars().first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{label} '{user_id}' was not found.",
        )
    if user.status != UserStatus.ACTIVE.value:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{label} '{user.full_name or user.email}' is not ACTIVE.",
        )
    if user.role != expected_role.value:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"User '{user.full_name or user.email}' has role '{user.role}', expected '{expected_role.value}'.",
        )

    ward_res = await db.execute(
        select(UserWardAssignment.ward_id).where(
            UserWardAssignment.user_id == user_id,
            UserWardAssignment.revoked_at.is_(None),
        )
    )
    assigned_wards = list(ward_res.scalars().all())
    if assigned_wards and ward_id not in assigned_wards:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{label} '{user.full_name or user.email}' is not assigned to the selected ward.",
        )
    return user


async def _validate_schedule_resources(
    db: AsyncSession,
    ward_id: uuid.UUID,
    driver_id: Optional[uuid.UUID],
    vehicle_id: Optional[uuid.UUID],
    route_id: Optional[uuid.UUID],
    muster_point_id: Optional[uuid.UUID],
    worker_ids: Sequence[uuid.UUID],
) -> None:
    ward_res = await db.execute(select(Ward).where(Ward.id == ward_id))
    if ward_res.scalars().first() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ward '{ward_id}' was not found.",
        )

    if driver_id is not None:
        await _validate_user_ward_and_role(
            db, driver_id, UserRole.DRIVER, ward_id, "Driver"
        )

    for wid in worker_ids:
        await _validate_user_ward_and_role(
            db, wid, UserRole.SANITATION_WORKER, ward_id, "Sanitation worker"
        )

    if vehicle_id is not None:
        v_res = await db.execute(select(Vehicle).where(Vehicle.id == vehicle_id))
        vehicle = v_res.scalars().first()
        if vehicle is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Vehicle '{vehicle_id}' was not found.",
            )
        if vehicle.assigned_ward_id is not None and vehicle.assigned_ward_id != ward_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Vehicle '{vehicle.registration_number}' belongs to a different ward.",
            )

    if route_id is not None:
        r_res = await db.execute(select(CollectionRoute).where(CollectionRoute.id == route_id))
        route = r_res.scalars().first()
        if route is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Collection route '{route_id}' was not found.",
            )
        if route.ward_id != ward_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Route '{route.name}' belongs to a different ward.",
            )
        if not route.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Route '{route.name}' is inactive.",
            )

    if muster_point_id is not None:
        m_res = await db.execute(select(MusterPoint).where(MusterPoint.id == muster_point_id))
        muster = m_res.scalars().first()
        if muster is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Muster station '{muster_point_id}' was not found.",
            )
        if muster.ward_id != ward_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Muster station '{muster.name}' belongs to a different ward.",
            )
        if not muster.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Muster station '{muster.name}' is inactive.",
            )


async def _check_schedule_conflicts_locked(
    db: AsyncSession,
    work_date: date,
    shift_start_time: str,
    shift_end_time: str,
    driver_id: Optional[uuid.UUID],
    vehicle_id: Optional[uuid.UUID],
    worker_ids: Sequence[uuid.UUID],
    exclude_schedule_id: Optional[uuid.UUID] = None,
) -> None:
    """
    Acquires row-level locks on candidate non-cancelled schedules in
    [work_date - 1, work_date + 1] and rejects overlapping driver, vehicle, or
    sanitation worker assignments with HTTP 409 Conflict.
    """
    if driver_id is None and vehicle_id is None and not worker_ids:
        return

    new_start, new_end = get_shift_interval_datetimes(
        work_date, shift_start_time, shift_end_time
    )
    min_date = work_date - timedelta(days=1)
    max_date = work_date + timedelta(days=1)

    resource_filters = []
    if driver_id is not None:
        resource_filters.append(DailyWorkSchedule.driver_id == driver_id)
    if vehicle_id is not None:
        resource_filters.append(DailyWorkSchedule.vehicle_id == vehicle_id)
    if worker_ids:
        worker_subq = select(DailyScheduleWorker.daily_schedule_id).where(
            DailyScheduleWorker.worker_id.in_(list(worker_ids))
        )
        resource_filters.append(DailyWorkSchedule.id.in_(worker_subq))

    stmt = (
        select(DailyWorkSchedule)
        .where(
            DailyWorkSchedule.work_date >= min_date,
            DailyWorkSchedule.work_date <= max_date,
            DailyWorkSchedule.status != DailyScheduleStatus.CANCELLED.value,
            or_(*resource_filters),
        )
        .with_for_update()
    )
    if exclude_schedule_id is not None:
        stmt = stmt.where(DailyWorkSchedule.id != exclude_schedule_id)

    res = await db.execute(stmt)
    candidates = list(res.scalars().all())
    if not candidates:
        return

    overlapping = []
    for cand in candidates:
        c_start, c_end = get_shift_interval_datetimes(
            cand.work_date, cand.shift_start_time, cand.shift_end_time
        )
        if intervals_overlap(new_start, new_end, c_start, c_end):
            overlapping.append(cand)

    if not overlapping:
        return

    overlap_ids = [s.id for s in overlapping]
    for cand in overlapping:
        if driver_id is not None and cand.driver_id == driver_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Driver is already assigned to an overlapping schedule "
                    f"({cand.work_date} {cand.shift_start_time}-{cand.shift_end_time})."
                ),
            )
        if vehicle_id is not None and cand.vehicle_id == vehicle_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Vehicle is already assigned to an overlapping schedule "
                    f"({cand.work_date} {cand.shift_start_time}-{cand.shift_end_time})."
                ),
            )

    if worker_ids:
        w_res = await db.execute(
            select(DailyScheduleWorker.worker_id, DailyWorkSchedule.work_date, DailyWorkSchedule.shift_start_time, DailyWorkSchedule.shift_end_time)
            .join(DailyWorkSchedule, DailyScheduleWorker.daily_schedule_id == DailyWorkSchedule.id)
            .where(
                DailyScheduleWorker.daily_schedule_id.in_(overlap_ids),
                DailyScheduleWorker.worker_id.in_(list(worker_ids)),
            )
        )
        conflict_row = w_res.first()
        if conflict_row is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Sanitation worker '{conflict_row[0]}' is already assigned to an overlapping schedule "
                    f"({conflict_row[1]} {conflict_row[2]}-{conflict_row[3]})."
                ),
            )


def _schedule_load_options():
    return (
        selectinload(DailyWorkSchedule.ward),
        selectinload(DailyWorkSchedule.driver),
        selectinload(DailyWorkSchedule.vehicle),
        selectinload(DailyWorkSchedule.route),
        selectinload(DailyWorkSchedule.muster_point),
        selectinload(DailyWorkSchedule.worker_assignments).selectinload(
            DailyScheduleWorker.worker
        ),
    )


async def _get_schedule_or_404(
    db: AsyncSession,
    schedule_id: uuid.UUID,
    for_update: bool = False,
) -> DailyWorkSchedule:
    stmt = (
        select(DailyWorkSchedule)
        .options(*_schedule_load_options())
        .where(DailyWorkSchedule.id == schedule_id)
    )
    if for_update:
        stmt = stmt.with_for_update()
    res = await db.execute(stmt)
    sched = res.scalars().first()
    if sched is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Daily schedule '{schedule_id}' was not found.",
        )
    return sched


async def serialize_daily_schedules(
    db: AsyncSession,
    schedules: Sequence[DailyWorkSchedule],
) -> List[DailyScheduleResponse]:
    if not schedules:
        return []

    schedule_ids = [s.id for s in schedules]
    att_res = await db.execute(
        select(AttendanceRecord.daily_schedule_id, func.count(AttendanceRecord.id))
        .where(AttendanceRecord.daily_schedule_id.in_(schedule_ids))
        .group_by(AttendanceRecord.daily_schedule_id)
    )
    att_counts = {row[0]: int(row[1]) for row in att_res.all()}

    now_ist = get_kolkata_now()
    items: List[DailyScheduleResponse] = []
    for sched in schedules:
        window_state, _, open_dt, close_dt = evaluate_daily_check_in_window(sched, now_ist)
        _, end_dt = get_shift_interval_datetimes(
            sched.work_date, sched.shift_start_time, sched.shift_end_time
        )
        is_expired = now_ist >= end_dt and sched.status in ATTENDANCE_ELIGIBLE_STATUSES
        effective_window_state = (
            window_state
            if sched.status in ATTENDANCE_ELIGIBLE_STATUSES and not is_expired
            else ("EXPIRED" if sched.status in ATTENDANCE_ELIGIBLE_STATUSES else "CLOSED")
        )
        workers_out = [
            DailyScheduleWorkerSummary(
                id=wa.id,
                worker_id=wa.worker_id,
                worker_name=wa.worker.full_name if wa.worker else None,
                worker_email=wa.worker.email if wa.worker else None,
                official_id=wa.worker.official_id if wa.worker else None,
                assigned_at=wa.created_at,
            )
            for wa in sorted(
                sched.worker_assignments,
                key=lambda w: (w.worker.full_name or w.worker.email or "") if w.worker else "",
            )
        ]
        items.append(
            DailyScheduleResponse(
                id=sched.id,
                ward_id=sched.ward_id,
                ward_name=sched.ward.display_name if sched.ward else None,
                ward_code=sched.ward.ward_code if sched.ward else None,
                work_date=sched.work_date,
                shift_start_time=sched.shift_start_time,
                shift_end_time=sched.shift_end_time,
                is_overnight=sched.is_overnight,
                is_recurring=bool(sched.is_recurring),
                recurrence_end_date=sched.recurrence_end_date,
                recurrence_days_of_week=sched.recurrence_days_of_week,
                parent_schedule_id=sched.parent_schedule_id,
                check_in_opens_at=open_dt,
                check_in_closes_at=close_dt,
                check_in_window_state=effective_window_state,
                is_expired=is_expired,
                driver_id=sched.driver_id,
                driver_name=sched.driver.full_name if sched.driver else None,
                driver_email=sched.driver.email if sched.driver else None,
                vehicle_id=sched.vehicle_id,
                vehicle_registration=sched.vehicle.registration_number if sched.vehicle else None,
                vehicle_type=sched.vehicle.vehicle_type if sched.vehicle else None,
                route_id=sched.route_id,
                route_name=sched.route.name if sched.route else None,
                route_code=sched.route.route_code if sched.route else None,
                muster_point_id=sched.muster_point_id,
                muster_point_name=sched.muster_point.name if sched.muster_point else None,
                status=sched.status,
                notes=sched.notes,
                created_by=sched.created_by,
                published_at=sched.published_at,
                started_at=sched.started_at,
                completed_at=sched.completed_at,
                cancelled_at=sched.cancelled_at,
                created_at=sched.created_at,
                updated_at=sched.updated_at,
                workers=workers_out,
                attendance_linked_count=att_counts.get(sched.id, 0),
            )
        )
    return items


async def create_daily_schedule(
    db: AsyncSession,
    payload: DailyScheduleCreateRequest,
    creator_id: uuid.UUID,
) -> DailyScheduleResponse:
    _, _, is_overnight = validate_shift_times(
        payload.shift_start_time, payload.shift_end_time
    )
    rec_end, rec_days = validate_recurrence(
        is_recurring=payload.is_recurring,
        work_date=payload.work_date,
        recurrence_end_date=payload.recurrence_end_date,
        recurrence_days_of_week=payload.recurrence_days_of_week,
    )
    worker_ids = _dedupe_uuids(payload.worker_ids)

    await _validate_schedule_resources(
        db=db,
        ward_id=payload.ward_id,
        driver_id=payload.driver_id,
        vehicle_id=payload.vehicle_id,
        route_id=payload.route_id,
        muster_point_id=payload.muster_point_id,
        worker_ids=worker_ids,
    )

    await _check_schedule_conflicts_locked(
        db=db,
        work_date=payload.work_date,
        shift_start_time=payload.shift_start_time,
        shift_end_time=payload.shift_end_time,
        driver_id=payload.driver_id,
        vehicle_id=payload.vehicle_id,
        worker_ids=worker_ids,
    )

    schedule = DailyWorkSchedule(
        ward_id=payload.ward_id,
        work_date=payload.work_date,
        shift_start_time=payload.shift_start_time,
        shift_end_time=payload.shift_end_time,
        is_overnight=is_overnight,
        is_recurring=payload.is_recurring,
        recurrence_end_date=rec_end,
        recurrence_days_of_week=rec_days,
        driver_id=payload.driver_id,
        vehicle_id=payload.vehicle_id,
        route_id=payload.route_id,
        muster_point_id=payload.muster_point_id,
        status=DailyScheduleStatus.DRAFT.value,
        notes=payload.notes.strip() if payload.notes else None,
        created_by=creator_id,
    )
    db.add(schedule)
    await db.flush()

    for wid in worker_ids:
        db.add(
            DailyScheduleWorker(
                daily_schedule_id=schedule.id,
                worker_id=wid,
            )
        )

    await db.commit()
    loaded = await _get_schedule_or_404(db, schedule.id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def update_daily_schedule(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    payload: DailyScheduleUpdateRequest,
) -> DailyScheduleResponse:
    if schedule.status not in EDITABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot edit schedule in '{schedule.status}' status.",
        )

    fields_set = payload.model_fields_set
    work_date = payload.work_date if "work_date" in fields_set and payload.work_date is not None else schedule.work_date
    shift_start = payload.shift_start_time if "shift_start_time" in fields_set and payload.shift_start_time is not None else schedule.shift_start_time
    shift_end = payload.shift_end_time if "shift_end_time" in fields_set and payload.shift_end_time is not None else schedule.shift_end_time
    driver_id = payload.driver_id if "driver_id" in fields_set else schedule.driver_id
    vehicle_id = payload.vehicle_id if "vehicle_id" in fields_set else schedule.vehicle_id
    route_id = payload.route_id if "route_id" in fields_set else schedule.route_id
    muster_point_id = payload.muster_point_id if "muster_point_id" in fields_set else schedule.muster_point_id
    notes = (payload.notes.strip() if payload.notes else None) if "notes" in fields_set else schedule.notes
    is_recurring = bool(payload.is_recurring) if "is_recurring" in fields_set and payload.is_recurring is not None else bool(schedule.is_recurring)
    raw_rec_end = payload.recurrence_end_date if "recurrence_end_date" in fields_set else schedule.recurrence_end_date
    raw_rec_days = payload.recurrence_days_of_week if "recurrence_days_of_week" in fields_set else schedule.recurrence_days_of_week
    rec_end, rec_days = validate_recurrence(is_recurring, work_date, raw_rec_end, raw_rec_days)

    if "worker_ids" in fields_set and payload.worker_ids is not None:
        worker_ids = _dedupe_uuids(payload.worker_ids)
    else:
        worker_ids = [wa.worker_id for wa in schedule.worker_assignments]

    _, _, is_overnight = validate_shift_times(shift_start, shift_end)

    await _validate_schedule_resources(
        db=db,
        ward_id=schedule.ward_id,
        driver_id=driver_id,
        vehicle_id=vehicle_id,
        route_id=route_id,
        muster_point_id=muster_point_id,
        worker_ids=worker_ids,
    )

    await _check_schedule_conflicts_locked(
        db=db,
        work_date=work_date,
        shift_start_time=shift_start,
        shift_end_time=shift_end,
        driver_id=driver_id,
        vehicle_id=vehicle_id,
        worker_ids=worker_ids,
        exclude_schedule_id=schedule.id,
    )

    schedule.work_date = work_date
    schedule.shift_start_time = shift_start
    schedule.shift_end_time = shift_end
    schedule.is_overnight = is_overnight
    schedule.is_recurring = is_recurring
    schedule.recurrence_end_date = rec_end
    schedule.recurrence_days_of_week = rec_days
    schedule.driver_id = driver_id
    schedule.vehicle_id = vehicle_id
    schedule.route_id = route_id
    schedule.muster_point_id = muster_point_id
    schedule.notes = notes

    if "worker_ids" in fields_set and payload.worker_ids is not None:
        existing_map = {wa.worker_id: wa for wa in schedule.worker_assignments}
        desired_set = set(worker_ids)
        for wid, wa in list(existing_map.items()):
            if wid not in desired_set:
                await db.delete(wa)
        for wid in worker_ids:
            if wid not in existing_map:
                db.add(
                    DailyScheduleWorker(
                        daily_schedule_id=schedule.id,
                        worker_id=wid,
                    )
                )

    sched_id = schedule.id
    await db.commit()
    db.expire_all()
    loaded = await _get_schedule_or_404(db, sched_id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def assign_workers_to_schedule(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    worker_ids_raw: Sequence[uuid.UUID],
) -> DailyScheduleResponse:
    if schedule.status not in EDITABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot assign workers to a schedule in '{schedule.status}' status.",
        )

    new_worker_ids = _dedupe_uuids(worker_ids_raw)
    existing_ids = {wa.worker_id for wa in schedule.worker_assignments}
    to_add = [wid for wid in new_worker_ids if wid not in existing_ids]

    if to_add:
        await _validate_schedule_resources(
            db=db,
            ward_id=schedule.ward_id,
            driver_id=None,
            vehicle_id=None,
            route_id=None,
            muster_point_id=None,
            worker_ids=to_add,
        )
        await _check_schedule_conflicts_locked(
            db=db,
            work_date=schedule.work_date,
            shift_start_time=schedule.shift_start_time,
            shift_end_time=schedule.shift_end_time,
            driver_id=None,
            vehicle_id=None,
            worker_ids=to_add,
            exclude_schedule_id=schedule.id,
        )
        for wid in to_add:
            db.add(
                DailyScheduleWorker(
                    daily_schedule_id=schedule.id,
                    worker_id=wid,
                )
            )
        sched_id = schedule.id
        await db.commit()
        db.expire_all()
        loaded = await _get_schedule_or_404(db, sched_id)
        return (await serialize_daily_schedules(db, [loaded]))[0]

    loaded = await _get_schedule_or_404(db, schedule.id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def remove_worker_from_schedule(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    worker_id: uuid.UUID,
) -> DailyScheduleResponse:
    if schedule.status not in EDITABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot remove workers from a schedule in '{schedule.status}' status.",
        )

    target = next((wa for wa in schedule.worker_assignments if wa.worker_id == worker_id), None)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Worker '{worker_id}' is not assigned to this schedule.",
        )

    await db.delete(target)
    sched_id = schedule.id
    await db.commit()
    db.expire_all()
    loaded = await _get_schedule_or_404(db, sched_id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def transition_daily_schedule_status(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    target_status: DailyScheduleStatus,
) -> DailyScheduleResponse:
    current = schedule.status
    now = utc_now()

    if target_status == DailyScheduleStatus.PUBLISHED:
        if current != DailyScheduleStatus.DRAFT.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only DRAFT schedules can be published (current: {current}).",
            )
        if schedule.driver_id is None and not schedule.worker_assignments:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Assign at least a driver or sanitation worker before publishing.",
            )
        schedule.status = DailyScheduleStatus.PUBLISHED.value
        schedule.published_at = now

    elif target_status == DailyScheduleStatus.IN_PROGRESS:
        if current != DailyScheduleStatus.PUBLISHED.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only PUBLISHED schedules can be started (current: {current}).",
            )
        schedule.status = DailyScheduleStatus.IN_PROGRESS.value
        schedule.started_at = now

    elif target_status == DailyScheduleStatus.COMPLETED:
        if current != DailyScheduleStatus.IN_PROGRESS.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only IN_PROGRESS schedules can be completed (current: {current}).",
            )
        schedule.status = DailyScheduleStatus.COMPLETED.value
        schedule.completed_at = now

    elif target_status == DailyScheduleStatus.CANCELLED:
        if current in (DailyScheduleStatus.COMPLETED.value, DailyScheduleStatus.CANCELLED.value):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot cancel a schedule in '{current}' status.",
            )
        schedule.status = DailyScheduleStatus.CANCELLED.value
        schedule.cancelled_at = now

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported status transition target '{target_status.value}'.",
        )

    sched_id = schedule.id
    await db.commit()
    db.expire_all()
    loaded = await _get_schedule_or_404(db, sched_id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def cancel_daily_schedule(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    actor_label: str,
    reason: Optional[str] = None,
) -> DailyScheduleResponse:
    """
    Cancels a non-completed schedule while preserving attendance records and history.
    Records actor, timestamp, and optional reason inside the notes field without
    requiring a schema migration.
    """
    if schedule.status in (
        DailyScheduleStatus.COMPLETED.value,
        DailyScheduleStatus.CANCELLED.value,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot cancel a schedule in '{schedule.status}' status.",
        )
    now = utc_now()
    schedule.status = DailyScheduleStatus.CANCELLED.value
    schedule.cancelled_at = now

    clean_reason = (reason or "").strip()
    audit_suffix = (
        f"[Cancelled by {actor_label} at {now.strftime('%Y-%m-%d %H:%M')} UTC: {clean_reason}]"
        if clean_reason
        else f"[Cancelled by {actor_label} at {now.strftime('%Y-%m-%d %H:%M')} UTC]"
    )
    existing_notes = (schedule.notes or "").strip()
    combined = f"{existing_notes}\n{audit_suffix}" if existing_notes else audit_suffix
    schedule.notes = combined[:500]

    sched_id = schedule.id
    await db.commit()
    db.expire_all()
    loaded = await _get_schedule_or_404(db, sched_id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def delete_draft_daily_schedule(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
) -> uuid.UUID:
    """
    Safely deletes a DRAFT schedule only if it has no linked attendance records
    and no generated child occurrences. Never cascade-deletes attendance history.
    """
    if schedule.status != DailyScheduleStatus.DRAFT.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Only DRAFT schedules can be deleted (current: {schedule.status}). "
                "Use Cancel Shift for published or in-progress shifts."
            ),
        )

    att_count_res = await db.execute(
        select(func.count(AttendanceRecord.id)).where(
            AttendanceRecord.daily_schedule_id == schedule.id
        )
    )
    if int(att_count_res.scalar_one() or 0) > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete schedule because attendance records are linked to it.",
        )

    child_count_res = await db.execute(
        select(func.count(DailyWorkSchedule.id)).where(
            DailyWorkSchedule.parent_schedule_id == schedule.id
        )
    )
    if int(child_count_res.scalar_one() or 0) > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Cannot delete recurring template because daily occurrences have already "
                "been generated. Use Stop Recurrence or Cancel Shift instead."
            ),
        )

    sched_id = schedule.id
    await db.delete(schedule)
    await db.commit()
    return sched_id


async def stop_daily_schedule_recurrence(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    effective_date: Optional[date] = None,
) -> DailyScheduleResponse:
    """
    Stops future occurrence generation from a recurring template while preserving
    all previously generated occurrences and attendance records.
    """
    if not schedule.is_recurring:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This schedule is not a recurring template.",
        )

    cutoff = effective_date or get_kolkata_today()
    if cutoff < schedule.work_date:
        schedule.is_recurring = False
        schedule.recurrence_end_date = None
    else:
        schedule.recurrence_end_date = cutoff

    sched_id = schedule.id
    await db.commit()
    db.expire_all()
    loaded = await _get_schedule_or_404(db, sched_id)
    return (await serialize_daily_schedules(db, [loaded]))[0]


async def list_daily_schedules(
    db: AsyncSession,
    ward_ids: Optional[Sequence[uuid.UUID]] = None,
    work_date: Optional[date] = None,
    work_date_from: Optional[date] = None,
    work_date_to: Optional[date] = None,
    status_filter: Optional[str] = None,
    driver_id: Optional[uuid.UUID] = None,
    worker_id: Optional[uuid.UUID] = None,
) -> List[DailyScheduleResponse]:
    await reconcile_expired_schedules(db=db, ward_ids=ward_ids)
    target_dates: List[date] = []
    if work_date is not None:
        target_dates = [work_date]
    elif work_date_from is not None and work_date_to is not None:
        span = (work_date_to - work_date_from).days
        if span >= 0:
            target_dates = [
                work_date_from + timedelta(days=i)
                for i in range(min(span + 1, MAX_RECURRENCE_MATERIALIZATION_DAYS))
            ]
    else:
        today = get_kolkata_today()
        target_dates = [today + timedelta(days=i) for i in range(7)]
    await ensure_recurring_occurrences(db=db, target_dates=target_dates, ward_ids=ward_ids)

    stmt = select(DailyWorkSchedule).options(*_schedule_load_options())

    if ward_ids is not None:
        if not ward_ids:
            return []
        stmt = stmt.where(DailyWorkSchedule.ward_id.in_(list(ward_ids)))
    if work_date is not None:
        stmt = stmt.where(DailyWorkSchedule.work_date == work_date)
    if work_date_from is not None:
        stmt = stmt.where(DailyWorkSchedule.work_date >= work_date_from)
    if work_date_to is not None:
        stmt = stmt.where(DailyWorkSchedule.work_date <= work_date_to)
    if status_filter is not None:
        stmt = stmt.where(DailyWorkSchedule.status == status_filter)
    if driver_id is not None:
        stmt = stmt.where(DailyWorkSchedule.driver_id == driver_id)
    if worker_id is not None:
        subq = select(DailyScheduleWorker.daily_schedule_id).where(
            DailyScheduleWorker.worker_id == worker_id
        )
        stmt = stmt.where(DailyWorkSchedule.id.in_(subq))

    stmt = stmt.order_by(
        DailyWorkSchedule.work_date.desc(),
        DailyWorkSchedule.shift_start_time.asc(),
        DailyWorkSchedule.created_at.desc(),
    )
    res = await db.execute(stmt)
    schedules = list(res.scalars().unique().all())
    return await serialize_daily_schedules(db, schedules)


async def list_my_daily_schedules(
    db: AsyncSession,
    user_id: uuid.UUID,
    work_date: Optional[date] = None,
    work_date_from: Optional[date] = None,
    work_date_to: Optional[date] = None,
) -> List[DailyScheduleResponse]:
    await reconcile_expired_schedules(db=db, user_id=user_id)
    today = get_kolkata_today()
    target_dates = [work_date] if work_date is not None else [today + timedelta(days=i) for i in range(7)]
    await ensure_recurring_occurrences(db=db, target_dates=target_dates, user_id=user_id)

    worker_subq = select(DailyScheduleWorker.daily_schedule_id).where(
        DailyScheduleWorker.worker_id == user_id
    )
    stmt = (
        select(DailyWorkSchedule)
        .options(*_schedule_load_options())
        .where(
            DailyWorkSchedule.status.in_(
                [
                    DailyScheduleStatus.PUBLISHED.value,
                    DailyScheduleStatus.IN_PROGRESS.value,
                    DailyScheduleStatus.COMPLETED.value,
                ]
            ),
            or_(
                DailyWorkSchedule.driver_id == user_id,
                DailyWorkSchedule.id.in_(worker_subq),
            ),
        )
    )
    if work_date is not None:
        stmt = stmt.where(DailyWorkSchedule.work_date == work_date)
    if work_date_from is not None:
        stmt = stmt.where(DailyWorkSchedule.work_date >= work_date_from)
    if work_date_to is not None:
        stmt = stmt.where(DailyWorkSchedule.work_date <= work_date_to)

    stmt = stmt.order_by(
        DailyWorkSchedule.work_date.asc(),
        DailyWorkSchedule.shift_start_time.asc(),
    )
    res = await db.execute(stmt)
    schedules = list(res.scalars().unique().all())
    return await serialize_daily_schedules(db, schedules)


async def get_ward_daily_availability(
    db: AsyncSession,
    ward_id: uuid.UUID,
    work_date: date,
) -> DailyScheduleAvailabilityResponse:
    """
    Returns ward drivers, sanitation workers, vehicles, active routes, and active
    muster points along with how many non-cancelled schedules each resource already
    has on `work_date`.
    """
    # Active schedules on work_date
    sched_res = await db.execute(
        select(DailyWorkSchedule)
        .options(selectinload(DailyWorkSchedule.worker_assignments))
        .where(
            DailyWorkSchedule.ward_id == ward_id,
            DailyWorkSchedule.work_date == work_date,
            DailyWorkSchedule.status != DailyScheduleStatus.CANCELLED.value,
        )
    )
    day_schedules = list(sched_res.scalars().unique().all())

    driver_counts: dict[uuid.UUID, int] = {}
    vehicle_counts: dict[uuid.UUID, int] = {}
    worker_counts: dict[uuid.UUID, int] = {}
    for s in day_schedules:
        if s.driver_id:
            driver_counts[s.driver_id] = driver_counts.get(s.driver_id, 0) + 1
        if s.vehicle_id:
            vehicle_counts[s.vehicle_id] = vehicle_counts.get(s.vehicle_id, 0) + 1
        for wa in s.worker_assignments:
            worker_counts[wa.worker_id] = worker_counts.get(wa.worker_id, 0) + 1

    # Users assigned to this ward (DRIVER + SANITATION_WORKER)
    user_res = await db.execute(
        select(User)
        .join(UserWardAssignment, UserWardAssignment.user_id == User.id)
        .where(
            UserWardAssignment.ward_id == ward_id,
            UserWardAssignment.revoked_at.is_(None),
            User.status == UserStatus.ACTIVE.value,
            User.role.in_([UserRole.DRIVER.value, UserRole.SANITATION_WORKER.value]),
        )
        .order_by(User.full_name.asc(), User.email.asc())
    )
    ward_users = list(user_res.scalars().unique().all())

    drivers_out: List[ResourceAvailabilityItem] = []
    workers_out: List[ResourceAvailabilityItem] = []
    for u in ward_users:
        if u.role == UserRole.DRIVER.value:
            drivers_out.append(
                ResourceAvailabilityItem(
                    id=u.id,
                    full_name=u.full_name,
                    email=u.email,
                    official_id=u.official_id,
                    role=u.role,
                    assigned_schedule_count=driver_counts.get(u.id, 0),
                )
            )
        elif u.role == UserRole.SANITATION_WORKER.value:
            workers_out.append(
                ResourceAvailabilityItem(
                    id=u.id,
                    full_name=u.full_name,
                    email=u.email,
                    official_id=u.official_id,
                    role=u.role,
                    assigned_schedule_count=worker_counts.get(u.id, 0),
                )
            )

    veh_res = await db.execute(
        select(Vehicle)
        .where(Vehicle.assigned_ward_id == ward_id)
        .order_by(Vehicle.registration_number.asc())
    )
    vehicles_out = [
        VehicleAvailabilityItem(
            id=v.id,
            registration_number=v.registration_number,
            vehicle_type=v.vehicle_type,
            status=v.status,
            assigned_schedule_count=vehicle_counts.get(v.id, 0),
        )
        for v in veh_res.scalars().all()
    ]

    route_res = await db.execute(
        select(CollectionRoute)
        .where(CollectionRoute.ward_id == ward_id, CollectionRoute.is_active.is_(True))
        .order_by(CollectionRoute.name.asc())
    )
    routes_out = [
        RouteOptionItem(
            id=r.id,
            name=r.name,
            route_code=r.route_code,
            is_active=r.is_active,
        )
        for r in route_res.scalars().all()
    ]

    muster_res = await db.execute(
        select(MusterPoint)
        .where(MusterPoint.ward_id == ward_id, MusterPoint.is_active.is_(True))
        .order_by(MusterPoint.name.asc())
    )
    musters_out = [
        MusterPointOptionItem(
            id=m.id,
            name=m.name,
            geofence_radius_meters=m.geofence_radius_meters,
            is_active=m.is_active,
        )
        for m in muster_res.scalars().all()
    ]

    return DailyScheduleAvailabilityResponse(
        ward_id=ward_id,
        work_date=work_date,
        drivers=drivers_out,
        workers=workers_out,
        vehicles=vehicles_out,
        routes=routes_out,
        muster_points=musters_out,
    )


async def resolve_applicable_daily_schedule(
    db: AsyncSession,
    user_id: uuid.UUID,
    target_date: date,
    now_kolkata: Optional[datetime] = None,
) -> Optional[DailyWorkSchedule]:
    """
    Finds the best matching PUBLISHED or IN_PROGRESS daily schedule for `user_id`
    on `target_date` (or an overnight shift started on `target_date - 1`).
    Does not auto-promote or mutate status; caller handles check-in linking.
    """
    now_ist = now_kolkata or get_kolkata_now()
    yesterday = target_date - timedelta(days=1)

    await reconcile_expired_schedules(db=db, now_kolkata=now_ist, user_id=user_id)
    await ensure_recurring_occurrences(db=db, target_dates=[target_date], user_id=user_id)

    worker_subq = select(DailyScheduleWorker.daily_schedule_id).where(
        DailyScheduleWorker.worker_id == user_id
    )
    stmt = (
        select(DailyWorkSchedule)
        .where(
            DailyWorkSchedule.status.in_(ATTENDANCE_ELIGIBLE_STATUSES),
            or_(
                DailyWorkSchedule.work_date == target_date,
                and_(
                    DailyWorkSchedule.work_date == yesterday,
                    DailyWorkSchedule.is_overnight.is_(True),
                ),
            ),
            or_(
                DailyWorkSchedule.driver_id == user_id,
                DailyWorkSchedule.id.in_(worker_subq),
            ),
        )
        .order_by(DailyWorkSchedule.work_date.desc(), DailyWorkSchedule.shift_start_time.asc())
    )
    res = await db.execute(stmt)
    candidates = list(res.scalars().all())
    if not candidates:
        return None

    # Exclude shifts whose scheduled end time has already passed in IST
    valid_candidates: List[DailyWorkSchedule] = []
    for sched in candidates:
        start_dt, end_dt = get_shift_interval_datetimes(
            sched.work_date, sched.shift_start_time, sched.shift_end_time
        )
        if now_ist >= end_dt:
            continue
        valid_candidates.append(sched)

    if not valid_candidates:
        return None

    def _score(sched: DailyWorkSchedule) -> Tuple[int, int, float]:
        start_dt, end_dt = get_shift_interval_datetimes(
            sched.work_date, sched.shift_start_time, sched.shift_end_time
        )
        in_progress_rank = 0 if sched.status == DailyScheduleStatus.IN_PROGRESS.value else 1
        in_window_rank = (
            0
            if (start_dt - timedelta(minutes=120)) <= now_ist <= (end_dt + timedelta(minutes=60))
            else 1
        )
        distance_seconds = abs((now_ist - start_dt).total_seconds())
        return (in_progress_rank, in_window_rank, distance_seconds)

    return min(valid_candidates, key=_score)


async def find_user_daily_schedules_for_date(
    db: AsyncSession,
    user_id: uuid.UUID,
    target_date: date,
) -> List[DailyWorkSchedule]:
    """
    Returns non-DRAFT DailyWorkSchedule rows genuinely assigned to `user_id`
    (as driver_id or via DailyScheduleWorker) for `target_date`, or an overnight
    shift started on `target_date - 1`. Never returns future-dated schedules.
    """
    yesterday = target_date - timedelta(days=1)
    worker_subq = select(DailyScheduleWorker.daily_schedule_id).where(
        DailyScheduleWorker.worker_id == user_id
    )
    stmt = (
        select(DailyWorkSchedule)
        .where(
            DailyWorkSchedule.status != DailyScheduleStatus.DRAFT.value,
            or_(
                DailyWorkSchedule.work_date == target_date,
                and_(
                    DailyWorkSchedule.work_date == yesterday,
                    DailyWorkSchedule.is_overnight.is_(True),
                ),
            ),
            or_(
                DailyWorkSchedule.driver_id == user_id,
                DailyWorkSchedule.id.in_(worker_subq),
            ),
        )
        .order_by(DailyWorkSchedule.work_date.desc(), DailyWorkSchedule.shift_start_time.asc())
    )
    res = await db.execute(stmt)
    return list(res.scalars().all())


def resolve_unambiguous_schedule_for_attendance(
    candidates: Sequence[DailyWorkSchedule],
    ward_id: Optional[uuid.UUID] = None,
    muster_point_id: Optional[uuid.UUID] = None,
) -> Optional[DailyWorkSchedule]:
    """
    Determines the single unambiguous DailyWorkSchedule matching an unlinked
    AttendanceRecord using established ward and muster-station relationships.
    Returns None if zero candidates exist or if multiple remain ambiguous.
    """
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    pool = list(candidates)
    if ward_id is not None:
        ward_matches = [s for s in pool if s.ward_id == ward_id]
        if len(ward_matches) == 1:
            return ward_matches[0]
        if ward_matches:
            pool = ward_matches

    if muster_point_id is not None:
        mp_matches = [s for s in pool if s.muster_point_id == muster_point_id]
        if len(mp_matches) == 1:
            return mp_matches[0]

    return None


async def update_recurring_daily_schedule(
    db: AsyncSession,
    schedule: DailyWorkSchedule,
    payload: DailyScheduleRecurringUpdateRequest,
) -> DailyScheduleRecurringUpdateResponse:
    """
    Safely updates a recurring schedule template and optionally propagates
    changes to strictly future DRAFT/PUBLISHED child occurrences that have no
    linked attendance records and no scheduling conflicts.

    Never rewrites completed historical attendance records, IN_PROGRESS shifts,
    COMPLETED child occurrences, or CANCELLED occurrences.
    """
    if not schedule.is_recurring:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a recurring schedule template can be updated with this endpoint.",
        )
    if schedule.status == DailyScheduleStatus.CANCELLED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot edit a CANCELLED recurring schedule template.",
        )

    fields_set = payload.model_fields_set
    shift_start = (
        payload.shift_start_time
        if "shift_start_time" in fields_set and payload.shift_start_time is not None
        else schedule.shift_start_time
    )
    shift_end = (
        payload.shift_end_time
        if "shift_end_time" in fields_set and payload.shift_end_time is not None
        else schedule.shift_end_time
    )
    driver_id = payload.driver_id if "driver_id" in fields_set else schedule.driver_id
    vehicle_id = payload.vehicle_id if "vehicle_id" in fields_set else schedule.vehicle_id
    route_id = payload.route_id if "route_id" in fields_set else schedule.route_id
    muster_point_id = (
        payload.muster_point_id if "muster_point_id" in fields_set else schedule.muster_point_id
    )
    notes = (
        (payload.notes.strip() if payload.notes else None)
        if "notes" in fields_set
        else schedule.notes
    )
    is_recurring = (
        bool(payload.is_recurring)
        if "is_recurring" in fields_set and payload.is_recurring is not None
        else bool(schedule.is_recurring)
    )
    raw_rec_end = (
        payload.recurrence_end_date
        if "recurrence_end_date" in fields_set
        else schedule.recurrence_end_date
    )
    raw_rec_days = (
        payload.recurrence_days_of_week
        if "recurrence_days_of_week" in fields_set
        else schedule.recurrence_days_of_week
    )
    rec_end, rec_days = validate_recurrence(
        is_recurring, schedule.work_date, raw_rec_end, raw_rec_days
    )
    _, _, is_overnight = validate_shift_times(shift_start, shift_end)

    if "worker_ids" in fields_set and payload.worker_ids is not None:
        worker_ids = _dedupe_uuids(payload.worker_ids)
    else:
        worker_ids = [wa.worker_id for wa in schedule.worker_assignments]

    await _validate_schedule_resources(
        db=db,
        ward_id=schedule.ward_id,
        driver_id=driver_id,
        vehicle_id=vehicle_id,
        route_id=route_id,
        muster_point_id=muster_point_id,
        worker_ids=worker_ids,
    )

    # Only check template-date conflict when template itself is still DRAFT/PUBLISHED
    if schedule.status in EDITABLE_STATUSES:
        await _check_schedule_conflicts_locked(
            db=db,
            work_date=schedule.work_date,
            shift_start_time=shift_start,
            shift_end_time=shift_end,
            driver_id=driver_id,
            vehicle_id=vehicle_id,
            worker_ids=worker_ids,
            exclude_schedule_id=schedule.id,
        )

    # Update template fields (preserves template status, work_date, completed_at, and attendance)
    schedule.shift_start_time = shift_start
    schedule.shift_end_time = shift_end
    schedule.is_overnight = is_overnight
    schedule.is_recurring = is_recurring
    schedule.recurrence_end_date = rec_end
    schedule.recurrence_days_of_week = rec_days
    schedule.driver_id = driver_id
    schedule.vehicle_id = vehicle_id
    schedule.route_id = route_id
    schedule.muster_point_id = muster_point_id
    schedule.notes = notes

    if "worker_ids" in fields_set and payload.worker_ids is not None:
        existing_map = {wa.worker_id: wa for wa in schedule.worker_assignments}
        desired_set = set(worker_ids)
        for wid, wa in list(existing_map.items()):
            if wid not in desired_set:
                await db.delete(wa)
        for wid in worker_ids:
            if wid not in existing_map:
                db.add(DailyScheduleWorker(daily_schedule_id=schedule.id, worker_id=wid))

    updated_future_count = 0
    skipped_future_count = 0
    skipped_conflicts: List[date] = []

    if payload.apply_to_future:
        today_ist = get_kolkata_today()
        child_res = await db.execute(
            select(DailyWorkSchedule)
            .options(selectinload(DailyWorkSchedule.worker_assignments))
            .where(
                DailyWorkSchedule.parent_schedule_id == schedule.id,
                DailyWorkSchedule.work_date > today_ist,
            )
            .order_by(DailyWorkSchedule.work_date.asc())
        )
        children = list(child_res.scalars().unique().all())
        child_ids = [c.id for c in children]
        att_linked_ids = set()
        if child_ids:
            att_res = await db.execute(
                select(AttendanceRecord.daily_schedule_id)
                .where(AttendanceRecord.daily_schedule_id.in_(child_ids))
                .distinct()
            )
            att_linked_ids = set(att_res.scalars().all())

        for child in children:
            if child.status not in EDITABLE_STATUSES or child.id in att_linked_ids:
                skipped_future_count += 1
                continue
            try:
                await _check_schedule_conflicts_locked(
                    db=db,
                    work_date=child.work_date,
                    shift_start_time=shift_start,
                    shift_end_time=shift_end,
                    driver_id=driver_id,
                    vehicle_id=vehicle_id,
                    worker_ids=worker_ids,
                    exclude_schedule_id=child.id,
                )
            except HTTPException:
                skipped_future_count += 1
                skipped_conflicts.append(child.work_date)
                continue

            child.shift_start_time = shift_start
            child.shift_end_time = shift_end
            child.is_overnight = is_overnight
            child.driver_id = driver_id
            child.vehicle_id = vehicle_id
            child.route_id = route_id
            child.muster_point_id = muster_point_id
            child.notes = notes

            if "worker_ids" in fields_set and payload.worker_ids is not None:
                c_existing = {wa.worker_id: wa for wa in child.worker_assignments}
                desired_set = set(worker_ids)
                for wid, wa in list(c_existing.items()):
                    if wid not in desired_set:
                        await db.delete(wa)
                for wid in worker_ids:
                    if wid not in c_existing:
                        db.add(DailyScheduleWorker(daily_schedule_id=child.id, worker_id=wid))

            updated_future_count += 1

    sched_id = schedule.id
    await db.commit()
    db.expire_all()
    loaded = await _get_schedule_or_404(db, sched_id)
    serialized = (await serialize_daily_schedules(db, [loaded]))[0]
    return DailyScheduleRecurringUpdateResponse(
        schedule=serialized,
        updated_future_count=updated_future_count,
        skipped_future_count=skipped_future_count,
        skipped_conflicts=skipped_conflicts,
    )
