"""
API endpoints for Pourakarmika attendance lifecycle:
- POST /api/v1/wards/{ward_id}/muster-points/{muster_point_id}/qr-code
  Issues a single-use 5-minute QR roll-call token for an active muster station.
  Restricted to Municipal Admins and assigned Ward Supervisors.

- POST /api/v1/attendance/qr-check-in
  Redeems a single-use QR token and records worker attendance with GPS proximity verification.
  Restricted to active Sanitation Workers assigned to the muster station's ward.

- POST /api/v1/attendance/check-out
  Records worker shift check-out with GPS proximity verification.
  Restricted to active Sanitation Workers.

- GET /api/v1/wards/{ward_id}/attendance/daily
  Queries daily attendance roster and exception metrics for an administrative ward.
  Restricted to Municipal Admins and assigned Ward Supervisors.

- POST /api/v1/attendance/{record_id}/review
  Resolves pending attendance geofence exceptions (approving to PRESENT or rejecting to REJECTED).
  Restricted to Municipal Admins and assigned Ward Supervisors.
"""

import uuid
import logging
from datetime import date, datetime, timedelta
from typing import Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles, verify_ward_access
from app.core.database import get_db
from app.core.config import settings
from app.models.enums import UserRole, AttendanceStatus, VehicleStatus, DailyScheduleStatus
from app.models.user import User
from app.models.attendance import AttendanceRecord
from app.models.schedule import DailyWorkSchedule
from app.models.vehicle import Vehicle
from app.schemas.attendance import (
    AttendanceQrIssueResponse,
    AttendanceQrCheckInRequest,
    AttendanceQrCheckInResponse,
    AttendanceCheckOutRequest,
    AttendanceCheckOutResponse,
    AttendanceDailyItemResponse,
    AttendanceDailyRosterResponse,
    AttendanceReviewAction,
    AttendanceReviewRequest,
    AttendanceReviewResponse,
)
from app.services.daily_schedule_service import (
    evaluate_daily_check_in_window,
    find_user_daily_schedules_for_date,
    get_shift_interval_datetimes,
    resolve_applicable_daily_schedule,
    resolve_unambiguous_schedule_for_attendance,
)
from app.services.attendance_service import (
    generate_qr_token,
    redeem_qr_attendance,
    record_check_in,
    record_check_out,
    review_attendance_record,
    get_daily_attendance_roster,
    get_kolkata_workday_date,
    utc_now,
    InvalidQrTokenError,
    ExpiredQrTokenError,
    QrTokenAlreadyRedeemedError,
    WorkerIneligibleError,
    WardAssignmentError,
    MusterPointError,
    DuplicateAttendanceError,
    AttendanceNotFoundError,
    DuplicateCheckOutError,
    MissingCheckInError,
    AttendanceNotReviewableError,
    InvalidCoordinateError,
    InvalidAttendanceTimeError,
)
from app.services.schedule_service import (
    get_resolved_worker_schedule,
    validate_check_in_window,
    get_kolkata_today,
    get_kolkata_now,
    format_12hr,
)
from app.services.notification_service import create_notification
from app.core.rate_limit import RateLimiter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Attendance"])

# Rate limiters: sliding-window per caller IP
qr_issue_rate_limiter = RateLimiter(max_requests=30, window_seconds=60, key_prefix="qr_issue")
qr_check_in_rate_limiter = RateLimiter(max_requests=15, window_seconds=60, key_prefix="qr_checkin")
check_out_rate_limiter = RateLimiter(max_requests=15, window_seconds=60, key_prefix="att_checkout")
roster_rate_limiter = RateLimiter(max_requests=60, window_seconds=60, key_prefix="att_roster")
review_rate_limiter = RateLimiter(max_requests=30, window_seconds=60, key_prefix="att_review")


@router.post(
    "/wards/{ward_id}/muster-points/{muster_point_id}/qr-code",
    response_model=AttendanceQrIssueResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Issue Roll-Call QR Token",
    description="Generates an unpredictable, single-use, 5-minute QR attendance token for an active muster point. Restricted to Admins and assigned Ward Supervisors.",
    dependencies=[Depends(qr_issue_rate_limiter)],
)
async def issue_roll_call_qr(
    ward_id: uuid.UUID,
    muster_point_id: uuid.UUID,
    current_user: User = Depends(
        require_roles(UserRole.MUNICIPAL_ADMIN, UserRole.WARD_SUPERVISOR)
    ),
    db: AsyncSession = Depends(get_db),
) -> AttendanceQrIssueResponse:
    """
    Issues a single-use roll-call QR token for a muster point.
    - Enforces municipal official or supervisor role.
    - Enforces ward-level authorization for supervisors.
    - Verifies that the muster point is active and belongs to ward_id.
    """
    # 1. Enforce ward access
    await verify_ward_access(current_user, ward_id, db)

    try:
        qr_token, raw_token = await generate_qr_token(
            session=db,
            muster_point_id=muster_point_id,
            ward_id=ward_id,
            official_user=current_user,
        )
        await db.commit()
        await db.refresh(qr_token)

        return AttendanceQrIssueResponse(
            token=raw_token,
            muster_point_id=qr_token.muster_point_id,
            ward_id=qr_token.ward_id,
            issued_at=qr_token.issued_at,
            expires_at=qr_token.expires_at,
            expires_in_seconds=300,
        )
    except MusterPointError as exc:
        await db.rollback()
        err_msg = str(exc)
        if "not found" in err_msg.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err_msg)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)
    except WardAssignmentError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except WorkerIneligibleError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during QR issuance: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while generating the roll-call QR token.",
        )


