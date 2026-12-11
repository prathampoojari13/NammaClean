"""
Unit tests for deterministic muster-station selection and 150m geofence proximity.
"""

import asyncio
import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from geoalchemy2.elements import WKTElement

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.api.v1.attendance import (
    get_worker_assignment,
    select_preferred_muster_point,
)
from app.core.config import settings
from app.models.attendance import MusterPoint
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.attendance_service import validate_gps_proximity


def _make_muster_point(ward_id: uuid.UUID, name: str, wkt: str, radius: int = 150) -> MusterPoint:
    return MusterPoint(
        id=uuid.uuid4(),
        ward_id=ward_id,
        name=name,
        location=WKTElement(wkt, srid=4326),
        geofence_radius_meters=radius,
        is_active=True,
    )


def test_select_preferred_muster_point_is_order_independent_for_pilot():
    ward_id = uuid.uuid4()
    yelahanka = _make_muster_point(ward_id, "Yelahanka Satellite Town Muster Depot", "POINT(77.5895 13.0985)")
    bmsit = _make_muster_point(ward_id, "BMSIT&M - Avalahalli Muster Depot", "POINT(77.5685 13.1331)")

    with patch.object(settings, "PILOT_ACTIVE", True), \
         patch.object(settings, "PILOT_CENTER_LAT", 13.1331), \
         patch.object(settings, "PILOT_CENTER_LON", 77.5685):
        assert select_preferred_muster_point([yelahanka, bmsit]).id == bmsit.id
        assert select_preferred_muster_point([bmsit, yelahanka]).id == bmsit.id


def test_select_preferred_muster_point_without_pilot_is_deterministic():
    ward_id = uuid.uuid4()
    mp_b = _make_muster_point(ward_id, "Zeta Depot", "POINT(77.5895 13.0985)")
    mp_a = _make_muster_point(ward_id, "Alpha Depot", "POINT(77.5685 13.1331)")

    with patch.object(settings, "PILOT_ACTIVE", False):
        assert select_preferred_muster_point([mp_b, mp_a]).id == mp_a.id
        assert select_preferred_muster_point([mp_a, mp_b]).id == mp_a.id


def test_get_worker_assignment_returns_bmsit_station_regardless_of_row_order():
    ward_id = uuid.uuid4()
    driver = User(
        id=uuid.uuid4(),
        email="driver.test@bbmp.gov.in",
        password_hash="mock_hash",
        role=UserRole.DRIVER.value,
        status=UserStatus.ACTIVE.value,
    )
    ward = MagicMock(id=ward_id, display_name="Ward 4", ward_code="BBMP-W004")
    assignment = MagicMock(user_id=driver.id, ward_id=ward_id)
    yelahanka = _make_muster_point(ward_id, "Yelahanka Satellite Town Muster Depot", "POINT(77.5895 13.0985)")
    bmsit = _make_muster_point(ward_id, "BMSIT&M - Avalahalli Muster Depot", "POINT(77.5685 13.1331)")

    res_assign = MagicMock()
    res_assign.first.return_value = (assignment, ward)
    res_mps = MagicMock()
    res_mps.scalars.return_value.all.return_value = [yelahanka, bmsit]

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=[res_assign, res_mps])

    with patch.object(settings, "PILOT_ACTIVE", True), \
         patch.object(settings, "PILOT_CENTER_LAT", 13.1331), \
         patch.object(settings, "PILOT_CENTER_LON", 77.5685):
        out = asyncio.run(get_worker_assignment(current_user=driver, db=fake_db))

    assert out.muster_point_id == bmsit.id
    assert out.muster_point_name == "BMSIT&M - Avalahalli Muster Depot"
    assert out.geofence_radius_meters == 150


def test_geofence_150m_preserved_for_bmsit_muster_point():
    ward_id = uuid.uuid4()
    bmsit = _make_muster_point(ward_id, "BMSIT&M - Avalahalli Muster Depot", "POINT(77.5685 13.1331)", radius=150)

    # Inside 150m geofence (at BMSIT&M)
    dist_in, is_within_in = validate_gps_proximity(13.1332, 77.5686, bmsit)
    assert dist_in < 150.0
    assert is_within_in is True

    # Outside 150m geofence (at Yelahanka Satellite Town Depot ~4.47 km away)
    dist_out, is_within_out = validate_gps_proximity(13.0985, 77.5895, bmsit)
    assert dist_out > 4400.0
    assert is_within_out is False
