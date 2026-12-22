"""
API endpoints for Daily Workforce Scheduling (Supervisor/Admin management and
Driver/Sanitation Worker personal daily schedule views).
"""

import uuid
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles, verify_ward_access
from app.core.database import get_db
from app.models.enums import DailyScheduleStatus, UserRole
from app.models.user import User
from app.models.ward import UserWardAssignment
from app.schemas.daily_schedule import (
    DailyScheduleAvailabilityResponse,
    DailyScheduleCancelRequest,
    DailyScheduleCreateRequest,
    DailyScheduleDeleteResponse,
    DailyScheduleListResponse,
    DailyScheduleRecurringUpdateRequest,
    DailyScheduleRecurringUpdateResponse,
    DailyScheduleResponse,
    DailyScheduleStopRecurrenceRequest,
    DailyScheduleUpdateRequest,
    DailyScheduleWorkerAssignRequest,
)
from app.services.daily_schedule_service import (
    _get_schedule_or_404,
    assign_workers_to_schedule,
    cancel_daily_schedule,
    create_daily_schedule,
    delete_draft_daily_schedule,
    get_ward_daily_availability,
    list_daily_schedules,
    list_my_daily_schedules,
    remove_worker_from_schedule,
    serialize_daily_schedules,
    stop_daily_schedule_recurrence,
    transition_daily_schedule_status,
    update_daily_schedule,
    update_recurring_daily_schedule,
)
from app.services.schedule_service import get_kolkata_today

router = APIRouter(prefix="/daily-schedules", tags=["Daily Schedules"])