@router.post(
    "/attendance/qr-check-in",
    response_model=AttendanceQrCheckInResponse,
    status_code=status.HTTP_201_CREATED,
    summary="QR Roll-Call Check-In",
    description="Redeems a single-use QR attendance token and records daily shift check-in with GPS proximity verification.",
    dependencies=[Depends(qr_check_in_rate_limiter)],
)
async def qr_check_in(
    payload: AttendanceQrCheckInRequest,
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER)),
    db: AsyncSession = Depends(get_db),
) -> AttendanceQrCheckInResponse:
    """
    Redeems a single-use QR attendance token to check in an active sanitation worker.
    - Authoritative server clock determines token expiry, check-in timestamp, and redemption time.
    - Validates token authenticity, single-use state, and 5-minute validity window.
    - Verifies worker is actively assigned to the muster point's ward.
    - Enforces daily check-in uniqueness (Asia/Kolkata workday).
    - Calculates distance using Haversine formula and flags EXCEPTION_PENDING if outside geofence.
    - Atomically marks the token as redeemed and creates the attendance record.
    """
    try:
        record, qr_token, distance, is_within = await redeem_qr_attendance(
            session=db,
            worker_id=current_user.id,
            raw_token=payload.qr_token,
            latitude=payload.latitude,
            longitude=payload.longitude,
            device_timestamp=payload.device_timestamp,
            accuracy_meters=payload.accuracy_meters,
        )
        await db.commit()
        await db.refresh(record)

        msg = (
            "Check-in verified within muster point geofence."
            if is_within
            else "Check-in recorded with exception (outside designated geofence). Supervisor review required."
        )

        return AttendanceQrCheckInResponse(
            attendance_id=record.id,
            worker_id=record.worker_id,
            ward_id=record.ward_id,
            muster_point_id=record.muster_point_id,
            attendance_date=record.attendance_date,
            check_in_at=record.check_in_at,
            status=record.status,
            distance_meters=distance,
            is_within_geofence=is_within,
            exception_reason=record.exception_reason,
            daily_schedule_id=record.daily_schedule_id,
            message=msg,
        )
    except InvalidQrTokenError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except ExpiredQrTokenError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except QrTokenAlreadyRedeemedError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except DuplicateAttendanceError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except WardAssignmentError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except WorkerIneligibleError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except MusterPointError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except InvalidCoordinateError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except InvalidAttendanceTimeError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during QR attendance redemption: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while processing attendance check-in.",
        )


@router.post(
    "/attendance/check-out",
    response_model=AttendanceCheckOutResponse,
    status_code=status.HTTP_200_OK,
    summary="Worker Shift Check-Out",
    description="Records end-of-shift check-out for the authenticated sanitation worker with GPS proximity verification.",
    dependencies=[Depends(check_out_rate_limiter)],
)
async def check_out(
    payload: AttendanceCheckOutRequest,
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER, UserRole.DRIVER)),
    db: AsyncSession = Depends(get_db),
) -> AttendanceCheckOutResponse:
    """
    Records end-of-shift check-out for the authenticated sanitation worker.
    - Worker identity is derived exclusively from the validated JWT token (current_user.id).
    - Checks out today's attendance record in Asia/Kolkata timezone.
    - Rejects duplicate check-outs, unrecorded check-ins, or mismatched wards.
    - Validates check-out coordinates against muster station geofence.
    - If outside geofence: status remains or transitions to EXCEPTION_PENDING.
    """
    server_now = utc_now()
    attendance_date = get_kolkata_workday_date(server_now)

    # Resolve ward_id and muster_point_id from today's attendance record if not provided in payload
    ward_id = payload.ward_id
    muster_point_id = payload.muster_point_id

    if ward_id is None or muster_point_id is None:
        stmt = (
            select(AttendanceRecord)
            .where(
                AttendanceRecord.worker_id == current_user.id,
                AttendanceRecord.attendance_date == attendance_date,
            )
        )
        res = await db.execute(stmt)
        today_record = res.scalars().first()
        if today_record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No attendance check-in found for worker on workday {attendance_date}.",
            )
        if ward_id is None:
            ward_id = today_record.ward_id
        if muster_point_id is None:
            muster_point_id = today_record.muster_point_id

    if muster_point_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Muster point could not be determined for check-out.",
        )

    try:
        record = await record_check_out(
            session=db,
            worker_id=current_user.id,
            ward_id=ward_id,
            muster_point_id=muster_point_id,
            latitude=payload.latitude,
            longitude=payload.longitude,
            check_out_time=server_now,
            accuracy_meters=payload.accuracy_meters,
        )
        if current_user.role == UserRole.DRIVER.value:
            veh_stmt = select(Vehicle).where(
                Vehicle.assigned_driver_id == current_user.id,
                Vehicle.status == VehicleStatus.ON_DUTY.value,
            )
            veh_res = await db.execute(veh_stmt)
            for assigned_vehicle in veh_res.scalars().all():
                assigned_vehicle.status = VehicleStatus.IDLE.value
                assigned_vehicle.updated_at = server_now
        await db.commit()
        await db.refresh(record)

        is_within = record.status != AttendanceStatus.EXCEPTION_PENDING.value or (
            record.exception_reason is not None and "Check-out outside geofence" not in record.exception_reason
        )

        msg = (
            "Check-out verified within muster point geofence."
            if is_within
            else "Check-out recorded outside designated geofence. Exception logged for supervisor review."
        )

        # Dispatch notification to worker
        hrs = (record.duration_minutes or 0) // 60
        mins = (record.duration_minutes or 0) % 60
        dur_str = f"{hrs}h {mins}m" if hrs else f"{mins}m"
        try:
            await create_notification(
                db=db,
                user_id=current_user.id,
                title="Shift Check-Out Recorded",
                message=f"You have checked out of your shift. Total duration recorded: {dur_str} ({record.duration_minutes or 0} mins).",
                notification_type="ATTENDANCE",
                related_entity_type="ATTENDANCE",
                related_entity_id=record.id,
            )
            await db.commit()
        except Exception as notif_err:
            logger.warning("Failed to dispatch check-out notification: %s", str(notif_err))

        return AttendanceCheckOutResponse(
            attendance_id=record.id,
            worker_id=record.worker_id,
            ward_id=record.ward_id,
            muster_point_id=record.muster_point_id,
            attendance_date=record.attendance_date,
            check_in_at=record.check_in_at,
            check_out_at=record.check_out_at,
            status=record.status,
            distance_meters=record.check_out_distance_meters,
            is_within_geofence=is_within,
            duration_minutes=record.duration_minutes,
            exception_reason=record.exception_reason,
            daily_schedule_id=record.daily_schedule_id,
            message=msg,
        )
    except AttendanceNotFoundError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except DuplicateCheckOutError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except MissingCheckInError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except WardAssignmentError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except WorkerIneligibleError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except MusterPointError as exc:
        await db.rollback()
        err_msg = str(exc)
        if "not found" in err_msg.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=err_msg)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)
    except InvalidCoordinateError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except InvalidAttendanceTimeError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during worker check-out: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while processing attendance check-out.",
        )


