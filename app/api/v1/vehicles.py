"""
Vehicle fleet management and GPS telemetry ingestion endpoints.
"""

import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Dict
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func, cast
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from geoalchemy2.elements import WKTElement
from geoalchemy2 import Geography
from geoalchemy2.shape import to_shape

from app.api.deps import get_current_user, require_roles, verify_ward_access
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import RateLimiter
from app.models.enums import UserRole, UserStatus, VehicleStatus, VehicleType
from app.models.user import User
from app.models.ward import Ward, UserWardAssignment
from app.models.vehicle import Vehicle, VehiclePosition, utc_now
from app.models.route import CollectionRoute, RouteStop
from app.schemas.public_map import PublicRouteStopResponse
from app.schemas.vehicle import (
    VehicleCreateRequest,
    VehicleUpdateRequest,
    VehicleResponse,
    VehiclePositionCreateRequest,
    VehiclePositionResponse,
    CitizenLocationPoint,
    WardRouteSummary,
    NearbyVehicleItem,
    NearbyVehiclesResponse,
)
from app.schemas.simulation import PublicationUpdateRequest

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/vehicles", tags=["Vehicles & Telemetry"])

# Sliding-window rate limiters
telemetry_rate_limiter = RateLimiter(max_requests=60, window_seconds=60, key_prefix="veh_telemetry")
fleet_rate_limiter = RateLimiter(max_requests=60, window_seconds=60, key_prefix="veh_fleet")


@router.post(
    "",
    response_model=VehicleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register Municipal Vehicle",
    description="Registers a new vehicle in the waste collection fleet. Restricted to Municipal Admins and Ward Supervisors.",
)
async def create_vehicle(
    payload: VehicleCreateRequest,
    current_user: User = Depends(
        require_roles(UserRole.MUNICIPAL_ADMIN, UserRole.WARD_SUPERVISOR)
    ),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(fleet_rate_limiter),
) -> VehicleResponse:
    """
    Registers a new vehicle in the fleet.
    Validates optional assigned ward and driver foreign keys if provided.
    Enforces that Ward Supervisors may only register vehicles in their assigned ward.
    """
    if payload.assigned_ward_id is not None:
        ward_stmt = select(Ward).where(Ward.id == payload.assigned_ward_id)
        ward_res = await db.execute(ward_stmt)
        if ward_res.scalars().first() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Assigned ward with id '{payload.assigned_ward_id}' not found.",
            )

    # Ward Supervisor authorization check
    if current_user.role == UserRole.WARD_SUPERVISOR.value:
        if payload.assigned_ward_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors must assign created vehicles to a ward they are actively assigned to.",
            )
        await verify_ward_access(current_user, payload.assigned_ward_id, db)

    if payload.assigned_driver_id is not None:
        driver_stmt = select(User).where(User.id == payload.assigned_driver_id)
        driver_res = await db.execute(driver_stmt)
        driver = driver_res.scalars().first()
        if driver is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Assigned driver with id '{payload.assigned_driver_id}' not found.",
            )
        if driver.role != UserRole.DRIVER.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"User '{payload.assigned_driver_id}' is not a DRIVER.",
            )

    # Check for duplicate registration number
    existing_stmt = select(Vehicle).where(Vehicle.registration_number == payload.registration_number)
    existing_res = await db.execute(existing_stmt)
    if existing_res.scalars().first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Vehicle with registration number '{payload.registration_number}' already exists.",
        )

    try:
        vehicle = Vehicle(
            registration_number=payload.registration_number,
            vehicle_type=payload.vehicle_type.value,
            status=payload.status.value,
            assigned_ward_id=payload.assigned_ward_id,
            assigned_driver_id=payload.assigned_driver_id,
            is_simulated=payload.is_simulated,
            is_published=payload.is_published,
        )
        db.add(vehicle)
        await db.commit()
        await db.refresh(vehicle)
        return VehicleResponse.from_orm_model(vehicle)
    except Exception as exc:
        await db.rollback()
        logger.error("Failed to register vehicle: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while registering the vehicle.",
        )



