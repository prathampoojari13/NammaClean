"""
Isolated unit tests for synchronizing Driver Duty (Vehicle.status) with
daily AttendanceRecord lifecycle (OTP/geofence check-in and check-out).
Run with: pytest --noconftest tests/test_driver_duty_attendance_sync.py
"""

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.api.deps import get_current_user
from app.api.v1.attendance import check_out
from app.api.v1.drivers import _build_driver_summary, start_driver_duty
from app.core.database import get_db
from app.main import app
from app.models.attendance import AttendanceRecord
from app.models.enums import AttendanceStatus, UserRole, UserStatus, VehicleStatus
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.attendance import AttendanceCheckOutRequest
from app.schemas.driver import DriverDutyStartRequest
from app.services.attendance_service import get_kolkata_workday_date


def _make_driver(ward_id: uuid.UUID | None = None) -> User:
    now = datetime.now(timezone.utc)
    return User(
        id=uuid.uuid4(),
        email="driver.sync.test@nammaclean.test",
        full_name="Test Driver",
        official_id="BBMP-DRV-901",
        password_hash="mock_hash",
        role=UserRole.DRIVER.value,
        status=UserStatus.ACTIVE.value,
        ward_id=ward_id or uuid.uuid4(),
        created_at=now,
        updated_at=now,
    )


def _make_vehicle(driver: User, status_val: str = VehicleStatus.IDLE.value) -> Vehicle:
    now = datetime.now(timezone.utc)
    return Vehicle(
        id=uuid.uuid4(),
        registration_number="KA-50-P-9001",
        vehicle_type="AUTO_TIPPER",
        assigned_ward_id=driver.ward_id,
        assigned_driver_id=driver.id,
        status=status_val,
        is_published=True,
        is_simulated=False,
        created_at=now,
        updated_at=now,
    )


def _make_attendance(
    driver: User,
    *,
    check_in_at: datetime | None,
    check_out_at: datetime | None = None,
    status_val: str = AttendanceStatus.PRESENT.value,
    exception_reason: str | None = None,
    check_out_distance_meters: float | None = None,
) -> AttendanceRecord:
    now = datetime.now(timezone.utc)
    return AttendanceRecord(
        id=uuid.uuid4(),
        worker_id=driver.id,
        ward_id=driver.ward_id or uuid.uuid4(),
        muster_point_id=uuid.uuid4(),
        attendance_date=get_kolkata_workday_date(now),
        check_in_at=check_in_at,
        check_out_at=check_out_at,
        status=status_val,
        exception_reason=exception_reason,
        check_out_distance_meters=check_out_distance_meters,
        created_at=now,
        updated_at=now,
    )


def _scalar_result(value):
    res = MagicMock()
    res.scalars.return_value.first.return_value = value
    return res


def _scalars_all_result(values):
    res = MagicMock()
    res.scalars.return_value.all.return_value = values
    return res


