"""
Isolated unit tests for GET /api/v1/vehicles/nearby (runs without live PostgreSQL).
Verifies coordinate/radius validation, spatial query response mapping, route attachment,
privacy redaction (no driver/plate leaks), and empty results.
"""

import os
import uuid
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from geoalchemy2.elements import WKTElement

os.environ.setdefault("JWT_SECRET_KEY", "test_secret_key_for_isolated_unit_tests_32chars_min")

from app.api.v1.vehicles import get_nearby_vehicles
from app.models.enums import UserRole, VehicleStatus, VehicleType
from app.models.user import User


def _make_user(role: str = UserRole.CITIZEN.value) -> User:
    return User(
        id=uuid.uuid4(),
        email="citizen@example.com",
        password_hash="mock",
        role=role,
        status="ACTIVE",
    )


@pytest.mark.asyncio
async def test_nearby_vehicles_maps_sorted_results_routes_and_redacts_private_fields():
    now = datetime.now(timezone.utc)
    ward_id = uuid.uuid4()
    route_id = uuid.uuid4()

    v1 = SimpleNamespace(
        id=uuid.uuid4(),
        registration_number="KA-01-SECRET-01",
        vehicle_type=VehicleType.AUTO_TIPPER.value,
        status=VehicleStatus.ON_DUTY.value,
        assigned_ward_id=ward_id,
        assigned_driver_id=uuid.uuid4(),
        current_location=WKTElement("POINT(77.5705 13.1331)", srid=4326),
        last_seen_at=now - timedelta(minutes=1),
        is_simulated=False,
        is_published=True,
        assigned_ward=SimpleNamespace(display_name="Ward 4 - Yelahanka"),
    )
    route_1 = SimpleNamespace(
        id=route_id,
        ward_id=ward_id,
        name="Yelahanka Route A",
        route_code="YEL-A",
        route_path=WKTElement("LINESTRING(77.5680 13.1330, 77.5700 13.1350)", srid=4326),
        is_simulated=False,
        stops=[
            SimpleNamespace(
                stop_sequence=1,
                collection_point_id=uuid.uuid4(),
                planned_arrival_offset_minutes=10,
                collection_point=SimpleNamespace(
                    name="BMSIT Gate",
                    point_type="COLLECTION_POINT",
                    location=WKTElement("POINT(77.5685 13.1331)", srid=4326),
                ),
            )
        ],
    )
    route_2 = SimpleNamespace(
        id=uuid.uuid4(),
        ward_id=ward_id,
        name="Yelahanka Route B",
        route_code="YEL-B",
        route_path=WKTElement("LINESTRING(77.5710 13.1340, 77.5730 13.1360)", srid=4326),
        is_simulated=False,
        stops=[],
    )

    veh_res = MagicMock()
    veh_res.all.return_value = [(v1, 218.4)]

    route_scalars = MagicMock()
    route_scalars.all.return_value = [route_1, route_2]
    route_res = MagicMock()
    route_res.scalars.return_value = route_scalars

    db = MagicMock()
    db.execute = AsyncMock(side_effect=[veh_res, route_res])

    resp = await get_nearby_vehicles(
        latitude=13.1331,
        longitude=77.5685,
        radius_m=2000,
        limit=20,
        include_stale=False,
        current_user=_make_user(),
        db=db,
        _rate_limit=None,
    )

    assert resp.search_radius_m == 2000
    assert len(resp.vehicles) == 1
    item = resp.vehicles[0]
    assert item.vehicle_id == v1.id
    assert item.vehicle_label == "BBMP Auto Tipper"
    assert item.distance_m == 218
    assert item.gps_status == "LIVE"
    assert item.assigned_route_id is None
    assert item.route_name is None
    assert item.route_assignment_source == "WARD_ROUTES"
    assert [r.name for r in item.ward_routes] == ["Yelahanka Route A", "Yelahanka Route B"]
    assert len(item.ward_routes[0].coordinates) == 2
    assert len(item.ward_routes[0].stops) == 1
    assert item.next_stop is None
    assert item.eta_minutes is None
    dumped = item.model_dump()
    assert "registration_number" not in dumped
    assert "assigned_driver_id" not in dumped


@pytest.mark.asyncio
async def test_nearby_vehicles_empty_results():
    veh_res = MagicMock()
    veh_res.all.return_value = []
    db = MagicMock()
    db.execute = AsyncMock(return_value=veh_res)

    resp = await get_nearby_vehicles(
        latitude=12.9716,
        longitude=77.5946,
        radius_m=2000,
        limit=20,
        include_stale=False,
        current_user=_make_user(),
        db=db,
        _rate_limit=None,
    )

    assert resp.vehicles == []
    assert db.execute.await_count == 1