@router.get(
    "",
    response_model=List[VehicleResponse],
    status_code=status.HTTP_200_OK,
    summary="List Fleet Vehicles",
    description="Retrieves fleet vehicles. Municipal Admins have city-wide access. Ward Supervisors are restricted to active ward assignments.",
)
async def list_vehicles(
    ward_id: Optional[uuid.UUID] = Query(default=None, description="Optional administrative ward filter"),
    vehicle_status: Optional[VehicleStatus] = Query(default=None, alias="status", description="Optional vehicle status filter"),
    vehicle_type: Optional[VehicleType] = Query(default=None, description="Optional vehicle type filter"),
    current_user: User = Depends(
        require_roles(UserRole.MUNICIPAL_ADMIN, UserRole.WARD_SUPERVISOR)
    ),
    db: AsyncSession = Depends(get_db),
) -> List[VehicleResponse]:
    """
    Fleet inventory query endpoint.

    Authorization & Scoping:
    - Municipal Admins: Can view all vehicles city-wide or filter by specific ward.
    - Ward Supervisors: Strictly scoped to wards where they have active assignments (revoked_at IS NULL).
      - If ward_id is supplied, supervisor must be actively assigned to that ward; otherwise HTTP 403 Forbidden.
      - If ward_id is omitted, returns only vehicles in the supervisor's active wards.
      - Never returns NULL-ward vehicles or unassigned wards to supervisors.
    - Other roles: Denied with HTTP 403 Forbidden.
    """
    stmt = select(Vehicle)

    if current_user.role == UserRole.WARD_SUPERVISOR.value:
        assign_stmt = select(UserWardAssignment.ward_id).where(
            UserWardAssignment.user_id == current_user.id,
            UserWardAssignment.revoked_at.is_(None),
        )
        assign_res = await db.execute(assign_stmt)
        active_ward_ids = assign_res.scalars().all()

        if ward_id is not None:
            if ward_id not in active_ward_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied: Supervisor is not actively assigned to this ward.",
                )
            stmt = stmt.where(Vehicle.assigned_ward_id == ward_id)
        else:
            if not active_ward_ids:
                return []
            stmt = stmt.where(Vehicle.assigned_ward_id.in_(active_ward_ids))
    elif current_user.role == UserRole.MUNICIPAL_ADMIN.value:
        if ward_id is not None:
            stmt = stmt.where(Vehicle.assigned_ward_id == ward_id)

    if vehicle_status is not None:
        stmt = stmt.where(Vehicle.status == vehicle_status.value)
    if vehicle_type is not None:
        stmt = stmt.where(Vehicle.vehicle_type == vehicle_type.value)

    stmt = stmt.order_by(Vehicle.registration_number.asc())
    res = await db.execute(stmt)
    vehicles = res.scalars().all()

    return [VehicleResponse.from_orm_model(v) for v in vehicles]


def _format_vehicle_label(vehicle_type: str) -> str:
    pretty = vehicle_type.replace("_", " ").title()
    return f"BBMP {pretty}"


