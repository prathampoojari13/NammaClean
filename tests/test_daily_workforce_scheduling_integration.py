"""
PostgreSQL / PostGIS integration tests for Daily Workforce Scheduling and
automatic AttendanceRecord.daily_schedule_id linking.
"""

import uuid
from datetime import date, timedelta
from unittest.mock import patch

import pytest
import pytest_asyncio
from geoalchemy2.elements import WKTElement
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.core.security import create_access_token
from app.models.attendance import AttendanceRecord, MusterPoint
from app.models.enums import AttendanceStatus, DailyScheduleStatus, UserRole, UserStatus, VehicleStatus
from app.models.notification import Notification
from app.models.route import CollectionRoute
from app.models.schedule import DailyScheduleWorker, DailyWorkSchedule, WorkerSchedule
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.ward import UserWardAssignment, Ward
from app.services.schedule_service import get_kolkata_today


def _auth_header(user: User) -> dict[str, str]:
    token = create_access_token(subject=str(user.id))
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def scheduling_world():
    """
    Seeds two wards, supervisors, admin, drivers, sanitation workers, a citizen,
    vehicles, routes, and muster points in nammaclean_test_db, and cleans them
    up completely on teardown.
    """
    tag = uuid.uuid4().hex[:8]
    ward_a_id = uuid.uuid4()
    ward_b_id = uuid.uuid4()

    admin_id = uuid.uuid4()
    sup_a_id = uuid.uuid4()
    sup_b_id = uuid.uuid4()
    driver_1_id = uuid.uuid4()
    driver_2_id = uuid.uuid4()
    worker_1_id = uuid.uuid4()
    worker_2_id = uuid.uuid4()
    worker_3_id = uuid.uuid4()
    citizen_id = uuid.uuid4()

    vehicle_1_id = uuid.uuid4()
    vehicle_b_id = uuid.uuid4()
    route_1_id = uuid.uuid4()
    route_b_id = uuid.uuid4()
    muster_1_id = uuid.uuid4()
    muster_2_id = uuid.uuid4()
    muster_b_id = uuid.uuid4()

    all_user_ids = [
        admin_id,
        sup_a_id,
        sup_b_id,
        driver_1_id,
        driver_2_id,
        worker_1_id,
        worker_2_id,
        worker_3_id,
        citizen_id,
    ]

    async with AsyncSessionLocal() as session:
        ward_a = Ward(
            id=ward_a_id,
            ward_code=f"W-A-{tag}",
            display_name=f"Ward Alpha {tag}",
        )
        ward_b = Ward(
            id=ward_b_id,
            ward_code=f"W-B-{tag}",
            display_name=f"Ward Beta {tag}",
        )
        session.add_all([ward_a, ward_b])
        await session.flush()

        def _make_user(uid: uuid.UUID, role: UserRole, prefix: str, wid: uuid.UUID | None) -> User:
            return User(
                id=uid,
                email=f"{prefix}.{tag}@nammaclean.test",
                full_name=f"{prefix.title()} {tag}",
                official_id=f"ID-{prefix}-{tag}",
                password_hash="test_hash_not_used",
                role=role.value,
                status=UserStatus.ACTIVE.value,
                ward_id=wid,
            )

        admin = _make_user(admin_id, UserRole.MUNICIPAL_ADMIN, "admin", None)
        sup_a = _make_user(sup_a_id, UserRole.WARD_SUPERVISOR, "supa", ward_a_id)
        sup_b = _make_user(sup_b_id, UserRole.WARD_SUPERVISOR, "supb", ward_b_id)
        driver_1 = _make_user(driver_1_id, UserRole.DRIVER, "drv1", ward_a_id)
        driver_2 = _make_user(driver_2_id, UserRole.DRIVER, "drv2", ward_a_id)
        worker_1 = _make_user(worker_1_id, UserRole.SANITATION_WORKER, "wrk1", ward_a_id)
        worker_2 = _make_user(worker_2_id, UserRole.SANITATION_WORKER, "wrk2", ward_a_id)
        worker_3 = _make_user(worker_3_id, UserRole.SANITATION_WORKER, "wrk3", ward_a_id)
        citizen = _make_user(citizen_id, UserRole.CITIZEN, "cit", None)
        session.add_all([admin, sup_a, sup_b, driver_1, driver_2, worker_1, worker_2, worker_3, citizen])
        await session.flush()

        assignments = [
            UserWardAssignment(user_id=sup_a_id, ward_id=ward_a_id),
            UserWardAssignment(user_id=sup_b_id, ward_id=ward_b_id),
            UserWardAssignment(user_id=driver_1_id, ward_id=ward_a_id),
            UserWardAssignment(user_id=driver_2_id, ward_id=ward_a_id),
            UserWardAssignment(user_id=worker_1_id, ward_id=ward_a_id),
            UserWardAssignment(user_id=worker_2_id, ward_id=ward_a_id),
            UserWardAssignment(user_id=worker_3_id, ward_id=ward_a_id),
        ]
        session.add_all(assignments)

        vehicle_1 = Vehicle(
            id=vehicle_1_id,
            registration_number=f"KA-50-T-{tag[:4].upper()}",
            vehicle_type="AUTO_TIPPER",
            status=VehicleStatus.IDLE.value,
            assigned_ward_id=ward_a_id,
            is_published=True,
            is_simulated=False,
        )
        vehicle_b = Vehicle(
            id=vehicle_b_id,
            registration_number=f"KA-50-B-{tag[:4].upper()}",
            vehicle_type="COMPACTOR_TRUCK",
            status=VehicleStatus.IDLE.value,
            assigned_ward_id=ward_b_id,
            is_published=True,
            is_simulated=False,
        )
        session.add_all([vehicle_1, vehicle_b])

        route_1 = CollectionRoute(
            id=route_1_id,
            ward_id=ward_a_id,
            name=f"Route Alpha {tag}",
            route_code=f"RA-{tag}",
            route_path=WKTElement("LINESTRING(77.5680 13.1330, 77.5690 13.1340)", srid=4326),
            is_active=True,
            is_published=True,
            is_simulated=False,
        )
        route_b = CollectionRoute(
            id=route_b_id,
            ward_id=ward_b_id,
            name=f"Route Beta {tag}",
            route_code=f"RB-{tag}",
            route_path=WKTElement("LINESTRING(77.5780 13.1430, 77.5790 13.1440)", srid=4326),
            is_active=True,
            is_published=True,
            is_simulated=False,
        )
        session.add_all([route_1, route_b])

        muster_1 = MusterPoint(
            id=muster_1_id,
            ward_id=ward_a_id,
            name=f"Muster One {tag}",
            location=WKTElement("POINT(77.5685 13.1331)", srid=4326),
            geofence_radius_meters=150,
            is_active=True,
        )
        muster_2 = MusterPoint(
            id=muster_2_id,
            ward_id=ward_a_id,
            name=f"Muster Two {tag}",
            location=WKTElement("POINT(77.5750 13.1400)", srid=4326),
            geofence_radius_meters=150,
            is_active=True,
        )
        muster_b = MusterPoint(
            id=muster_b_id,
            ward_id=ward_b_id,
            name=f"Muster Beta {tag}",
            location=WKTElement("POINT(77.5850 13.1500)", srid=4326),
            geofence_radius_meters=150,
            is_active=True,
        )
        session.add_all([muster_1, muster_2, muster_b])
        await session.commit()

    world = {
        "ward_a": ward_a,
        "ward_b": ward_b,
        "admin": admin,
        "sup_a": sup_a,
        "sup_b": sup_b,
        "driver_1": driver_1,
        "driver_2": driver_2,
        "worker_1": worker_1,
        "worker_2": worker_2,
        "worker_3": worker_3,
        "citizen": citizen,
        "vehicle_1": vehicle_1,
        "vehicle_b": vehicle_b,
        "route_1": route_1,
        "route_b": route_b,
        "muster_1": muster_1,
        "muster_2": muster_2,
        "muster_b": muster_b,
    }

    try:
        yield world
    finally:
        async with AsyncSessionLocal() as cleanup:
            await cleanup.execute(
                delete(Notification).where(Notification.user_id.in_(all_user_ids))
            )
            await cleanup.execute(
                delete(AttendanceRecord).where(AttendanceRecord.worker_id.in_(all_user_ids))
            )
            await cleanup.execute(
                delete(WorkerSchedule).where(WorkerSchedule.worker_id.in_(all_user_ids))
            )
            sched_ids_res = await cleanup.execute(
                select(DailyWorkSchedule.id).where(
                    DailyWorkSchedule.ward_id.in_([ward_a_id, ward_b_id])
                )
            )
            sched_ids = list(sched_ids_res.scalars().all())
            if sched_ids:
                await cleanup.execute(
                    delete(DailyScheduleWorker).where(
                        DailyScheduleWorker.daily_schedule_id.in_(sched_ids)
                    )
                )
                await cleanup.execute(
                    delete(DailyWorkSchedule).where(DailyWorkSchedule.id.in_(sched_ids))
                )
            await cleanup.execute(
                delete(CollectionRoute).where(CollectionRoute.id.in_([route_1_id, route_b_id]))
            )
            await cleanup.execute(
                delete(MusterPoint).where(MusterPoint.id.in_([muster_1_id, muster_2_id, muster_b_id]))
            )
            await cleanup.execute(
                delete(Vehicle).where(Vehicle.id.in_([vehicle_1_id, vehicle_b_id]))
            )
            await cleanup.execute(
                delete(UserWardAssignment).where(UserWardAssignment.user_id.in_(all_user_ids))
            )
            await cleanup.execute(delete(User).where(User.id.in_(all_user_ids)))
            await cleanup.execute(delete(Ward).where(Ward.id.in_([ward_a_id, ward_b_id])))
            await cleanup.commit()