def test_1_start_duty_without_today_attendance_is_rejected():
    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(None)])
    fake_db.commit = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            start_driver_duty(
                payload=DriverDutyStartRequest(),
                current_user=driver,
                db=fake_db,
            )
        )

    assert exc_info.value.status_code == 409
    assert "Attendance check-in is required" in exc_info.value.detail
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_2_start_duty_after_checkout_is_rejected():
    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    now = datetime.now(timezone.utc)
    checked_out_att = _make_attendance(
        driver,
        check_in_at=now - timedelta(hours=6),
        check_out_at=now - timedelta(minutes=15),
    )

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(checked_out_att)])
    fake_db.commit = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            start_driver_duty(
                payload=DriverDutyStartRequest(),
                current_user=driver,
                db=fake_db,
            )
        )

    assert exc_info.value.status_code == 409
    assert "already checked out" in exc_info.value.detail
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_3_start_duty_with_valid_active_attendance_succeeds():
    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    now = datetime.now(timezone.utc)
    active_att = _make_attendance(driver, check_in_at=now - timedelta(minutes=10), check_out_at=None)

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(active_att)])
    fake_db.commit = AsyncMock()
    fake_db.refresh = AsyncMock()

    mock_summary = MagicMock()
    mock_summary.duty_status = "ON_DUTY"

    with patch("app.api.v1.drivers.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[])), \
         patch("app.api.v1.drivers.get_driver_me", new=AsyncMock(return_value=mock_summary)):
        resp = asyncio.run(
            start_driver_duty(
                payload=DriverDutyStartRequest(),
                current_user=driver,
                db=fake_db,
            )
        )

    assert vehicle.status == VehicleStatus.ON_DUTY.value
    assert resp.duty_status == "ON_DUTY"
    fake_db.commit.assert_awaited_once()


def test_4_geofenced_checkout_synchronizes_vehicle_to_idle():
    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.ON_DUTY.value)
    now = datetime.now(timezone.utc)
    checked_out_att = _make_attendance(
        driver,
        check_in_at=now - timedelta(hours=4),
        check_out_at=now,
        status_val=AttendanceStatus.PRESENT.value,
        check_out_distance_meters=18.4,
    )
    checked_out_att.duration_minutes = 240

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_scalars_all_result([vehicle]))
    fake_db.commit = AsyncMock()
    fake_db.refresh = AsyncMock()

    payload = AttendanceCheckOutRequest(
        latitude=13.1331,
        longitude=77.5685,
        accuracy_meters=12.0,
        ward_id=driver.ward_id,
        muster_point_id=checked_out_att.muster_point_id,
    )

    with patch("app.api.v1.attendance.record_check_out", new=AsyncMock(return_value=checked_out_att)), \
         patch("app.api.v1.attendance.create_notification", new=AsyncMock()):
        resp = asyncio.run(check_out(payload=payload, current_user=driver, db=fake_db))

    assert vehicle.status == VehicleStatus.IDLE.value
    assert resp.status == AttendanceStatus.PRESENT.value
    assert resp.is_within_geofence is True
    assert resp.check_out_at is not None


def test_5_summary_does_not_show_on_duty_after_checkout():
    driver = _make_driver()
    # Even if vehicle status is stale ON_DUTY, checked-out attendance prevents ON_DUTY in summary
    vehicle = _make_vehicle(driver, VehicleStatus.ON_DUTY.value)
    now = datetime.now(timezone.utc)
    checked_out_att = _make_attendance(
        driver,
        check_in_at=now - timedelta(hours=5),
        check_out_at=now - timedelta(minutes=20),
    )

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_scalar_result(checked_out_att))

    summary = asyncio.run(
        _build_driver_summary(
            driver=driver,
            vehicle=vehicle,
            ward_name="Ward 4",
            db=fake_db,
        )
    )

    assert summary.duty_status == "IDLE"
    assert summary.duty_status != "ON_DUTY"
    assert summary.duty_start_time is None


def test_6_unauthorized_roles_cannot_start_or_end_driver_duty():
    now = datetime.now(timezone.utc)
    non_driver = User(
        id=uuid.uuid4(),
        email="citizen@nammaclean.test",
        full_name="Citizen User",
        password_hash="mock_hash",
        role=UserRole.CITIZEN.value,
        status=UserStatus.ACTIVE.value,
        created_at=now,
        updated_at=now,
    )

    async def _override_user():
        return non_driver

    async def _override_db():
        yield MagicMock()

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        resp_start = client.post("/api/v1/drivers/me/duty/start", json={})
        resp_end = client.post("/api/v1/drivers/me/duty/end", json={})
        assert resp_start.status_code == 403
        assert resp_end.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_7_outside_geofence_checkout_preserves_exception_and_syncs_vehicle():
    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.ON_DUTY.value)
    now = datetime.now(timezone.utc)
    exception_att = _make_attendance(
        driver,
        check_in_at=now - timedelta(hours=3),
        check_out_at=now,
        status_val=AttendanceStatus.EXCEPTION_PENDING.value,
        exception_reason="Check-out outside geofence (420.5m from muster station)",
        check_out_distance_meters=420.5,
    )
    exception_att.duration_minutes = 180

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_scalars_all_result([vehicle]))
    fake_db.commit = AsyncMock()
    fake_db.refresh = AsyncMock()

    payload = AttendanceCheckOutRequest(
        latitude=13.1370,
        longitude=77.5710,
        accuracy_meters=25.0,
        ward_id=driver.ward_id,
        muster_point_id=exception_att.muster_point_id,
    )

    with patch("app.api.v1.attendance.record_check_out", new=AsyncMock(return_value=exception_att)), \
         patch("app.api.v1.attendance.create_notification", new=AsyncMock()):
        resp = asyncio.run(check_out(payload=payload, current_user=driver, db=fake_db))

    assert resp.status == AttendanceStatus.EXCEPTION_PENDING.value
    assert resp.is_within_geofence is False
    assert "outside designated geofence" in resp.message
    assert vehicle.status == VehicleStatus.IDLE.value