@router.get(
    "/nearby",
    response_model=NearbyVehiclesResponse,
    status_code=status.HTTP_200_OK,
    summary="Find Nearby Active Sanitation Vehicles",
    description="PostGIS spatial query returning published, operational vehicles within radius_m sorted by distance.",
)
async def get_nearby_vehicles(
    latitude: float = Query(..., ge=-90.0, le=90.0, description="Citizen WGS 84 latitude"),
    longitude: float = Query(..., ge=-180.0, le=180.0, description="Citizen WGS 84 longitude"),
    radius_m: int = Query(default=2000, ge=100, le=20000, description="Search radius in metres"),
    limit: int = Query(default=20, ge=1, le=100, description="Maximum nearby vehicles to return"),
    include_stale: bool = Query(default=False, description="Include stale GPS vehicles if true"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(fleet_rate_limiter),
) -> NearbyVehiclesResponse:
    """
    Returns published, operationally eligible vehicles within `radius_m` metres
    of `(latitude, longitude)` ordered by PostGIS geodesic distance.
    Omits registration numbers, driver IDs, and driver personal details.
    """
    now = datetime.now(timezone.utc)
    freshness_cutoff = now - timedelta(minutes=settings.VEHICLE_FRESHNESS_MINUTES)

    citizen_geog = func.ST_SetSRID(func.ST_MakePoint(longitude, latitude), 4326).cast(Geography)
    vehicle_geog = cast(Vehicle.current_location, Geography)
    distance_expr = func.ST_Distance(vehicle_geog, citizen_geog).label("distance_m")

    stmt = (
        select(Vehicle, distance_expr)
        .options(joinedload(Vehicle.assigned_ward))
        .where(
            Vehicle.is_published.is_(True),
            Vehicle.current_location.isnot(None),
            Vehicle.last_seen_at.isnot(None),
            Vehicle.status.notin_([VehicleStatus.MAINTENANCE.value, VehicleStatus.OFFLINE.value]),
            func.ST_DWithin(vehicle_geog, citizen_geog, radius_m),
        )
        .order_by(distance_expr.asc())
        .limit(limit)
    )
    if not include_stale:
        stmt = stmt.where(Vehicle.last_seen_at >= freshness_cutoff)

    res = await db.execute(stmt)
    rows = res.all()

    # Batch-fetch active, published routes for matched wards (no N+1 queries)
    # Note: Vehicle has no direct assigned_route_id FK, so routes are returned as ward-level routes.
    ward_ids = {v.assigned_ward_id for v, _ in rows if v.assigned_ward_id is not None}
    routes_by_ward: Dict[uuid.UUID, List[CollectionRoute]] = {}
    if ward_ids:
        route_stmt = (
            select(CollectionRoute)
            .options(selectinload(CollectionRoute.stops).joinedload(RouteStop.collection_point))
            .where(
                CollectionRoute.ward_id.in_(ward_ids),
                CollectionRoute.is_active.is_(True),
                CollectionRoute.is_published.is_(True),
            )
            .order_by(CollectionRoute.name.asc(), CollectionRoute.created_at.desc())
        )
        route_res = await db.execute(route_stmt)
        for route_obj in route_res.scalars().all():
            routes_by_ward.setdefault(route_obj.ward_id, []).append(route_obj)

    items: List[NearbyVehicleItem] = []
    for vehicle, dist_m in rows:
        shape = to_shape(vehicle.current_location)
        veh_lat = float(shape.y)
        veh_lon = float(shape.x)
        if not (-90.0 <= veh_lat <= 90.0 and -180.0 <= veh_lon <= 180.0):
            continue

        is_fresh = vehicle.last_seen_at is not None and vehicle.last_seen_at >= freshness_cutoff
        ward_route_objs = routes_by_ward.get(vehicle.assigned_ward_id, []) if vehicle.assigned_ward_id else []

        ward_routes_list: List[WardRouteSummary] = []
        for route_obj in ward_route_objs:
            route_coords: Optional[List[List[float]]] = None
            if route_obj.route_path is not None:
                route_shape = to_shape(route_obj.route_path)
                route_coords = [list(pt) for pt in route_shape.coords]

            route_stops: List[PublicRouteStopResponse] = []
            if route_obj.stops:
                for s in route_obj.stops:
                    cp_name = s.collection_point.name if s.collection_point else None
                    pt_type = s.collection_point.point_type if s.collection_point else None
                    cp_lat = None
                    cp_lon = None
                    if s.collection_point and s.collection_point.location is not None:
                        cp_shape = to_shape(s.collection_point.location)
                        cp_lon = float(cp_shape.x)
                        cp_lat = float(cp_shape.y)
                    route_stops.append(
                        PublicRouteStopResponse(
                            stop_sequence=s.stop_sequence,
                            collection_point_id=s.collection_point_id,
                            collection_point_name=cp_name,
                            point_type=pt_type,
                            latitude=cp_lat,
                            longitude=cp_lon,
                            planned_arrival_offset_minutes=s.planned_arrival_offset_minutes,
                        )
                    )

            ward_routes_list.append(
                WardRouteSummary(
                    id=route_obj.id,
                    name=route_obj.name,
                    route_code=route_obj.route_code,
                    coordinates=route_coords,
                    stops=route_stops,
                    is_simulated=bool(route_obj.is_simulated),
                )
            )

        items.append(
            NearbyVehicleItem(
                vehicle_id=vehicle.id,
                vehicle_label=_format_vehicle_label(vehicle.vehicle_type),
                vehicle_type=vehicle.vehicle_type,
                latitude=veh_lat,
                longitude=veh_lon,
                distance_m=max(0, int(round(float(dist_m or 0)))),
                gps_updated_at=vehicle.last_seen_at,
                gps_status="LIVE" if is_fresh else "STALE",
                is_simulated=bool(vehicle.is_simulated),
                duty_status=vehicle.status,
                ward_id=vehicle.assigned_ward_id,
                ward_name=vehicle.assigned_ward.display_name if vehicle.assigned_ward else None,
                assigned_route_id=None,
                route_name=None,
                route_code=None,
                route_coordinates=None,
                route_stops=[],
                route_assignment_source="WARD_ROUTES" if ward_routes_list else "NONE",
                ward_routes=ward_routes_list,
                next_stop=None,
                eta_minutes=None,
            )
        )

    return NearbyVehiclesResponse(
        citizen_location=CitizenLocationPoint(latitude=latitude, longitude=longitude),
        search_radius_m=radius_m,
        freshness_threshold_minutes=settings.VEHICLE_FRESHNESS_MINUTES,
        vehicles=items,
    )


@router.get(
    "/{vehicle_id}",
    response_model=VehicleResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Vehicle Details",
    description="Retrieves vehicle status and last known location. Accessible by Admins, Supervisors, and assigned Drivers.",
)
async def get_vehicle(
    vehicle_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VehicleResponse:
    """
    Retrieves vehicle information.
    Restricted to authorized municipal roles or the driver assigned to this vehicle.
    """
    stmt = select(Vehicle).where(Vehicle.id == vehicle_id)
    result = await db.execute(stmt)
    vehicle = result.scalars().first()
    if vehicle is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Vehicle with id '{vehicle_id}' not found.",
        )

    # Authorization logic
    if current_user.role not in (UserRole.MUNICIPAL_ADMIN.value, UserRole.WARD_SUPERVISOR.value):
        if current_user.role == UserRole.DRIVER.value and vehicle.assigned_driver_id == current_user.id:
            pass  # Authorized driver
        else:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions to access this vehicle.",
            )

    return VehicleResponse.from_orm_model(vehicle)