@pytest.mark.asyncio
async def test_daily_schedule_lifecycle_edit_workers_and_me_views(async_client, scheduling_world):
    w = scheduling_world
    work_date = (get_kolkata_today() + timedelta(days=1)).isoformat()

    # 1. Supervisor creates a DRAFT schedule
    create_resp = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": work_date,
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
            "driver_id": str(w["driver_1"].id),
            "vehicle_id": str(w["vehicle_1"].id),
            "route_id": str(w["route_1"].id),
            "muster_point_id": str(w["muster_1"].id),
            "worker_ids": [str(w["worker_1"].id), str(w["worker_2"].id)],
            "notes": "Morning residential sweep",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    sched = create_resp.json()
    sched_id = sched["id"]
    assert sched["status"] == DailyScheduleStatus.DRAFT.value
    assert sched["is_overnight"] is False
    assert len(sched["workers"]) == 2

    # Draft is NOT visible in driver/worker /me view
    me_draft_resp = await async_client.get(
        "/api/v1/daily-schedules/me",
        headers=_auth_header(w["driver_1"]),
    )
    assert me_draft_resp.status_code == 200
    assert me_draft_resp.json()["total"] == 0

    # 2. Edit draft to overnight shift and remove/add workers
    patch_resp = await async_client.patch(
        f"/api/v1/daily-schedules/{sched_id}",
        headers=_auth_header(w["sup_a"]),
        json={"shift_start_time": "22:00", "shift_end_time": "06:00"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_overnight"] is True

    del_worker_resp = await async_client.delete(
        f"/api/v1/daily-schedules/{sched_id}/workers/{w['worker_2'].id}",
        headers=_auth_header(w["sup_a"]),
    )
    assert del_worker_resp.status_code == 200
    assert len(del_worker_resp.json()["workers"]) == 1

    add_worker_resp = await async_client.post(
        f"/api/v1/daily-schedules/{sched_id}/workers",
        headers=_auth_header(w["sup_a"]),
        json={"worker_ids": [str(w["worker_3"].id)]},
    )
    assert add_worker_resp.status_code == 200
    assert {item["worker_id"] for item in add_worker_resp.json()["workers"]} == {
        str(w["worker_1"].id),
        str(w["worker_3"].id),
    }

    # 3. Publish -> Start -> Complete
    pub_resp = await async_client.post(
        f"/api/v1/daily-schedules/{sched_id}/publish",
        headers=_auth_header(w["sup_a"]),
    )
    assert pub_resp.status_code == 200
    assert pub_resp.json()["status"] == DailyScheduleStatus.PUBLISHED.value
    assert pub_resp.json()["published_at"] is not None

    # Driver and assigned worker see it in /me; unassigned worker_2 does not
    drv_me = await async_client.get("/api/v1/daily-schedules/me", headers=_auth_header(w["driver_1"]))
    assert drv_me.status_code == 200
    assert drv_me.json()["total"] == 1

    wrk1_me = await async_client.get("/api/v1/daily-schedules/me", headers=_auth_header(w["worker_1"]))
    assert wrk1_me.status_code == 200
    assert wrk1_me.json()["total"] == 1

    wrk2_me = await async_client.get("/api/v1/daily-schedules/me", headers=_auth_header(w["worker_2"]))
    assert wrk2_me.status_code == 200
    assert wrk2_me.json()["total"] == 0

    start_resp = await async_client.post(
        f"/api/v1/daily-schedules/{sched_id}/start",
        headers=_auth_header(w["driver_1"]),
    )
    assert start_resp.status_code == 200
    assert start_resp.json()["status"] == DailyScheduleStatus.IN_PROGRESS.value

    comp_resp = await async_client.post(
        f"/api/v1/daily-schedules/{sched_id}/complete",
        headers=_auth_header(w["sup_a"]),
    )
    assert comp_resp.status_code == 200
    assert comp_resp.json()["status"] == DailyScheduleStatus.COMPLETED.value

    # Cannot edit completed schedule
    edit_completed = await async_client.patch(
        f"/api/v1/daily-schedules/{sched_id}",
        headers=_auth_header(w["sup_a"]),
        json={"notes": "Late edit"},
    )
    assert edit_completed.status_code == 409


@pytest.mark.asyncio
async def test_daily_schedule_conflict_detection_overnight_and_cancellation(async_client, scheduling_world):
    w = scheduling_world
    day1 = get_kolkata_today() + timedelta(days=2)
    day2 = day1 + timedelta(days=1)

    # Create shift 07:00-14:00 on day1 for driver_1, vehicle_1, worker_1
    r1 = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day1.isoformat(),
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
            "driver_id": str(w["driver_1"].id),
            "vehicle_id": str(w["vehicle_1"].id),
            "worker_ids": [str(w["worker_1"].id)],
        },
    )
    assert r1.status_code == 201
    s1_id = r1.json()["id"]

    # Overlapping driver conflict -> 409
    r_drv_conflict = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day1.isoformat(),
            "shift_start_time": "12:00",
            "shift_end_time": "18:00",
            "driver_id": str(w["driver_1"].id),
        },
    )
    assert r_drv_conflict.status_code == 409

    # Overlapping vehicle conflict -> 409
    r_veh_conflict = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day1.isoformat(),
            "shift_start_time": "10:00",
            "shift_end_time": "15:00",
            "driver_id": str(w["driver_2"].id),
            "vehicle_id": str(w["vehicle_1"].id),
        },
    )
    assert r_veh_conflict.status_code == 409

    # Overlapping worker conflict -> 409
    r_wrk_conflict = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day1.isoformat(),
            "shift_start_time": "08:00",
            "shift_end_time": "11:00",
            "worker_ids": [str(w["worker_1"].id)],
        },
    )
    assert r_wrk_conflict.status_code == 409

    # Non-overlapping second shift on the SAME day (22:00-06:00 overnight) -> 201!
    r_night = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day1.isoformat(),
            "shift_start_time": "22:00",
            "shift_end_time": "06:00",
            "driver_id": str(w["driver_1"].id),
            "vehicle_id": str(w["vehicle_1"].id),
            "worker_ids": [str(w["worker_1"].id)],
        },
    )
    assert r_night.status_code == 201
    assert r_night.json()["is_overnight"] is True

    # Early morning shift on day2 (05:00-09:00) overlaps day1's 22:00-06:00 overnight shift -> 409!
    r_next_day_conflict = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day2.isoformat(),
            "shift_start_time": "05:00",
            "shift_end_time": "09:00",
            "driver_id": str(w["driver_1"].id),
        },
    )
    assert r_next_day_conflict.status_code == 409

    # Cancelling s1 frees the 07:00-14:00 slot on day1
    cancel_resp = await async_client.post(
        f"/api/v1/daily-schedules/{s1_id}/cancel",
        headers=_auth_header(w["sup_a"]),
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == DailyScheduleStatus.CANCELLED.value

    r_rebook = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": day1.isoformat(),
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
            "driver_id": str(w["driver_1"].id),
        },
    )
    assert r_rebook.status_code == 201