def test_8_summary_respects_idle_vehicle_even_with_active_checked_in_attendance():
    driver = _make_driver()
    idle_vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    on_duty_vehicle = _make_vehicle(driver, VehicleStatus.ON_DUTY.value)
    now = datetime.now(timezone.utc)
    active_att = _make_attendance(
        driver,
        check_in_at=now - timedelta(hours=1),
        check_out_at=None,
    )

    fake_db_idle = MagicMock()
    fake_db_idle.execute = AsyncMock(return_value=_scalar_result(active_att))
    summary_idle = asyncio.run(
        _build_driver_summary(
            driver=driver,
            vehicle=idle_vehicle,
            ward_name="Ward 4",
            db=fake_db_idle,
        )
    )
    assert summary_idle.duty_status == "IDLE"
    assert summary_idle.duty_start_time is None

    fake_db_active = MagicMock()
    fake_db_active.execute = AsyncMock(return_value=_scalar_result(active_att))
    summary_active = asyncio.run(
        _build_driver_summary(
            driver=driver,
            vehicle=on_duty_vehicle,
            ward_name="Ward 4",
            db=fake_db_active,
        )
    )
    assert summary_active.duty_status == "ON_DUTY"
    assert summary_active.duty_start_time == active_att.check_in_at


def _make_daily_schedule(
    driver: User,
    *,
    work_date_val=None,
    shift_start_time: str = "07:00",
    shift_end_time: str = "14:00",
    status_val: str = "PUBLISHED",
):
    from app.models.schedule import DailyWorkSchedule
    from app.services.schedule_service import get_kolkata_today

    return DailyWorkSchedule(
        id=uuid.uuid4(),
        ward_id=driver.ward_id or uuid.uuid4(),
        work_date=work_date_val or get_kolkata_today(),
        shift_start_time=shift_start_time,
        shift_end_time=shift_end_time,
        is_overnight=shift_end_time < shift_start_time,
        driver_id=driver.id,
        status=status_val,
    )


def test_9_start_duty_rejects_completed_linked_schedule():
    from app.models.enums import DailyScheduleStatus

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    sched = _make_daily_schedule(driver, status_val=DailyScheduleStatus.COMPLETED.value)
    active_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(hours=1), check_out_at=None)
    active_att.daily_schedule_id = sched.id

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(
        side_effect=[_scalar_result(vehicle), _scalar_result(active_att), _scalar_result(sched)]
    )
    fake_db.commit = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "ended" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_10_start_duty_rejects_cancelled_linked_schedule():
    from app.models.enums import DailyScheduleStatus

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    sched = _make_daily_schedule(driver, status_val=DailyScheduleStatus.CANCELLED.value)
    active_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(minutes=30), check_out_at=None)
    active_att.daily_schedule_id = sched.id

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(
        side_effect=[_scalar_result(vehicle), _scalar_result(active_att), _scalar_result(sched)]
    )
    fake_db.commit = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "cancelled" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_11_start_duty_rejects_expired_unreconciled_schedule():
    from app.models.enums import DailyScheduleStatus
    from app.services.schedule_service import KOLKATA_TZ, get_kolkata_today

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    today = get_kolkata_today()
    sched = _make_daily_schedule(
        driver,
        work_date_val=today,
        shift_start_time="07:00",
        shift_end_time="14:00",
        status_val=DailyScheduleStatus.IN_PROGRESS.value,
    )
    active_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(hours=4), check_out_at=None)
    active_att.daily_schedule_id = sched.id

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(
        side_effect=[_scalar_result(vehicle), _scalar_result(active_att), _scalar_result(sched)]
    )
    fake_db.commit = AsyncMock()

    after_shift_end = datetime(today.year, today.month, today.day, 18, 48, tzinfo=KOLKATA_TZ)
    with patch("app.api.v1.drivers.get_kolkata_now", return_value=after_shift_end):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "ended" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_12_start_duty_allows_valid_active_linked_schedule():
    from app.models.enums import DailyScheduleStatus
    from app.services.schedule_service import KOLKATA_TZ, get_kolkata_today

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    today = get_kolkata_today()
    sched = _make_daily_schedule(
        driver,
        work_date_val=today,
        shift_start_time="07:00",
        shift_end_time="14:00",
        status_val=DailyScheduleStatus.IN_PROGRESS.value,
    )
    active_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(minutes=10), check_out_at=None)
    active_att.daily_schedule_id = sched.id

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(
        side_effect=[_scalar_result(vehicle), _scalar_result(active_att), _scalar_result(sched)]
    )
    fake_db.commit = AsyncMock()
    fake_db.refresh = AsyncMock()

    during_shift = datetime(today.year, today.month, today.day, 9, 0, tzinfo=KOLKATA_TZ)
    mock_summary = MagicMock()
    mock_summary.duty_status = "ON_DUTY"
    with patch("app.api.v1.drivers.get_kolkata_now", return_value=during_shift), \
         patch("app.api.v1.drivers.get_driver_me", new=AsyncMock(return_value=mock_summary)):
        resp = asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert vehicle.status == VehicleStatus.ON_DUTY.value
    assert resp.duty_status == "ON_DUTY"
    fake_db.commit.assert_awaited_once()