@router.patch(
    "/{vehicle_id}",
    response_model=VehicleResponse,
    status_code=status.HTTP_200_OK,
    summary="Update Vehicle Fleet Record",
    description="Partially updates vehicle operational status, type, registration, or assignments. Role-restricted.",
)
async def update_vehicle(
    vehicle_id: uuid.UUID,
    payload: VehicleUpdateRequest,
    current_user: User = Depends(
        require_roles(UserRole.MUNICIPAL_ADMIN, UserRole.WARD_SUPERVISOR)
    ),
    db: AsyncSession = Depends(get_db),
) -> VehicleResponse:
    """
    Partially updates vehicle metadata.

    Security & Authorization:
    - Municipal Admins: Permitted to update operational fields, registration number, ward, and driver assignments.
    - Ward Supervisors: Permitted to update operational fields (status, vehicle_type) ONLY for vehicles in their active wards.
      Cannot change ward assignment, unassign ward, change driver assignment, or alter registration number.
    - Other roles: Denied with HTTP 403 Forbidden.
    """
    stmt = select(Vehicle).where(Vehicle.id == vehicle_id)
    res = await db.execute(stmt)
    vehicle = res.scalars().first()
    if vehicle is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Vehicle with id '{vehicle_id}' not found.",
        )

    update_data = payload.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided for update.",
        )

    # Ward Supervisor authorization and field restriction check
    if current_user.role == UserRole.WARD_SUPERVISOR.value:
        if vehicle.assigned_ward_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors cannot modify unassigned vehicles.",
            )
        await verify_ward_access(current_user, vehicle.assigned_ward_id, db)

        if "assigned_ward_id" in update_data:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors are not authorized to modify vehicle ward assignments.",
            )
        if "assigned_driver_id" in update_data:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors are not authorized to modify vehicle driver assignments.",
            )
        if "registration_number" in update_data:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors are not authorized to modify vehicle registration numbers.",
            )

    # Admin validation for assignments and registration numbers
    if current_user.role == UserRole.MUNICIPAL_ADMIN.value:
        if "assigned_ward_id" in update_data:
            new_ward_id = update_data["assigned_ward_id"]
            if new_ward_id is not None:
                w_stmt = select(Ward).where(Ward.id == new_ward_id)
                w_res = await db.execute(w_stmt)
                if w_res.scalars().first() is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Assigned ward with id '{new_ward_id}' not found.",
                    )

        if "assigned_driver_id" in update_data:
            new_driver_id = update_data["assigned_driver_id"]
            if new_driver_id is not None:
                d_stmt = select(User).where(User.id == new_driver_id)
                d_res = await db.execute(d_stmt)
                driver = d_res.scalars().first()
                if driver is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Assigned driver with id '{new_driver_id}' not found.",
                    )
                if driver.role != UserRole.DRIVER.value:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"User '{new_driver_id}' is not a DRIVER.",
                    )
                if driver.status != UserStatus.ACTIVE.value:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"User '{new_driver_id}' is not an ACTIVE driver.",
                    )

        if "registration_number" in update_data:
            new_reg = update_data["registration_number"]
            if new_reg != vehicle.registration_number:
                reg_stmt = select(Vehicle).where(
                    Vehicle.registration_number == new_reg,
                    Vehicle.id != vehicle.id,
                )
                reg_res = await db.execute(reg_stmt)
                if reg_res.scalars().first() is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Vehicle with registration number '{new_reg}' already exists.",
                    )

    try:
        if "status" in update_data:
            vehicle.status = update_data["status"].value if hasattr(update_data["status"], "value") else str(update_data["status"])
        if "vehicle_type" in update_data:
            vehicle.vehicle_type = update_data["vehicle_type"].value if hasattr(update_data["vehicle_type"], "value") else str(update_data["vehicle_type"])
        if "registration_number" in update_data:
            vehicle.registration_number = update_data["registration_number"]
        if "assigned_ward_id" in update_data:
            vehicle.assigned_ward_id = update_data["assigned_ward_id"]
        if "assigned_driver_id" in update_data:
            vehicle.assigned_driver_id = update_data["assigned_driver_id"]

        await db.commit()
        await db.refresh(vehicle)
        return VehicleResponse.from_orm_model(vehicle)
    except Exception as exc:
        await db.rollback()
        logger.error("Failed to update vehicle: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating the vehicle.",
        )



