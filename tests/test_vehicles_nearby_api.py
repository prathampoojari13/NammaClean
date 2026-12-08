"""
PostGIS integration tests for GET /api/v1/vehicles/nearby.
Verifies spatial distance calculation, radius/coordinate validation, stale & off-duty exclusion,
route geometry attachment, data privacy (no driver/plate leaks), and authorization.
"""

import uuid
from datetime import datetime, timezone, timedelta
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from geoalchemy2.elements import WKTElement

from app.core.security import create_access_token, hash_password
from app.models.enums import UserRole, UserStatus, VehicleStatus, VehicleType
from app.models.user import User
from app.models.ward import Ward
from app.models.vehicle import Vehicle
from app.models.route import CollectionRoute


@pytest.mark.asyncio
async def test_nearby_vehicles_postgis_query_sorting_privacy_and_filters(
    async_client: AsyncClient,
    async_db_session: AsyncSession,
):
    now = datetime.now(timezone.utc)

    citizen = User(
        email=f"nearby_citizen_{uuid.uuid4().hex[:8]}@example.com",
        password_hash=hash_password("TestPassword123!"),
        role=UserRole.CITIZEN.value,
        status=UserStatus.ACTIVE.value,
    )
    driver = User(
        email=f"nearby_driver_{uuid.uuid4().hex[:8]}@example.com",
        password_hash=hash_password("TestPassword123!"),
        role=UserRole.DRIVER.value,
        status=UserStatus.ACTIVE.value,
    )
    ward = Ward(
        ward_code=f"W-NRB-{uuid.uuid4().hex[:6]}",
        display_name="Yelahanka Nearby Test Ward",
    )
    async_db_session.add_all([citizen, driver, ward])
    await async_db_session.commit()
    await async_db_session.refresh(citizen)
    await async_db_session.refresh(driver)
    await async_db_session.refresh(ward)

    route = CollectionRoute(
        ward_id=ward.id,
        name="Yelahanka Route A",
        route_code=f"R-{uuid.uuid4().hex[:4].upper()}",
        route_path=WKTElement("LINESTRING(77.5680 13.1330, 77.5700 13.1350)", srid=4326),
        is_active=True,
        is_published=True,
        is_simulated=False,
    )
    async_db_session.add(route)
    await async_db_session.commit()

    # Citizen at (13.1331, 77.5685)
    # 1. Close live published ON_DUTY vehicle (~220m away)
    v_close = Vehicle(
        registration_number=f"KA-01-NRB-{uuid.uuid4().hex[:4].upper()}",
        vehicle_type=VehicleType.AUTO_TIPPER.value,
        status=VehicleStatus.ON_DUTY.value,
        assigned_ward_id=ward.id,
        assigned_driver_id=driver.id,
        current_location=WKTElement("POINT(77.5705 13.1331)", srid=4326),
        last_seen_at=now - timedelta(minutes=1),
        is_published=True,
        is_simulated=False,
    )
    # 2. Farther live published IDLE vehicle (~900m away)
    v_far = Vehicle(
        registration_number=f"KA-01-FAR-{uuid.uuid4().hex[:4].upper()}",
        vehicle_type=VehicleType.COMPACTOR_TRUCK.value,
        status=VehicleStatus.IDLE.value,
        assigned_ward_id=ward.id,
        current_location=WKTElement("POINT(77.5768 13.1331)", srid=4326),
        last_seen_at=now - timedelta(minutes=2),
        is_published=True,
        is_simulated=True,
    )
    # 3. Stale vehicle (60 min old) - excluded by default
    v_stale = Vehicle(
        registration_number=f"KA-01-STL-{uuid.uuid4().hex[:4].upper()}",
        vehicle_type=VehicleType.AUTO_TIPPER.value,
        status=VehicleStatus.ON_DUTY.value,
        assigned_ward_id=ward.id,
        current_location=WKTElement("POINT(77.5690 13.1331)", srid=4326),
        last_seen_at=now - timedelta(minutes=60),
        is_published=True,
    )
    # 4. Maintenance vehicle - excluded
    v_maint = Vehicle(
        registration_number=f"KA-01-MNT-{uuid.uuid4().hex[:4].upper()}",
        vehicle_type=VehicleType.AUTO_TIPPER.value,
        status=VehicleStatus.MAINTENANCE.value,
        assigned_ward_id=ward.id,
        current_location=WKTElement("POINT(77.5686 13.1331)", srid=4326),
        last_seen_at=now - timedelta(minutes=1),
        is_published=True,
    )
    # 5. Unpublished vehicle - excluded
    v_unpub = Vehicle(
        registration_number=f"KA-01-UNP-{uuid.uuid4().hex[:4].upper()}",
        vehicle_type=VehicleType.AUTO_TIPPER.value,
        status=VehicleStatus.ON_DUTY.value,
        assigned_ward_id=ward.id,
        current_location=WKTElement("POINT(77.5687 13.1331)", srid=4326),
        last_seen_at=now - timedelta(minutes=1),
        is_published=False,
    )
    # 6. Missing GPS coordinates - excluded
    v_nogps = Vehicle(
        registration_number=f"KA-01-NOG-{uuid.uuid4().hex[:4].upper()}",
        vehicle_type=VehicleType.AUTO_TIPPER.value,
        status=VehicleStatus.ON_DUTY.value,
        assigned_ward_id=ward.id,
        current_location=None,
        last_seen_at=None,
        is_published=True,
    )
    async_db_session.add_all([v_close, v_far, v_stale, v_maint, v_unpub, v_nogps])
    await async_db_session.commit()

    token = create_access_token(subject=citizen.id, extra_claims={"role": citizen.role})
    headers = {"Authorization": f"Bearer {token}"}

    try:
        # Unauthenticated rejected
        unauth_resp = await async_client.get("/api/v1/vehicles/nearby?latitude=13.1331&longitude=77.5685")
        assert unauth_resp.status_code == 401

        # Invalid coordinates / radius rejected
        bad_lat = await async_client.get("/api/v1/vehicles/nearby?latitude=95&longitude=77.5685", headers=headers)
        assert bad_lat.status_code == 422
        bad_rad = await async_client.get("/api/v1/vehicles/nearby?latitude=13.1331&longitude=77.5685&radius_m=50", headers=headers)
        assert bad_rad.status_code == 422

        # Valid nearby query within 2000m
        resp = await async_client.get(
            "/api/v1/vehicles/nearby?latitude=13.1331&longitude=77.5685&radius_m=2000",
            headers=headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["search_radius_m"] == 2000
        returned_ids = [v["vehicle_id"] for v in body["vehicles"]]
        assert str(v_close.id) in returned_ids
        assert str(v_far.id) in returned_ids
        for excluded in (v_stale, v_maint, v_unpub, v_nogps):
            assert str(excluded.id) not in returned_ids

        test_vehicles = [
            v for v in body["vehicles"] if v["vehicle_id"] in {str(v_close.id), str(v_far.id)}
        ]
        assert len(test_vehicles) == 2

        first, second = test_vehicles
        assert first["vehicle_id"] == str(v_close.id)
        assert second["vehicle_id"] == str(v_far.id)
        assert 100 <= first["distance_m"] < second["distance_m"] < 2000
        assert first["gps_status"] == "LIVE"
        assert first["assigned_route_id"] is None
        assert first["route_assignment_source"] == "WARD_ROUTES"
        assert len(first["ward_routes"]) >= 1
        assert first["ward_routes"][0]["name"] == "Yelahanka Route A"
        assert len(first["ward_routes"][0]["coordinates"]) == 2
        assert first["next_stop"] is None
        assert first["eta_minutes"] is None
        # Privacy: no registration plate or driver ID exposed
        assert "registration_number" not in first
        assert "assigned_driver_id" not in first

        # Query far away returns empty list
        empty_resp = await async_client.get(
            "/api/v1/vehicles/nearby?latitude=12.5000&longitude=77.0000&radius_m=500",
            headers=headers,
        )
        assert empty_resp.status_code == 200
        assert empty_resp.json()["vehicles"] == []

        # include_stale=true includes stale vehicle labeled STALE
        stale_resp = await async_client.get(
            "/api/v1/vehicles/nearby?latitude=13.1331&longitude=77.5685&radius_m=2000&limit=100&include_stale=true",
            headers=headers,
        )
        assert stale_resp.status_code == 200
        ids_with_stale = {v["vehicle_id"]: v["gps_status"] for v in stale_resp.json()["vehicles"]}
        assert ids_with_stale.get(str(v_stale.id)) == "STALE"
    finally:
        for obj in [v_close, v_far, v_stale, v_maint, v_unpub, v_nogps, route, ward, citizen, driver]:
            await async_db_session.delete(obj)
        await async_db_session.commit()