@router.get("/me", response_model=DailyScheduleListResponse)
async def get_my_daily_schedules(
    work_date: Optional[date] = Query(default=None),
    work_date_from: Optional[date] = Query(default=None),
    work_date_to: Optional[date] = Query(default=None),
    current_user: User = Depends(
        require_roles(
            UserRole.DRIVER,
            UserRole.SANITATION_WORKER,
            UserRole.WARD_SUPERVISOR,
            UserRole.MUNICIPAL_ADMIN,
        )
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns published/in-progress/completed daily schedules assigned to the
    authenticated driver or sanitation worker.
    """
    items = await list_my_daily_schedules(
        db=db,
        user_id=current_user.id,
        work_date=work_date,
        work_date_from=work_date_from,
        work_date_to=work_date_to,
    )
    return DailyScheduleListResponse(items=items, total=len(items))


@router.get("/availability", response_model=DailyScheduleAvailabilityResponse)
async def get_daily_schedule_availability(
    ward_id: uuid.UUID = Query(...),
    work_date: Optional[date] = Query(default=None),
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns ward drivers, sanitation workers, vehicles, active routes, and active
    muster stations with assignment counts for the requested date.
    """
    await verify_ward_access(current_user, ward_id, db)
    target_date = work_date or get_kolkata_today()
    return await get_ward_daily_availability(db=db, ward_id=ward_id, work_date=target_date)


@router.get("", response_model=DailyScheduleListResponse)
async def get_daily_schedules(
    ward_id: Optional[uuid.UUID] = Query(default=None),
    work_date: Optional[date] = Query(default=None),
    work_date_from: Optional[date] = Query(default=None),
    work_date_to: Optional[date] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    driver_id: Optional[uuid.UUID] = Query(default=None),
    worker_id: Optional[uuid.UUID] = Query(default=None),
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Lists daily work schedules scoped to the supervisor's assigned ward(s),
    or all wards (optionally filtered) for a Municipal Admin.
    """
    ward_ids = None
    if ward_id is not None:
        await verify_ward_access(current_user, ward_id, db)
        ward_ids = [ward_id]
    elif current_user.role == UserRole.WARD_SUPERVISOR.value:
        res = await db.execute(
            select(UserWardAssignment.ward_id).where(
                UserWardAssignment.user_id == current_user.id,
                UserWardAssignment.revoked_at.is_(None),
            )
        )
        ward_ids = list(res.scalars().all())

    items = await list_daily_schedules(
        db=db,
        ward_ids=ward_ids,
        work_date=work_date,
        work_date_from=work_date_from,
        work_date_to=work_date_to,
        status_filter=status_filter,
        driver_id=driver_id,
        worker_id=worker_id,
    )
    return DailyScheduleListResponse(items=items, total=len(items))


@router.post("", response_model=DailyScheduleResponse, status_code=status.HTTP_201_CREATED)
async def create_schedule(
    payload: DailyScheduleCreateRequest,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    """Creates a new daily work schedule in DRAFT status."""
    await verify_ward_access(current_user, payload.ward_id, db)
    return await create_daily_schedule(db=db, payload=payload, creator_id=current_user.id)


@router.get("/{schedule_id}", response_model=DailyScheduleResponse)
async def get_schedule(
    schedule_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id)
    await verify_ward_access(current_user, sched.ward_id, db)
    return (await serialize_daily_schedules(db, [sched]))[0]


@router.patch("/{schedule_id}", response_model=DailyScheduleResponse)
async def patch_schedule(
    schedule_id: uuid.UUID,
    payload: DailyScheduleUpdateRequest,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    return await update_daily_schedule(db=db, schedule=sched, payload=payload)


@router.patch("/{schedule_id}/recurring", response_model=DailyScheduleRecurringUpdateResponse)
async def patch_recurring_schedule(
    schedule_id: uuid.UUID,
    payload: DailyScheduleRecurringUpdateRequest,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Updates a recurring schedule template and safely propagates changes to
    strictly future DRAFT/PUBLISHED child occurrences with no attendance links.
    """
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    return await update_recurring_daily_schedule(db=db, schedule=sched, payload=payload)


@router.post("/{schedule_id}/workers", response_model=DailyScheduleResponse)
async def assign_schedule_workers(
    schedule_id: uuid.UUID,
    payload: DailyScheduleWorkerAssignRequest,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    return await assign_workers_to_schedule(db=db, schedule=sched, worker_ids_raw=payload.worker_ids)


@router.delete("/{schedule_id}/workers/{worker_id}", response_model=DailyScheduleResponse)
async def unassign_schedule_worker(
    schedule_id: uuid.UUID,
    worker_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    return await remove_worker_from_schedule(db=db, schedule=sched, worker_id=worker_id)


@router.post("/{schedule_id}/publish", response_model=DailyScheduleResponse)
async def publish_schedule(
    schedule_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    return await transition_daily_schedule_status(
        db=db, schedule=sched, target_status=DailyScheduleStatus.PUBLISHED
    )


@router.post("/{schedule_id}/start", response_model=DailyScheduleResponse)
async def start_schedule(
    schedule_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(
            UserRole.WARD_SUPERVISOR,
            UserRole.MUNICIPAL_ADMIN,
            UserRole.DRIVER,
        )
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    if current_user.role == UserRole.DRIVER.value:
        if sched.driver_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only start a daily schedule assigned to you.",
            )
    else:
        await verify_ward_access(current_user, sched.ward_id, db)
    return await transition_daily_schedule_status(
        db=db, schedule=sched, target_status=DailyScheduleStatus.IN_PROGRESS
    )


@router.post("/{schedule_id}/complete", response_model=DailyScheduleResponse)
async def complete_schedule(
    schedule_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(
            UserRole.WARD_SUPERVISOR,
            UserRole.MUNICIPAL_ADMIN,
            UserRole.DRIVER,
        )
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    if current_user.role == UserRole.DRIVER.value:
        if sched.driver_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only complete a daily schedule assigned to you.",
            )
    else:
        await verify_ward_access(current_user, sched.ward_id, db)
    return await transition_daily_schedule_status(
        db=db, schedule=sched, target_status=DailyScheduleStatus.COMPLETED
    )


@router.post("/{schedule_id}/cancel", response_model=DailyScheduleResponse)
async def cancel_schedule(
    schedule_id: uuid.UUID,
    payload: Optional[DailyScheduleCancelRequest] = None,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    actor_label = current_user.full_name or current_user.email
    return await cancel_daily_schedule(
        db=db,
        schedule=sched,
        actor_label=actor_label,
        reason=payload.reason if payload else None,
    )


@router.delete("/{schedule_id}", response_model=DailyScheduleDeleteResponse)
async def delete_schedule(
    schedule_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    deleted_id = await delete_draft_daily_schedule(db=db, schedule=sched)
    return DailyScheduleDeleteResponse(deleted=True, id=deleted_id)


@router.post("/{schedule_id}/stop-recurrence", response_model=DailyScheduleResponse)
async def stop_recurrence(
    schedule_id: uuid.UUID,
    payload: Optional[DailyScheduleStopRecurrenceRequest] = None,
    current_user: User = Depends(
        require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    sched = await _get_schedule_or_404(db, schedule_id, for_update=True)
    await verify_ward_access(current_user, sched.ward_id, db)
    return await stop_daily_schedule_recurrence(
        db=db,
        schedule=sched,
        effective_date=payload.effective_date if payload else None,
    )