@router.patch(
    "/{vehicle_id}/publication",
    response_model=VehicleResponse,
    status_code=status.HTTP_200_OK,
    summary="Update Vehicle Publication Status",
    description="Approves or revokes public map display for a vehicle. Restricted to Admins and assigned Ward Supervisors.",
)
async def update_vehicle_publication(
    vehicle_id: uuid.UUID,
    payload: PublicationUpdateRequest,
    current_user: User = Depends(
        require_roles(UserRole.MUNICIPAL_ADMIN, UserRole.WARD_SUPERVISOR)
    ),
    db: AsyncSession = Depends(get_db),
) -> VehicleResponse:
    """
    Explicitly approves or revokes publication for public map views.
    """
    stmt = select(Vehicle).where(Vehicle.id == vehicle_id)
    res = await db.execute(stmt)
    vehicle = res.scalars().first()
    if vehicle is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Vehicle with id '{vehicle_id}' not found.",
        )

    # Ward Supervisor authorization check
    if current_user.role == UserRole.WARD_SUPERVISOR.value:
        if vehicle.assigned_ward_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisor cannot manage publication of an unassigned vehicle.",
            )
        await verify_ward_access(current_user, vehicle.assigned_ward_id, db)

    vehicle.is_published = payload.is_published
    await db.commit()
    await db.refresh(vehicle)
    return VehicleResponse.from_orm_model(vehicle)