@router.get(
    "/wards/{ward_id}/attendance/daily",
    response_model=AttendanceDailyRosterResponse,
    status_code=status.HTTP_200_OK,
    summary="Supervisor Daily Attendance Roster",
    description="Fetches daily attendance records and exception summary for an administrative ward. Restricted to Municipal Admins and assigned Ward Supervisors.",
    dependencies=[Depends(roster_rate_limiter)],
)
async def get_daily_roster(
    ward_id: uuid.UUID,
    attendance_date: Optional[date] = Query(
        default=None,
        description="Workday date (YYYY-MM-DD). Defaults to current date in Asia/Kolkata.",
    ),
    limit: Optional[int] = Query(
        default=100,
        ge=1,
        le=500,
        description="Maximum records to return.",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Number of records to skip.",
    ),
    current_user: User = Depends(require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> AttendanceDailyRosterResponse:
    """
    Retrieves the daily attendance roster for a ward.
    - Enforces ward-level authorization for supervisors (HTTP 403 if unassigned).
    - Defaults to current date in Asia/Kolkata if not specified.
    - Returns summary counts (total, present, pending exceptions, rejected) and record details.
    - Eagerly loads worker and muster point relationships to eliminate N+1 queries.
    """
    await verify_ward_access(user=current_user, ward_id=ward_id, db=db)

    target_date = attendance_date if attendance_date is not None else get_kolkata_workday_date(utc_now())

    records, total_count, present_count, exception_pending_count, rejected_count = await get_daily_attendance_roster(
        session=db,
        ward_id=ward_id,
        attendance_date=target_date,
        limit=limit,
        offset=offset,
    )

    items = []
    for r in records:
        worker_email = r.worker.email if r.worker else None
        worker_name = r.worker.full_name if r.worker else None
        official_id = r.worker.official_id if r.worker else None
        mp_name = r.muster_point.name if r.muster_point else None
        items.append(
            AttendanceDailyItemResponse(
                id=r.id,
                worker_id=r.worker_id,
                worker_email=worker_email,
                worker_name=worker_name,
                official_id=official_id,
                ward_id=r.ward_id,
                muster_point_id=r.muster_point_id,
                muster_point_name=mp_name,
                attendance_date=r.attendance_date,
                check_in_at=r.check_in_at,
                check_out_at=r.check_out_at,
                status=r.status,
                duration_minutes=r.duration_minutes,
                check_in_distance_meters=r.check_in_distance_meters,
                check_out_distance_meters=r.check_out_distance_meters,
                check_in_accuracy_meters=r.check_in_accuracy_meters,
                check_out_accuracy_meters=r.check_out_accuracy_meters,
                exception_reason=r.exception_reason,
                reviewed_by=r.reviewed_by,
                reviewed_at=r.reviewed_at,
                review_notes=r.review_notes,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
        )

    return AttendanceDailyRosterResponse(
        ward_id=ward_id,
        attendance_date=target_date,
        total_count=total_count,
        present_count=present_count,
        exception_pending_count=exception_pending_count,
        rejected_count=rejected_count,
        records=items,
    )


@router.post(
    "/attendance/{record_id}/review",
    response_model=AttendanceReviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Review Attendance Exception",
    description="Resolves a pending attendance exception (approves to PRESENT or rejects to REJECTED). Restricted to Municipal Admins and assigned Ward Supervisors.",
    dependencies=[Depends(review_rate_limiter)],
)
async def review_attendance(
    record_id: uuid.UUID,
    payload: AttendanceReviewRequest,
    current_user: User = Depends(require_roles(UserRole.WARD_SUPERVISOR, UserRole.MUNICIPAL_ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> AttendanceReviewResponse:
    """
    Reviews a pending attendance exception record.
    - Requires WARD_SUPERVISOR or MUNICIPAL_ADMIN.
    - Enforces ward-level authorization for supervisors (HTTP 403 if unassigned).
    - Requires record to be in EXCEPTION_PENDING status (HTTP 409 if already resolved).
    - Row-level locking (with_for_update) prevents concurrent conflicting reviews.
    - Action 'APPROVE' sets status to PRESENT.
    - Action 'REJECT' sets status to REJECTED and requires review_notes.
    - Records reviewer ID, review timestamp, and notes.
    """
    # 1. Fetch record first to determine ward_id for ward access check
    stmt_check = select(AttendanceRecord).where(AttendanceRecord.id == record_id)
    res_check = await db.execute(stmt_check)
    record_peek = res_check.scalars().first()

    if record_peek is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Attendance record with id '{record_id}' not found.",
        )

    # 2. Ward-level authorization check
    await verify_ward_access(user=current_user, ward_id=record_peek.ward_id, db=db)

    # 3. Check reviewable state
    if record_peek.status != AttendanceStatus.EXCEPTION_PENDING.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Attendance record '{record_id}' is not in reviewable state. Current status is '{record_peek.status}'.",
        )

    # 4. Rejection note validation
    if payload.action == AttendanceReviewAction.REJECT and (not payload.review_notes or not payload.review_notes.strip()):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Review notes explaining the reason for rejection are mandatory when rejecting an attendance exception.",
        )

    # 5. Execute atomic review with row-level locking
    try:
        previous_status = record_peek.status
        updated_record = await review_attendance_record(
            session=db,
            record_id=record_id,
            reviewer_id=current_user.id,
            action=payload.action.value,
            review_notes=payload.review_notes,
        )
        await db.commit()
        await db.refresh(updated_record)

        msg = (
            "Attendance exception approved. Status updated to PRESENT."
            if updated_record.status == AttendanceStatus.PRESENT.value
            else "Attendance exception rejected. Status updated to REJECTED."
        )

        try:
            action_title = "Approved" if payload.action == AttendanceReviewAction.APPROVE else "Rejected"
            action_verb = "approved" if payload.action == AttendanceReviewAction.APPROVE else "rejected"
            await create_notification(
                db=db,
                user_id=updated_record.worker_id,
                title=f"Attendance Exception {action_title}",
                message=f"Your attendance exception for {updated_record.attendance_date} has been {action_verb} by your supervisor.{f' Note: {payload.review_notes}' if payload.review_notes else ''}",
                notification_type="ATTENDANCE_REVIEW",
                related_entity_type="ATTENDANCE",
                related_entity_id=updated_record.id,
            )
            await db.commit()
        except Exception as notif_err:
            logger.warning("Failed to dispatch attendance review notification: %s", str(notif_err))

        return AttendanceReviewResponse(
            attendance_id=updated_record.id,
            worker_id=updated_record.worker_id,
            ward_id=updated_record.ward_id,
            attendance_date=updated_record.attendance_date,
            previous_status=previous_status,
            new_status=updated_record.status,
            reviewed_by=updated_record.reviewed_by,
            reviewed_at=updated_record.reviewed_at,
            review_notes=updated_record.review_notes,
            message=msg,
        )
    except AttendanceNotFoundError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AttendanceNotReviewableError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during attendance review: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while processing attendance review.",
        )



# --- Email OTP Attendance Endpoints & Today's Attendance ---

from app.services.otp_service import otp_manager
from app.services.daily_schedule_service import (
    evaluate_daily_check_in_window,
    find_user_daily_schedules_for_date,
    get_shift_interval_datetimes,
    resolve_applicable_daily_schedule,
    resolve_unambiguous_schedule_for_attendance,
)
from app.services.attendance_service import (
    calculate_haversine_distance_meters,
    extract_point_coordinates,
    record_check_in,
)
from app.models.ward import Ward, UserWardAssignment
from app.models.attendance import MusterPoint
from app.schemas.attendance import (
    AttendanceOtpIssueResponse,
    AttendanceOtpVerifyRequest,
    AttendanceOtpVerifyResponse,
    AttendanceOtpCheckInRequest,
    WorkerAssignmentResponse,
)


def select_preferred_muster_point(muster_points: list[MusterPoint]) -> Optional[MusterPoint]:
    """
    Deterministically selects the active muster station for a ward.
    When PILOT_ACTIVE is enabled and multiple active stations exist, prefers the active
    station nearest to the configured pilot center (PILOT_CENTER_LAT, PILOT_CENTER_LON),
    breaking ties deterministically by name and UUID.
    """
    if not muster_points:
        return None
    if len(muster_points) == 1:
        return muster_points[0]

    use_pilot_center = bool(getattr(settings, "PILOT_ACTIVE", False))
    pilot_lat = getattr(settings, "PILOT_CENTER_LAT", None)
    pilot_lon = getattr(settings, "PILOT_CENTER_LON", None)

    def _sort_key(mp: MusterPoint) -> tuple[float, str, str]:
        dist = 0.0
        if use_pilot_center and pilot_lat is not None and pilot_lon is not None:
            try:
                mp_lat, mp_lon = extract_point_coordinates(mp.location)
                dist = calculate_haversine_distance_meters(float(pilot_lat), float(pilot_lon), mp_lat, mp_lon)
            except Exception:
                dist = float("inf")
        return (dist, (mp.name or "").lower(), str(mp.id))

    return min(muster_points, key=_sort_key)


def _classify_sanitized_email_failure(email_provider: str, delivery_detail: str) -> Tuple[str, str]:
    """
    Maps internal sanitized email provider failures to a non-sensitive diagnostic category
    and safe user-facing hint without exposing tokens, credentials, or raw provider payloads.
    """
    detail_lower = (delivery_detail or "").lower()
    if email_provider == "gmail_api" or "gmail" in detail_lower:
        if "token refresh failed" in detail_lower or "missing access_token" in detail_lower:
            return (
                "gmail_oauth_refresh_failed",
                " (Gmail OAuth refresh token is invalid, revoked, or expired)",
            )
        if "connection failed" in detail_lower:
            return ("gmail_api_connection_failed", " (Gmail API network connection failed)")
        return ("gmail_api_rejected", " (Gmail API rejected the message)")
    if email_provider == "brevo" or "brevo" in detail_lower:
        if "connection failed" in detail_lower:
            return ("brevo_connection_failed", " (Brevo API network connection failed)")
        return ("brevo_rejected", " (Brevo API rejected the message)")
    if email_provider == "resend" or "resend" in detail_lower:
        if "connection failed" in detail_lower:
            return ("resend_connection_failed", " (Resend API network connection failed)")
        return ("resend_rejected", " (Resend API rejected the message)")
    if email_provider == "smtp" or "smtp" in detail_lower:
        return ("smtp_delivery_failed", " (SMTP mail server connection or authentication failed)")
    return ("email_provider_failed", "")


async def _validate_attendance_schedule_for_otp(
    db: AsyncSession,
    user_id: uuid.UUID,
    today: date,
    daily_sched: Optional[DailyWorkSchedule] = None,
) -> Tuple[Optional[uuid.UUID], Optional[str]]:
    """
    Validates today's assigned DailyWorkSchedule (single source of truth) and
    enforces the strict server-side half-open 30-minute check-in window in Asia/Kolkata:
      start_dt <= now_ist < start_dt + 30 minutes
    Legacy recurring WorkerSchedule settings can no longer block or override attendance.
    """
    resolved_daily = daily_sched or await resolve_applicable_daily_schedule(db, user_id, today)

    if resolved_daily is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No published daily shift is assigned to you for today. Please contact your Ward Supervisor.",
        )

    window_state, window_msg, _open_dt, _close_dt = evaluate_daily_check_in_window(
        resolved_daily, get_kolkata_now()
    )
    if window_state != "OPEN":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=window_msg,
        )
    return None, None