@pytest.mark.asyncio
async def test_daily_schedule_auth_ward_isolation_and_availability(async_client, scheduling_world):
    w = scheduling_world
    work_date = (get_kolkata_today() + timedelta(days=3)).isoformat()

    # Citizen & Driver cannot create schedules -> 403
    for user in (w["citizen"], w["driver_1"], w["worker_1"]):
        resp = await async_client.post(
            "/api/v1/daily-schedules",
            headers=_auth_header(user),
            json={
                "ward_id": str(w["ward_a"].id),
                "work_date": work_date,
                "shift_start_time": "07:00",
                "shift_end_time": "14:00",
            },
        )
        assert resp.status_code == 403

    # Supervisor B cannot create or view schedules in Ward A -> 403
    cross_ward_resp = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_b"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": work_date,
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
        },
    )
    assert cross_ward_resp.status_code == 403

    # Cross-ward route/vehicle/muster rejected -> 422
    wrong_route = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": work_date,
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
            "route_id": str(w["route_b"].id),
        },
    )
    assert wrong_route.status_code == 422

    # Wrong role (citizen as driver) rejected -> 422
    wrong_role = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": work_date,
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
            "driver_id": str(w["citizen"].id),
        },
    )
    assert wrong_role.status_code == 422

    # Admin can create in Ward A and check availability
    admin_create = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["admin"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": work_date,
            "shift_start_time": "07:00",
            "shift_end_time": "14:00",
            "driver_id": str(w["driver_1"].id),
            "vehicle_id": str(w["vehicle_1"].id),
            "worker_ids": [str(w["worker_1"].id)],
        },
    )
    assert admin_create.status_code == 201

    avail_resp = await async_client.get(
        f"/api/v1/daily-schedules/availability?ward_id={w['ward_a'].id}&work_date={work_date}",
        headers=_auth_header(w["sup_a"]),
    )
    assert avail_resp.status_code == 200
    avail = avail_resp.json()
    drv1_entry = next(d for d in avail["drivers"] if d["id"] == str(w["driver_1"].id))
    drv2_entry = next(d for d in avail["drivers"] if d["id"] == str(w["driver_2"].id))
    assert drv1_entry["assigned_schedule_count"] == 1
    assert drv2_entry["assigned_schedule_count"] == 0