@router.post(
    "/{vehicle_id}/positions",
    response_model=VehiclePositionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest Vehicle GPS Position Telemetry",
    description="Ingests timestamped GPS position for a vehicle. Restricted to the assigned driver or authorized municipal officials.",
)
async def ingest_vehicle_position(
    vehicle_id: uuid.UUID,
    payload: VehiclePositionCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(telemetry_rate_limiter),
) -> VehiclePositionResponse:
    """
    Ingests a GPS telemetry update for a vehicle.

    Security & Authorization:
    - Drivers are strictly authorized ONLY for their currently assigned vehicle.
    - Municipal Admins may submit telemetry for any vehicle.
    - Ward Supervisors may submit telemetry ONLY for vehicles in wards they are actively assigned to.
    - Citizens and other roles are rejected with HTTP 403 Forbidden.
    - Unauthenticated requests receive HTTP 401 Unauthorized.

    Data Integrity & Freshness:
    - Verifies the vehicle exists in the database (HTTP 404 if missing).
    - Prevents simulated telemetry from initializing or overwriting genuine vehicles.
    - Constructs WGS 84 Point geometry (longitude=X, latitude=Y, srid=4326).
    - Sets received_at timestamp server-side.
    - Atomically updates vehicle's current_location and last_seen_at ONLY IF
      the reported recorded_at timestamp is >= vehicle.last_seen_at.
      Older telemetry updates are stored in history without overwriting newer snapshots.
    """
    stmt = select(Vehicle).where(Vehicle.id == vehicle_id)
    result = await db.execute(stmt)
    vehicle = result.scalars().first()
    if vehicle is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Vehicle with id '{vehicle_id}' not found.",
        )

    # Role and assignment authorization check
    if current_user.role == UserRole.DRIVER.value:
        if vehicle.assigned_driver_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not authorized to submit telemetry for this vehicle.",
            )
    elif current_user.role == UserRole.MUNICIPAL_ADMIN.value:
        pass  # Municipal dispatch / admin access permitted across all fleet
    elif current_user.role == UserRole.WARD_SUPERVISOR.value:
        if vehicle.assigned_ward_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors cannot submit telemetry for an unassigned vehicle.",
            )
        await verify_ward_access(current_user, vehicle.assigned_ward_id, db)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions for this resource.",
        )

    try:
        # Longitude is X, Latitude is Y in PostGIS WKT
        point_geom = WKTElement(
            f"POINT({payload.longitude} {payload.latitude})",
            srid=4326,
        )
        server_received_at = utc_now()

        # 1. Create historical position record
        position = VehiclePosition(
            id=uuid.uuid4(),
            vehicle_id=vehicle.id,
            location=point_geom,
            speed_kmh=payload.speed_kmh,
            heading=payload.heading,
            recorded_at=payload.recorded_at,
            received_at=server_received_at,
            is_simulated=payload.is_simulated,
        )
        db.add(position)

        # 2. Freshness check: Update vehicle's cached snapshot ONLY if this position is newer or first
        # Rule: A simulated position cannot overwrite or initialize a genuine (non-simulated) position snapshot.
        can_update_snapshot = False
        if not vehicle.is_simulated and payload.is_simulated:
            # Under NO circumstances can simulated telemetry initialize or update
            # the live snapshot of a genuine (non-simulated) municipal vehicle.
            can_update_snapshot = False
        elif vehicle.last_seen_at is None or payload.recorded_at >= vehicle.last_seen_at:
            can_update_snapshot = True

        if can_update_snapshot:
            vehicle.current_location = point_geom
            vehicle.last_seen_at = payload.recorded_at
            if vehicle.is_simulated:
                vehicle.is_simulated = payload.is_simulated

        # 3. Commit atomically
        await db.commit()
        await db.refresh(position)

        return VehiclePositionResponse.from_orm_model(position)
    except Exception as exc:
        await db.rollback()
        logger.error("Failed to ingest vehicle position: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while ingesting vehicle telemetry.",
        )