@router.post(
    "/attendance/otp/request",
    response_model=AttendanceOtpIssueResponse,
    status_code=status.HTTP_200_OK,
    summary="Request Attendance Email OTP",
    description="Dispatches a secure, single-use 6-digit OTP to the authenticated worker's registered email.",
)
async def request_attendance_otp(
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER, UserRole.DRIVER)),
    db: Optional[AsyncSession] = Depends(get_db),
) -> AttendanceOtpIssueResponse:
    if isinstance(db, AsyncSession):
        today = get_kolkata_today()
        # 1. Reject if already checked in today
        stmt_dup = select(AttendanceRecord).where(
            AttendanceRecord.worker_id == current_user.id,
            AttendanceRecord.attendance_date == today,
        )
        res_dup = await db.execute(stmt_dup)
        if res_dup.scalars().first() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Attendance already recorded for today ({today}). Duplicate check-in is not permitted.",
            )

        # 2. Check-in window validation against active DailyWorkSchedule or recurring WorkerSchedule
        await _validate_attendance_schedule_for_otp(db, current_user.id, today)

    try:
        challenge_id, expires_in, raw_otp = otp_manager.request_otp(
            worker_id=current_user.id,
            worker_email=current_user.email,
        )

        # Enforce strict server-side environment boundary:
        # dev_otp is ONLY disclosed when running in local development mode.
        # In production or staging environments, dev_otp is strictly None (null in JSON).
        app_env_lower = (getattr(settings, "APP_ENV", "") or "").lower().strip()
        is_dev_mode = (
            app_env_lower == "development" or getattr(settings, "APP_DEBUG", False) is True
        ) and app_env_lower not in ("production", "staging", "prod")

        from app.services.email_service import resolve_email_provider, send_attendance_otp_email

        dev_otp_val = raw_otp if is_dev_mode else None
        smtp_host = (getattr(settings, "SMTP_HOST", None) or "").strip()
        email_provider = resolve_email_provider()

        if not is_dev_mode and email_provider is None:
            otp_manager.invalidate_challenge(challenge_id, current_user.id)
            logger.error("No email provider configured (EMAIL_PROVIDER / GMAIL_CLIENT_ID / BREVO_API_KEY / SMTP_HOST / RESEND_API_KEY) in non-development environment (%s).", app_env_lower or "unknown")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Email verification service is not configured. Please contact your supervisor.",
            )

        delivery_status = "LOCAL_DEV_SIMULATED"
        if email_provider is not None:
            try:
                import asyncio
                # Await delivery with strict timeout to prevent false positives
                smtp_success, delivery_detail = await asyncio.wait_for(
                    send_attendance_otp_email(current_user.email, raw_otp),
                    timeout=10.0,
                )
                if smtp_success:
                    if email_provider == "gmail_api":
                        delivery_status = "DISPATCHED_SMTP_GMAIL_API"
                    elif email_provider == "brevo":
                        delivery_status = "DISPATCHED_SMTP_BREVO"
                    elif email_provider == "resend":
                        delivery_status = "DISPATCHED_SMTP_RESEND"
                    else:
                        delivery_status = f"DISPATCHED_SMTP_{smtp_host}"
                else:
                    otp_manager.invalidate_challenge(challenge_id, current_user.id)
                    failure_category, safe_hint = _classify_sanitized_email_failure(
                        email_provider, delivery_detail
                    )
                    logger.warning(
                        "Email dispatch failed for user %s [provider=%s category=%s]: %s",
                        current_user.id,
                        email_provider,
                        failure_category,
                        delivery_detail,
                    )
                    delivery_status = (
                        "EMAIL_DELIVERY_FAILED"
                        if email_provider in ("gmail_api", "brevo", "resend")
                        else "SMTP_FAILED"
                    )
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=f"Unable to deliver verification code via email server{safe_hint}. Please notify your supervisor or try again.",
                    )
            except asyncio.TimeoutError:
                otp_manager.invalidate_challenge(challenge_id, current_user.id)
                logger.warning("Email delivery timed out after 10s for user %s", current_user.id)
                delivery_status = "SMTP_TIMEOUT"
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail="Email delivery timed out. Please try again or notify your supervisor.",
                )
            except HTTPException:
                raise
            except Exception as e:
                otp_manager.invalidate_challenge(challenge_id, current_user.id)
                logger.warning("Unexpected error during email dispatch: %s", type(e).__name__)
                delivery_status = "SMTP_FAILED"
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Email delivery service encountered an unexpected error. Please retry.",
                )

        msg = (
            f"Verification code sent to {current_user.email}."
            if delivery_status.startswith("DISPATCHED")
            else f"Verification code generated for {current_user.email} (SMTP unconfigured in development environment)."
        )

        return AttendanceOtpIssueResponse(
            challenge_id=challenge_id,
            expires_in_seconds=expires_in,
            worker_email=current_user.email,
            message=msg,
            delivery_status=delivery_status,
            dev_otp=dev_otp_val,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
    except Exception as exc:
        logger.error("Failed to dispatch attendance OTP: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not dispatch verification code. Please try again.",
        )


@router.post(
    "/attendance/otp/verify",
    response_model=AttendanceOtpVerifyResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify Attendance Email OTP",
    description="Validates the entered 6-digit OTP code against the worker's active challenge.",
)
async def verify_attendance_otp(
    payload: AttendanceOtpVerifyRequest,
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER, UserRole.DRIVER)),
) -> AttendanceOtpVerifyResponse:
    is_valid, msg, _ = otp_manager.verify_otp_detailed(
        challenge_id=payload.challenge_id,
        worker_id=current_user.id,
        entered_otp=payload.otp,
    )
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )
    return AttendanceOtpVerifyResponse(
        challenge_id=payload.challenge_id,
        verified=True,
        message=msg,
    )