@pytest.mark.asyncio
async def test_otp_checkin_links_daily_schedule_and_preserves_geofence(async_client, scheduling_world):
    w = scheduling_world
    today = get_kolkata_today().isoformat()

    # Create and publish a schedule for today using muster_2 (77.5750, 13.1400)
    create_resp = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": today,
            "shift_start_time": "06:00",
            "shift_end_time": "22:00",
            "driver_id": str(w["driver_1"].id),
            "muster_point_id": str(w["muster_2"].id),
            "worker_ids": [str(w["worker_1"].id)],
        },
    )
    assert create_resp.status_code == 201
    sched_id = create_resp.json()["id"]

    pub_resp = await async_client.post(
        f"/api/v1/daily-schedules/{sched_id}/publish",
        headers=_auth_header(w["sup_a"]),
    )
    assert pub_resp.status_code == 200

    # 1. Worker 1 checks in within 150m of muster_2 -> PRESENT, linked to daily_schedule_id, promotes PUBLISHED -> IN_PROGRESS
    with patch("app.api.v1.attendance.otp_manager.validate_and_redeem", return_value=True):
        checkin_ok = await async_client.post(
            "/api/v1/attendance/otp-check-in",
            headers=_auth_header(w["worker_1"]),
            json={
                "challenge_id": "test-chal-1",
                "latitude": 13.1400,
                "longitude": 77.5750,
                "accuracy_meters": 10.0,
            },
        )
    assert checkin_ok.status_code == 201, checkin_ok.text
    body_ok = checkin_ok.json()
    assert body_ok["status"] == AttendanceStatus.PRESENT.value
    assert body_ok["daily_schedule_id"] == sched_id
    assert body_ok["muster_point_id"] == str(w["muster_2"].id)

    sched_after = await async_client.get(
        f"/api/v1/daily-schedules/{sched_id}",
        headers=_auth_header(w["sup_a"]),
    )
    assert sched_after.status_code == 200
    assert sched_after.json()["status"] == DailyScheduleStatus.IN_PROGRESS.value
    assert sched_after.json()["attendance_linked_count"] == 1

    # 2. Driver 1 checks in FAR outside 150m geofence -> EXCEPTION_PENDING, still linked to daily_schedule_id
    with patch("app.api.v1.attendance.otp_manager.validate_and_redeem", return_value=True):
        checkin_far = await async_client.post(
            "/api/v1/attendance/otp-check-in",
            headers=_auth_header(w["driver_1"]),
            json={
                "challenge_id": "test-chal-2",
                "latitude": 13.1000,
                "longitude": 77.5000,
                "accuracy_meters": 15.0,
            },
        )
    assert checkin_far.status_code == 201, checkin_far.text
    body_far = checkin_far.json()
    assert body_far["status"] == AttendanceStatus.EXCEPTION_PENDING.value
    assert body_far["daily_schedule_id"] == sched_id

    # 3. Worker 2 has NO daily schedule -> backward-compatible check-in with daily_schedule_id=None
    with patch("app.api.v1.attendance.otp_manager.validate_and_redeem", return_value=True):
        checkin_unscheduled = await async_client.post(
            "/api/v1/attendance/otp-check-in",
            headers=_auth_header(w["worker_2"]),
            json={
                "challenge_id": "test-chal-3",
                "latitude": 13.1331,
                "longitude": 77.5685,
                "accuracy_meters": 10.0,
            },
        )
    assert checkin_unscheduled.status_code == 201, checkin_unscheduled.text
    assert checkin_unscheduled.json()["daily_schedule_id"] is None