def test_13_tomorrow_published_schedule_cannot_authorize_today_duty_start():
    from app.models.enums import DailyScheduleStatus
    from app.services.schedule_service import get_kolkata_today

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    tomorrow = get_kolkata_today() + timedelta(days=1)
    tomorrow_sched = _make_daily_schedule(
        driver,
        work_date_val=tomorrow,
        shift_start_time="08:00",
        shift_end_time="14:00",
        status_val=DailyScheduleStatus.PUBLISHED.value,
    )
    active_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(minutes=5), check_out_at=None)
    active_att.daily_schedule_id = tomorrow_sched.id

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(
        side_effect=[_scalar_result(vehicle), _scalar_result(active_att), _scalar_result(tomorrow_sched)]
    )
    fake_db.commit = AsyncMock()

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "future" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_14_unlinked_attendance_rejects_completed_schedule_today():
    from app.models.enums import DailyScheduleStatus

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    sched = _make_daily_schedule(driver, status_val=DailyScheduleStatus.COMPLETED.value)
    unlinked_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(hours=1), check_out_at=None)
    unlinked_att.daily_schedule_id = None

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(unlinked_att)])
    fake_db.commit = AsyncMock()

    with patch("app.api.v1.drivers.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[sched])):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "ended" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_15_unlinked_attendance_rejects_cancelled_schedule_today():
    from app.models.enums import DailyScheduleStatus

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    sched = _make_daily_schedule(driver, status_val=DailyScheduleStatus.CANCELLED.value)
    unlinked_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(minutes=20), check_out_at=None)
    unlinked_att.daily_schedule_id = None

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(unlinked_att)])
    fake_db.commit = AsyncMock()

    with patch("app.api.v1.drivers.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[sched])):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "cancelled" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_16_unlinked_attendance_rejects_expired_unreconciled_schedule():
    from app.models.enums import DailyScheduleStatus
    from app.services.schedule_service import KOLKATA_TZ, get_kolkata_today

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    today = get_kolkata_today()
    sched = _make_daily_schedule(
        driver,
        work_date_val=today,
        shift_start_time="07:00",
        shift_end_time="14:00",
        status_val=DailyScheduleStatus.IN_PROGRESS.value,
    )
    unlinked_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(hours=3), check_out_at=None)
    unlinked_att.daily_schedule_id = None

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(unlinked_att)])
    fake_db.commit = AsyncMock()

    after_end = datetime(today.year, today.month, today.day, 18, 48, tzinfo=KOLKATA_TZ)
    with patch("app.api.v1.drivers.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[sched])), \
         patch("app.api.v1.drivers.get_kolkata_now", return_value=after_end):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db))

    assert exc_info.value.status_code == 409
    assert "ended" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value
    fake_db.commit.assert_not_awaited()


def test_17_unlinked_attendance_allows_single_active_shift_and_blocks_ambiguous_multi_shift():
    from app.models.enums import DailyScheduleStatus
    from app.services.schedule_service import KOLKATA_TZ, get_kolkata_today

    driver = _make_driver()
    vehicle = _make_vehicle(driver, VehicleStatus.IDLE.value)
    today = get_kolkata_today()
    active_sched = _make_daily_schedule(
        driver,
        work_date_val=today,
        shift_start_time="07:00",
        shift_end_time="14:00",
        status_val=DailyScheduleStatus.IN_PROGRESS.value,
    )
    completed_sched = _make_daily_schedule(
        driver,
        work_date_val=today,
        shift_start_time="06:00",
        shift_end_time="12:00",
        status_val=DailyScheduleStatus.COMPLETED.value,
    )
    unlinked_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(minutes=15), check_out_at=None)
    unlinked_att.daily_schedule_id = None
    during_shift = datetime(today.year, today.month, today.day, 9, 0, tzinfo=KOLKATA_TZ)

    # Ambiguous (both same ward and no distinguishing muster point): must reject 409
    fake_db_amb = MagicMock()
    fake_db_amb.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(unlinked_att)])
    fake_db_amb.commit = AsyncMock()
    with patch("app.api.v1.drivers.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[completed_sched, active_sched])), \
         patch("app.api.v1.drivers.get_kolkata_now", return_value=during_shift):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db_amb))
    assert exc_info.value.status_code == 409
    assert "multiple shifts" in exc_info.value.detail.lower()
    assert vehicle.status == VehicleStatus.IDLE.value

    # Unambiguous single active shift: allowed
    fake_db_ok = MagicMock()
    fake_db_ok.execute = AsyncMock(side_effect=[_scalar_result(vehicle), _scalar_result(unlinked_att)])
    fake_db_ok.commit = AsyncMock()
    fake_db_ok.refresh = AsyncMock()
    mock_summary = MagicMock()
    mock_summary.duty_status = "ON_DUTY"
    with patch("app.api.v1.drivers.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[active_sched])), \
         patch("app.api.v1.drivers.get_kolkata_now", return_value=during_shift), \
         patch("app.api.v1.drivers.get_driver_me", new=AsyncMock(return_value=mock_summary)):
        resp = asyncio.run(start_driver_duty(payload=DriverDutyStartRequest(), current_user=driver, db=fake_db_ok))
    assert vehicle.status == VehicleStatus.ON_DUTY.value
    assert resp.duty_status == "ON_DUTY"


def test_18_today_attendance_resolves_unambiguous_metadata_and_avoids_ambiguity():
    from app.api.v1.attendance import get_worker_today_attendance
    from app.models.enums import DailyScheduleStatus

    driver = _make_driver()
    unlinked_att = _make_attendance(driver, check_in_at=datetime.now(timezone.utc) - timedelta(hours=1), check_out_at=None)
    unlinked_att.daily_schedule_id = None
    unlinked_att.check_in_distance_meters = 12.0
    unlinked_att.check_out_distance_meters = None
    unlinked_att.duration_minutes = None
    unlinked_att.check_in_accuracy_meters = 10.0
    unlinked_att.check_out_accuracy_meters = None
    unlinked_att.reviewed_by = None
    unlinked_att.reviewed_at = None
    unlinked_att.review_notes = None

    sched1 = _make_daily_schedule(driver, status_val=DailyScheduleStatus.COMPLETED.value)
    sched2 = _make_daily_schedule(driver, status_val=DailyScheduleStatus.PUBLISHED.value)

    # Unambiguous single schedule
    fake_db_single = MagicMock()
    fake_db_single.execute = AsyncMock(side_effect=[_scalar_result(unlinked_att), _scalar_result("BMSIT Depot")])
    with patch("app.api.v1.attendance.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[sched1])):
        out_single = asyncio.run(get_worker_today_attendance(current_user=driver, db=fake_db_single))
    assert out_single is not None
    assert out_single.daily_schedule_id == sched1.id
    assert out_single.daily_schedule_status == DailyScheduleStatus.COMPLETED.value
    assert out_single.daily_schedule_ends_at is not None

    # Ambiguous two schedules in same ward/muster -> must NOT fabricate metadata
    fake_db_amb = MagicMock()
    fake_db_amb.execute = AsyncMock(side_effect=[_scalar_result(unlinked_att), _scalar_result("BMSIT Depot")])
    with patch("app.api.v1.attendance.find_user_daily_schedules_for_date", new=AsyncMock(return_value=[sched1, sched2])):
        out_amb = asyncio.run(get_worker_today_attendance(current_user=driver, db=fake_db_amb))
    assert out_amb is not None
    assert out_amb.daily_schedule_id is None
    assert out_amb.daily_schedule_status is None
    assert out_amb.daily_schedule_ends_at is None