@router.post(
    "/attendance/otp-check-in",
    response_model=AttendanceQrCheckInResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Complete Attendance Check-In via Verified OTP & GPS",
    description="Submits attendance check-in verified by Email OTP and device GPS proximity to assigned muster station.",
)
async def otp_check_in(
    payload: AttendanceOtpCheckInRequest,
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER, UserRole.DRIVER)),
    db: AsyncSession = Depends(get_db),
) -> AttendanceQrCheckInResponse:
    # 1. Validate and redeem OTP challenge
    if not otp_manager.validate_and_redeem(payload.challenge_id, current_user.id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Attendance verification session is invalid, unverified, or expired.",
        )

    # 2. Resolve ward and muster point
    ward_id = payload.ward_id
    muster_point_id = payload.muster_point_id

    today = get_kolkata_today()
    daily_sched = await resolve_applicable_daily_schedule(db, current_user.id, today)

    if ward_id is None or muster_point_id is None:
        # Find worker's active ward assignment
        stmt_assign = select(UserWardAssignment).where(
            UserWardAssignment.user_id == current_user.id,
            UserWardAssignment.revoked_at.is_(None),
        )
        res_assign = await db.execute(stmt_assign)
        assign = res_assign.scalars().first()

        if assign is not None:
            ward_id = ward_id or assign.ward_id
        elif daily_sched is not None and ward_id is None:
            ward_id = daily_sched.ward_id

        if (
            ward_id is not None
            and muster_point_id is None
            and daily_sched is not None
            and daily_sched.ward_id == ward_id
            and daily_sched.muster_point_id is not None
        ):
            stmt_sched_mp = select(MusterPoint).where(
                MusterPoint.id == daily_sched.muster_point_id,
                MusterPoint.ward_id == ward_id,
                MusterPoint.is_active.is_(True),
            )
            res_sched_mp = await db.execute(stmt_sched_mp)
            sched_mp = res_sched_mp.scalars().first()
            if sched_mp is not None:
                muster_point_id = sched_mp.id

        if ward_id is not None and muster_point_id is None:
            stmt_mp = (
                select(MusterPoint)
                .where(
                    MusterPoint.ward_id == ward_id,
                    MusterPoint.is_active.is_(True),
                )
                .order_by(MusterPoint.name.asc(), MusterPoint.id.asc())
            )
            res_mp = await db.execute(stmt_mp)
            mp = select_preferred_muster_point(list(res_mp.scalars().all()))
            if mp is not None:
                muster_point_id = mp.id

    if ward_id is None or muster_point_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active ward assignment or muster station found for this worker.",
        )

    # 2b. Check schedule and attendance window
    schedule_id, additional_exception = await _validate_attendance_schedule_for_otp(
        db=db,
        user_id=current_user.id,
        today=today,
        daily_sched=daily_sched,
    )

    # 3. Record attendance using authoritative core service
    try:
        linked_daily_sched = (
            daily_sched
            if (daily_sched is not None and daily_sched.ward_id == ward_id)
            else None
        )
        record = await record_check_in(
            session=db,
            worker_id=current_user.id,
            ward_id=ward_id,
            muster_point_id=muster_point_id,
            latitude=payload.latitude,
            longitude=payload.longitude,
            check_in_time=utc_now(),
            accuracy_meters=payload.accuracy_meters,
            schedule_id=schedule_id,
            additional_exception=additional_exception,
            daily_schedule_id=linked_daily_sched.id if linked_daily_sched is not None else None,
        )
        if linked_daily_sched is not None and linked_daily_sched.status == DailyScheduleStatus.PUBLISHED.value:
            linked_daily_sched.status = DailyScheduleStatus.IN_PROGRESS.value
            linked_daily_sched.started_at = utc_now()
        await db.commit()
        await db.refresh(record)

        is_within = record.status == AttendanceStatus.PRESENT.value
        msg = (
            "Check-in verified within muster point geofence."
            if is_within
            else "Check-in recorded with exception (outside designated geofence or late). Supervisor review required."
        )

        # Notify worker
        try:
            status_desc = "On-time" if is_within else "Exception Pending Review"
            await create_notification(
                db=db,
                user_id=current_user.id,
                title=f"Attendance Recorded ({status_desc})",
                message=f"Check-in recorded at {format_12hr(get_kolkata_now().strftime('%H:%M'))} IST. Status: {record.status}." + (f" Exception: {record.exception_reason}" if record.exception_reason else ""),
                notification_type="ATTENDANCE",
                related_entity_type="ATTENDANCE",
                related_entity_id=record.id,
            )

            # If exception, notify ward supervisor(s)
            if record.status == AttendanceStatus.EXCEPTION_PENDING.value:
                stmt_sups = (
                    select(UserWardAssignment.user_id)
                    .join(User, UserWardAssignment.user_id == User.id)
                    .where(
                        UserWardAssignment.ward_id == ward_id,
                        UserWardAssignment.revoked_at.is_(None),
                        User.role == UserRole.WARD_SUPERVISOR.value,
                    )
                )
                res_sups = await db.execute(stmt_sups)
                for sup_id in res_sups.scalars().all():
                    await create_notification(
                        db=db,
                        user_id=sup_id,
                        title="Attendance Exception Pending Review",
                        message=f"Worker {current_user.full_name or current_user.email} flagged an attendance exception: {record.exception_reason}",
                        notification_type="ATTENDANCE_EXCEPTION",
                        related_entity_type="ATTENDANCE",
                        related_entity_id=record.id,
                    )
            await db.commit()
        except Exception as notif_err:
            logger.warning("Failed to dispatch attendance notification: %s", str(notif_err))

        return AttendanceQrCheckInResponse(
            attendance_id=record.id,
            worker_id=record.worker_id,
            ward_id=record.ward_id,
            muster_point_id=record.muster_point_id,
            attendance_date=record.attendance_date,
            check_in_at=record.check_in_at,
            status=record.status,
            distance_meters=record.check_in_distance_meters,
            is_within_geofence=is_within,
            exception_reason=record.exception_reason,
            daily_schedule_id=record.daily_schedule_id,
            message=msg,
        )
    except DuplicateAttendanceError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except WardAssignmentError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except WorkerIneligibleError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except MusterPointError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except InvalidCoordinateError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error in OTP check-in: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while recording attendance.",
        )