@pytest.mark.asyncio
async def test_otp_request_honors_daily_schedule_over_inactive_recurring_day_and_preserves_400(
    async_client, scheduling_world
):
    w = scheduling_world
    today_date = get_kolkata_today()
    other_day = (today_date.isoweekday() % 7) + 1  # Strictly not today's ISO weekday

    async with AsyncSessionLocal() as session:
        rec_driver = WorkerSchedule(
            worker_id=w["driver_1"].id,
            ward_id=w["ward_a"].id,
            days_of_week=[other_day],
            shift_start_time="07:00",
            shift_end_time="14:00",
            check_in_start_time="06:45",
            check_in_end_time="07:30",
            grace_period_minutes=15,
            is_active=True,
        )
        rec_worker2 = WorkerSchedule(
            worker_id=w["worker_2"].id,
            ward_id=w["ward_a"].id,
            days_of_week=[other_day],
            shift_start_time="07:00",
            shift_end_time="14:00",
            check_in_start_time="06:45",
            check_in_end_time="07:30",
            grace_period_minutes=15,
            is_active=True,
        )
        session.add_all([rec_driver, rec_worker2])
        await session.commit()

    # 1. Worker 2 has NO daily schedule and recurring schedule excludes today -> HTTP 400
    resp_400 = await async_client.post(
        "/api/v1/attendance/otp/request",
        headers=_auth_header(w["worker_2"]),
    )
    assert resp_400.status_code == 400
    assert "not a scheduled working day" in resp_400.json()["detail"]

    # 2. Supervisor creates and publishes a DailyWorkSchedule for driver_1 today
    create_resp = await async_client.post(
        "/api/v1/daily-schedules",
        headers=_auth_header(w["sup_a"]),
        json={
            "ward_id": str(w["ward_a"].id),
            "work_date": today_date.isoformat(),
            "shift_start_time": "00:01",
            "shift_end_time": "23:59",
            "driver_id": str(w["driver_1"].id),
            "muster_point_id": str(w["muster_1"].id),
        },
    )
    assert create_resp.status_code == 201
    sched_id = create_resp.json()["id"]
    pub_resp = await async_client.post(
        f"/api/v1/daily-schedules/{sched_id}/publish",
        headers=_auth_header(w["sup_a"]),
    )
    assert pub_resp.status_code == 200

    # 3. Driver 1 requesting OTP now uses the active DailyWorkSchedule and reaches email dispatch
    with patch(
        "app.services.email_service.resolve_email_provider",
        return_value="gmail_api",
    ), patch(
        "app.services.email_service.send_attendance_otp_email",
        return_value=(True, "Email accepted by Gmail API for delivery."),
    ):
        resp_ok = await async_client.post(
            "/api/v1/attendance/otp/request",
            headers=_auth_header(w["driver_1"]),
        )
    assert resp_ok.status_code == 200, resp_ok.text
    assert resp_ok.json()["delivery_status"] == "DISPATCHED_SMTP_GMAIL_API"