@router.get(
    "/{vehicle_id}/positions",
    response_model=List[VehiclePositionResponse],
    status_code=status.HTTP_200_OK,
    summary="Get Vehicle Position Telemetry History",
    description="Retrieves historical breadcrumb positions for a vehicle with pagination and date range filtering. Restricted to authorized municipal officials and the assigned driver.",
)
async def get_vehicle_positions(
    vehicle_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500, description="Max historical positions to retrieve"),
    start_time: Optional[datetime] = Query(default=None, description="Optional start datetime filter (UTC)"),
    end_time: Optional[datetime] = Query(default=None, description="Optional end datetime filter (UTC)"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(fleet_rate_limiter),
) -> List[VehiclePositionResponse]:
    """
    Retrieves time-series GPS positions for a vehicle.

    Security & Authorization:
    - Drivers are strictly authorized ONLY for their currently assigned vehicle.
    - Ward Supervisors are authorized ONLY for vehicles in wards they are actively assigned to.
    - Municipal Admins have city-wide access across all vehicles.
    - Citizens and other roles are rejected with HTTP 403 Forbidden.
    - Unauthenticated requests receive HTTP 401 Unauthorized.

    Filtering & Pagination:
    - Results are ordered by recorded_at DESC.
    - Optional start_time and end_time filters limit the query window.
    - Limit is capped between 1 and 500 records.
    """
    stmt = select(Vehicle).where(Vehicle.id == vehicle_id)
    result = await db.execute(stmt)
    vehicle = result.scalars().first()
    if vehicle is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Vehicle with id '{vehicle_id}' not found.",
        )

    # Authorization
    if current_user.role == UserRole.DRIVER.value:
        if vehicle.assigned_driver_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not authorized to view telemetry for this vehicle.",
            )
    elif current_user.role == UserRole.WARD_SUPERVISOR.value:
        if vehicle.assigned_ward_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ward supervisors cannot access telemetry for an unassigned vehicle.",
            )
        await verify_ward_access(current_user, vehicle.assigned_ward_id, db)
    elif current_user.role == UserRole.MUNICIPAL_ADMIN.value:
        pass
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions for this resource.",
        )

    pos_stmt = (
        select(VehiclePosition)
        .where(VehiclePosition.vehicle_id == vehicle_id)
    )
    if start_time is not None:
        pos_stmt = pos_stmt.where(VehiclePosition.recorded_at >= start_time)
    if end_time is not None:
        pos_stmt = pos_stmt.where(VehiclePosition.recorded_at <= end_time)

    resolved_limit = limit if isinstance(limit, int) else (getattr(limit, "default", 100) or 100)
    pos_stmt = pos_stmt.order_by(VehiclePosition.recorded_at.desc()).limit(resolved_limit)

    pos_res = await db.execute(pos_stmt)
    positions = pos_res.scalars().all()

    return [VehiclePositionResponse.from_orm_model(p) for p in positions]