@router.get(
    "/attendance/today",
    response_model=Optional[AttendanceDailyItemResponse],
    status_code=status.HTTP_200_OK,
    summary="Worker's Today Attendance Record",
    description="Returns the authenticated worker's attendance record for the current workday.",
)
async def get_worker_today_attendance(
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER, UserRole.DRIVER)),
    db: AsyncSession = Depends(get_db),
) -> Optional[AttendanceDailyItemResponse]:
    today = get_kolkata_workday_date(utc_now())
    stmt = (
        select(AttendanceRecord)
        .where(
            AttendanceRecord.worker_id == current_user.id,
            AttendanceRecord.attendance_date == today,
        )
    )
    res = await db.execute(stmt)
    record = res.scalars().first()

    if not record:
        return None

    mp_name = None
    if record.muster_point_id:
        stmt_mp = select(MusterPoint.name).where(MusterPoint.id == record.muster_point_id)
        res_mp = await db.execute(stmt_mp)
        mp_name = res_mp.scalars().first()

    daily_sched_id = record.daily_schedule_id
    daily_sched_status = None
    daily_sched_ends_at = None
    linked_ds = None
    if record.daily_schedule_id is not None:
        stmt_ds = select(DailyWorkSchedule).where(DailyWorkSchedule.id == record.daily_schedule_id)
        res_ds = await db.execute(stmt_ds)
        linked_ds = res_ds.scalars().first()
    else:
        candidates = await find_user_daily_schedules_for_date(
            db=db,
            user_id=current_user.id,
            target_date=record.attendance_date,
        )
        linked_ds = resolve_unambiguous_schedule_for_attendance(
            candidates,
            ward_id=record.ward_id,
            muster_point_id=record.muster_point_id,
        )
        if linked_ds is not None:
            daily_sched_id = linked_ds.id

    if linked_ds is not None:
        daily_sched_status = linked_ds.status
        _, daily_sched_ends_at = get_shift_interval_datetimes(
            linked_ds.work_date,
            linked_ds.shift_start_time,
            linked_ds.shift_end_time,
        )

    return AttendanceDailyItemResponse(
        id=record.id,
        worker_id=record.worker_id,
        worker_email=current_user.email,
        worker_name=current_user.full_name,
        official_id=current_user.official_id,
        ward_id=record.ward_id,
        muster_point_id=record.muster_point_id,
        muster_point_name=mp_name,
        attendance_date=record.attendance_date,
        check_in_at=record.check_in_at,
        check_out_at=record.check_out_at,
        status=record.status,
        duration_minutes=record.duration_minutes,
        check_in_distance_meters=record.check_in_distance_meters,
        check_out_distance_meters=record.check_out_distance_meters,
        check_in_accuracy_meters=record.check_in_accuracy_meters,
        check_out_accuracy_meters=record.check_out_accuracy_meters,
        exception_reason=record.exception_reason,
        reviewed_by=record.reviewed_by,
        reviewed_at=record.reviewed_at,
        review_notes=record.review_notes,
        daily_schedule_id=daily_sched_id,
        daily_schedule_status=daily_sched_status,
        daily_schedule_ends_at=daily_sched_ends_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


@router.get(
    "/attendance/worker-assignment",
    response_model=WorkerAssignmentResponse,
    status_code=status.HTTP_200_OK,
    summary="Worker Assignment & Muster Station Information",
    description="Returns the active ward and muster point assigned to the authenticated worker.",
)
async def get_worker_assignment(
    current_user: User = Depends(require_roles(UserRole.SANITATION_WORKER, UserRole.DRIVER)),
    db: AsyncSession = Depends(get_db),
) -> WorkerAssignmentResponse:
    stmt = (
        select(UserWardAssignment, Ward)
        .join(Ward, UserWardAssignment.ward_id == Ward.id)
        .where(
            UserWardAssignment.user_id == current_user.id,
            UserWardAssignment.revoked_at.is_(None),
        )
    )
    res = await db.execute(stmt)
    row = res.first()

    ward_id = None
    ward_number = None
    ward_name = None
    mp_id = None
    mp_name = None
    radius = None

    if row:
        assignment, ward = row
        ward_id = ward.id
        ward_name = getattr(ward, "display_name", None) or getattr(ward, "name", None)
        ward_number = None
        if getattr(ward, "ward_code", None):
            import re
            m = re.search(r"\d+", str(ward.ward_code))
            if m:
                try:
                    ward_number = int(m.group(0))
                except ValueError:
                    ward_number = None
        elif hasattr(ward, "number") and isinstance(ward.number, int):
            ward_number = ward.number

        stmt_mp = (
            select(MusterPoint)
            .where(
                MusterPoint.ward_id == ward.id,
                MusterPoint.is_active.is_(True),
            )
            .order_by(MusterPoint.name.asc(), MusterPoint.id.asc())
        )
        res_mp = await db.execute(stmt_mp)
        mp = select_preferred_muster_point(list(res_mp.scalars().all()))
        if mp:
            mp_id = mp.id
            mp_name = mp.name
            radius = mp.geofence_radius_meters

    return WorkerAssignmentResponse(
        worker_id=current_user.id,
        worker_email=current_user.email,
        ward_id=ward_id,
        ward_number=ward_number,
        ward_name=ward_name,
        muster_point_id=mp_id,
        muster_point_name=mp_name,
        geofence_radius_meters=radius,
    )
