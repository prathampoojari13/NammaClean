"""
Administrative Provisioning Script for NammaClean Production Test Accounts & Dependencies.

Provisions dedicated test accounts and minimum legitimate dependencies across all dashboards:
1. Ward 4 (BBMP-W004) - Yelahanka Satellite Town & Avalahalli Corridor
2. Muster Point - Yelahanka Satellite Town Muster Depot (150m geofence)
3. Citizen - NammaClean Test Citizen (nammaclean.citizen.test@gmail.com)
4. Municipal Admin / Officer - NammaClean Test Officer (nammaclean.officer.test@gmail.com, BBMP-ADM-042)
5. Sanitation Worker - Pratik Gokavi (pratikgokavi2007@gmail.com, BBMP-WRK-042)
6. Driver - NammaClean Test Driver (nammaclean.driver.test@gmail.com, BBMP-DRV-042)
7. Ward Supervisor - NammaClean Test Supervisor (nammaclean.supervisor.test@gmail.com, BBMP-SUP-042)
8. User Ward Assignments for Worker, Driver, and Supervisor
9. Worker Schedule for Pratik Gokavi (pilot-24x7 all-hour window for live testing)
10. Test Vehicle (KA-50-P-0401) assigned to Driver (clearly labeled is_simulated=True)
11. Test Route (YEL-F-04) for Ward 4 (clearly labeled is_simulated=True)

Safety Features:
- Fully idempotent: Reuses existing records without duplicates.
- Strict password policy: 16+ characters, Argon2id hashing.
- Conflict detection: Refuses to overwrite conflicting roles or employee IDs.
- Fail-closed transactions: Atomic transaction rolled back on any error or dry-run.
- Production guard: Enforces --confirm-production on remote/cloud databases.
- Supports --dry-run for complete pre-execution simulation.
"""

import os
import sys
import uuid
import string
import secrets
import argparse
import logging
import subprocess
import tempfile
from datetime import datetime, date, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple, Set

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import Session
from geoalchemy2.elements import WKTElement

from app.core.config import settings
from app.core.security import hash_password
from app.models.enums import UserRole, UserStatus, VehicleStatus, VehicleType
from app.models.user import User, normalize_email, utc_now
from app.models.refresh_token import RefreshToken
from app.models.ward import Ward, UserWardAssignment
from app.models.attendance import MusterPoint
from app.models.schedule import WorkerSchedule
from app.models.vehicle import Vehicle
from app.models.route import CollectionRoute

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("provision_test_accounts")

# Well-known pilot identifiers
WARD_CODE = "BBMP-W004"
WARD_NAME = "Ward 4 - Yelahanka Satellite Town & Avalahalli Corridor"
WARD_BOUNDARY_WKT = (
    "MULTIPOLYGON(((77.5580 13.0850, 77.6150 13.0850, 77.6150 13.1420, "
    "77.5580 13.1420, 77.5580 13.0850)))"
)

MUSTER_NAME = "Yelahanka Satellite Town Muster Depot"
MUSTER_LOCATION_WKT = "POINT(77.5895 13.0985)"
MUSTER_RADIUS = 150

VEHICLE_REG = "KA-50-P-0401"
ROUTE_CODE = "YEL-F-04"
ROUTE_NAME = "Yelahanka – BMSIT&M Avalahalli Corridor Route"
ROUTE_PATH_WKT = (
    "LINESTRING(77.5895 13.0985, 77.5830 13.1080, 77.5750 13.1190, "
    "77.5700 13.1270, 77.5685 13.1331)"
)

STAGING_EXPECTED_HOST = "ep-shy-sky-bddf022d-pooler.c-8.us-east-2.aws.neon.tech"
STAGING_EXPECTED_DB = "neondb"
STAGING_EXPECTED_REVISION = "c3d4e5f6a7b8"

# Test Accounts Configuration
ACCOUNT_SPECS = [
    {
        "key": "citizen",
        "email": "nammaclean.citizen.test@gmail.com",
        "full_name": "NammaClean Test Citizen",
        "role": UserRole.CITIZEN.value,
        "official_id": None,
        "phone_number": "+91 98450 00041",
        "locality": "Yelahanka Satellite Town",
        "address": "Sector 4, Yelahanka New Town, Bengaluru",
        "portal": "/login",
        "dashboard": "/citizen",
    },
    {
        "key": "officer",
        "email": "nammaclean.officer.test@gmail.com",
        "full_name": "NammaClean Test Officer",
        "role": UserRole.MUNICIPAL_ADMIN.value,
        "official_id": "BBMP-ADM-042",
        "phone_number": "+91 98450 00042",
        "locality": "Yelahanka Satellite Town",
        "address": "BBMP Head Office, Corporation Circle, Bengaluru",
        "portal": "/login/official",
        "dashboard": "/supervisor",
    },
    {
        "key": "worker",
        "email": "pratikgokavi2007@gmail.com",
        "full_name": "Pratik Gokavi",
        "role": UserRole.SANITATION_WORKER.value,
        "official_id": "BBMP-WRK-042",
        "phone_number": "+91 98450 12345",
        "locality": "Yelahanka Satellite Town",
        "address": "Sector 4, Yelahanka New Town, Bengaluru",
        "portal": "/login/staff",
        "dashboard": "/worker",
    },
    {
        "key": "driver",
        "email": "nammaclean.driver.test@gmail.com",
        "full_name": "NammaClean Test Driver",
        "role": UserRole.DRIVER.value,
        "official_id": "BBMP-DRV-042",
        "phone_number": "+91 98450 00043",
        "locality": "Yelahanka Satellite Town",
        "address": "Sector 4, Yelahanka New Town, Bengaluru",
        "portal": "/login/staff",
        "dashboard": "/driver",
    },
    {
        "key": "supervisor",
        "email": "nammaclean.supervisor.test@gmail.com",
        "full_name": "NammaClean Test Supervisor",
        "role": UserRole.WARD_SUPERVISOR.value,
        "official_id": "BBMP-SUP-042",
        "phone_number": "+91 98450 00044",
        "locality": "Yelahanka Satellite Town",
        "address": "BBMP Sub-Division Office, Yelahanka New Town, Bengaluru",
        "portal": "/login/official",
        "dashboard": "/supervisor",
    },
]


class ProvisioningError(Exception):
    """Raised when provisioning cannot safely proceed due to conflicting state."""
    pass


def generate_secure_password(length: int = 18) -> str:
    """Generates a cryptographically strong unique password meeting all policies."""
    chars = string.ascii_letters + string.digits + "!@#$%^&*"
    while True:
        pwd = "".join(secrets.choice(chars) for _ in range(length))
        has_upper = any(c.isupper() for c in pwd)
        has_lower = any(c.islower() for c in pwd)
        has_digit = any(c.isdigit() for c in pwd)
        has_sym = any(c in "!@#$%^&*" for c in pwd)
        if has_upper and has_lower and has_digit and has_sym:
            return pwd


def validate_password_policy(password: str) -> None:
    """Enforces application password policy (minimum 16 chars for test accounts)."""
    if not password or len(password) < 16:
        raise ValueError("Password must be at least 16 characters long.")
    if len(password) > 128:
        raise ValueError("Password must not exceed 128 characters.")


def is_production_database_url(db_url: str) -> bool:
    """Detects whether database URL targets a remote or production host."""
    url_lower = db_url.lower()
    local_identifiers = ("localhost", "127.0.0.1", "::1", "nammaclean_test_db")
    from urllib.parse import urlparse
    parsed = urlparse(url_lower)
    hostname = parsed.hostname or ""
    if hostname in local_identifiers and "render" not in url_lower and "onrender" not in url_lower:
        return False
    return True


def normalize_sync_db_url(raw_url: str, source_label: str = "Target database URL") -> str:
    """Validates scheme and normalizes a PostgreSQL URL for sync psycopg2 SQLAlchemy without leaking secrets."""
    from urllib.parse import urlparse

    cleaned = (raw_url or "").strip().strip("'\"")
    if not cleaned:
        raise ProvisioningError(
            f"{source_label} is empty (expected a postgres:// or postgresql:// URL)."
        )
    if cleaned.lower().startswith("psql ") or cleaned.lower() == "psql":
        raise ProvisioningError(
            f"{source_label} is malformed: starts with 'psql' command prefix instead of postgres:// or postgresql://."
        )
    if "://" in cleaned:
        prefix = cleaned.split("://", 1)[0]
        if "=" in prefix:
            raise ProvisioningError(
                f"{source_label} is malformed: includes a 'KEY=' prefix before the postgres:// or postgresql:// scheme."
            )
    if not (
        cleaned.startswith("postgres://")
        or cleaned.startswith("postgresql://")
        or cleaned.startswith("postgresql+psycopg2://")
    ):
        raise ProvisioningError(
            f"{source_label} is invalid or malformed (expected postgres:// or postgresql://)."
        )

    parsed = urlparse(cleaned)
    if not parsed.hostname:
        raise ProvisioningError(
            f"{source_label} is malformed: missing database hostname."
        )

    if cleaned.startswith("postgres://"):
        return cleaned.replace("postgres://", "postgresql+psycopg2://", 1)
    if cleaned.startswith("postgresql://") and not cleaned.startswith("postgresql+psycopg2://"):
        return cleaned.replace("postgresql://", "postgresql+psycopg2://", 1)
    return cleaned


def resolve_target_db_url(db_url_arg: Optional[str], target_staging: bool = False) -> str:
    """
    Resolves the target database URL.
    When target_staging=True, requires an explicit in-process staging URL
    (db_url_arg, STAGING_DATABASE_URL, or RENDER_EXTERNAL_DB_URL) and NEVER
    falls back to DATABASE_URL or Windows HKCU registry settings.
    """
    if not target_staging:
        if db_url_arg is not None:
            return normalize_sync_db_url(db_url_arg, source_label="--db-url")
        resolved = get_db_url_from_env()
        if not resolved:
            raise ProvisioningError(
                "Target database URL is not configured. Set RENDER_EXTERNAL_DB_URL or pass --db-url."
            )
        return normalize_sync_db_url(resolved, source_label="Target database URL")

    if db_url_arg is not None:
        return normalize_sync_db_url(db_url_arg, source_label="--db-url")

    if "STAGING_DATABASE_URL" in os.environ:
        return normalize_sync_db_url(
            os.environ["STAGING_DATABASE_URL"],
            source_label="STAGING_DATABASE_URL",
        )

    if "RENDER_EXTERNAL_DB_URL" in os.environ:
        render_env = (os.environ.get("RENDER_EXTERNAL_DB_URL") or "").strip()
        if render_env:
            return normalize_sync_db_url(render_env, source_label="RENDER_EXTERNAL_DB_URL")

    raise ProvisioningError(
        "Staging target requires an explicit process-level STAGING_DATABASE_URL, "
        "RENDER_EXTERNAL_DB_URL, or --db-url; inherited DATABASE_URL and registry fallbacks are disabled."
    )


def validate_staging_target_url(normalized_url: str) -> Tuple[str, int, str]:
    """
    Fail-closed validation of the staging Neon host and database name.
    Returns sanitized (hostname, port, database_name) without exposing credentials.
    """
    from urllib.parse import urlparse

    parsed = urlparse(normalized_url)
    hostname = (parsed.hostname or "").lower()
    port = parsed.port or 5432
    db_name = parsed.path.lstrip("/").split("?")[0]

    if hostname != STAGING_EXPECTED_HOST or db_name != STAGING_EXPECTED_DB:
        raise ProvisioningError(
            f"STAGING GUARD ABORT: Target host '{hostname or 'unknown'}' / database '{db_name or 'unknown'}' "
            f"does not match expected staging '{STAGING_EXPECTED_HOST}' / '{STAGING_EXPECTED_DB}'."
        )
    return hostname, port, db_name


def default_credentials_output_path() -> Path:
    """Returns a unique default credentials output path outside the repository."""
    return Path(tempfile.gettempdir()) / f"nammaclean_credentials_{uuid.uuid4().hex[:8]}.json"


def write_secure_credentials_file(output_path: Path, out_data: Dict[str, Any]) -> Path:
    """
    Writes provisioned credentials to a new file without overwriting existing files,
    applying restrictive OS permissions (0600 on POSIX; best-effort icacls on Windows).
    """
    import json

    target_path = Path(output_path).expanduser().resolve()
    if target_path.exists():
        raise ProvisioningError(
            f"Refusing to overwrite existing credentials file: {target_path}"
        )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(target_path), flags, 0o600)
    except FileExistsError as exc:
        raise ProvisioningError(
            f"Refusing to overwrite existing credentials file: {target_path}"
        ) from exc

    with os.fdopen(fd, "w", encoding="utf-8") as out_f:
        json.dump(out_data, out_f, indent=2)

    if os.name == "nt":
        username = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
        if not username:
            target_path.unlink(missing_ok=True)
            raise ProvisioningError(
                "Could not determine Windows username to apply restrictive ACLs on credentials file."
            )
        try:
            subprocess.run(
                ["icacls", str(target_path), "/inheritance:r", "/grant:r", f"{username}:F"],
                check=True,
                capture_output=True,
            )
        except (subprocess.CalledProcessError, OSError) as exc:
            target_path.unlink(missing_ok=True)
            raise ProvisioningError(
                f"Failed to apply restrictive Windows ACLs to credentials file ({type(exc).__name__})."
            ) from exc
    else:
        try:
            os.chmod(target_path, 0o600)
        except OSError as exc:
            target_path.unlink(missing_ok=True)
            raise ProvisioningError(
                f"Failed to apply restrictive POSIX permissions to credentials file ({type(exc).__name__})."
            ) from exc

    return target_path


def validate_staging_revision(current_rev: Optional[str]) -> None:
    """Fail-closed validation of the staging Alembic migration revision."""
    if current_rev != STAGING_EXPECTED_REVISION:
        raise ProvisioningError(
            f"STAGING GUARD ABORT: Database Alembic revision '{current_rev}' "
            f"does not match expected '{STAGING_EXPECTED_REVISION}'."
        )


def resolve_update_password_keys(targets: Optional[List[str]]) -> Optional[Set[str]]:
    """
    Validates --update-password-for values against ACCOUNT_SPECS keys or emails.
    Returns None if no targeted accounts were specified; raises ProvisioningError on unknown identifiers.
    """
    if not targets:
        return None

    lookup: Dict[str, str] = {}
    for spec in ACCOUNT_SPECS:
        lookup[spec["key"].lower()] = spec["key"]
        lookup[normalize_email(spec["email"])] = spec["key"]

    resolved: Set[str] = set()
    for raw in targets:
        cleaned = (raw or "").strip().lower()
        if not cleaned or cleaned not in lookup:
            raise ProvisioningError(
                f"Unknown account identifier for --update-password-for: '{raw}'. "
                f"Valid keys: {', '.join(s['key'] for s in ACCOUNT_SPECS)}."
            )
        resolved.add(lookup[cleaned])
    return resolved


def provision_all_test_accounts(
    session: Session,
    passwords: Dict[str, str],
    update_passwords: bool = False,
    dry_run: bool = False,
    update_password_keys: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """
    Provisions or verifies all test accounts and dependencies idempotently.
    Does not commit; transaction ownership remains with the caller.
    """
    summary: Dict[str, Any] = {
        "ward": {},
        "muster_point": {},
        "accounts": {},
        "assignments": {},
        "schedule": {},
        "vehicle": {},
        "route": {},
    }

    # 1. Resolve or Create Ward 4
    stmt_ward = select(Ward).where(Ward.ward_code == WARD_CODE)
    existing_ward = session.execute(stmt_ward).scalars().first()

    if existing_ward:
        ward = existing_ward
        summary["ward"] = {"id": str(ward.id), "code": ward.ward_code, "action": "REUSED"}
        logger.info("Found existing ward: %s (id: %s)", ward.ward_code, ward.id)
    else:
        ward = Ward(
            id=uuid.uuid4(),
            ward_code=WARD_CODE,
            display_name=WARD_NAME,
            boundary=WKTElement(WARD_BOUNDARY_WKT, srid=4326),
        )
        session.add(ward)
        session.flush()
        summary["ward"] = {"id": str(ward.id), "code": ward.ward_code, "action": "CREATED"}
        logger.info("Created ward: %s (id: %s)", ward.ward_code, ward.id)

    # 2. Resolve or Create Muster Depot
    stmt_mp = select(MusterPoint).where(
        MusterPoint.ward_id == ward.id,
        MusterPoint.name == MUSTER_NAME,
    )
    existing_mp = session.execute(stmt_mp).scalars().first()

    if existing_mp:
        muster_point = existing_mp
        if not muster_point.is_active:
            muster_point.is_active = True
            session.flush()
            summary["muster_point"] = {"id": str(muster_point.id), "action": "REACTIVATED"}
        else:
            summary["muster_point"] = {"id": str(muster_point.id), "action": "REUSED"}
        logger.info("Found existing muster point: %s (id: %s)", muster_point.name, muster_point.id)
    else:
        muster_point = MusterPoint(
            id=uuid.uuid4(),
            ward_id=ward.id,
            name=MUSTER_NAME,
            location=WKTElement(MUSTER_LOCATION_WKT, srid=4326),
            geofence_radius_meters=MUSTER_RADIUS,
            is_active=True,
        )
        session.add(muster_point)
        session.flush()
        summary["muster_point"] = {"id": str(muster_point.id), "action": "CREATED"}
        logger.info("Created muster point: %s (id: %s)", muster_point.name, muster_point.id)

    # 3. Resolve or Create Users
    user_objects: Dict[str, User] = {}
    for spec in ACCOUNT_SPECS:
        key = spec["key"]
        norm_email = normalize_email(spec["email"])
        pwd = passwords.get(key)
        if pwd:
            validate_password_policy(pwd)

        stmt_user = select(User).where(User.email == norm_email)
        existing_user = session.execute(stmt_user).scalars().first()

        if existing_user:
            # Check role conflict
            if existing_user.role != spec["role"]:
                raise ProvisioningError(
                    f"Conflict: Account '{norm_email}' exists with role '{existing_user.role}', "
                    f"expected '{spec['role']}'. Refusing to overwrite user identity."
                )
            # Check official ID conflict
            if spec["official_id"] and existing_user.official_id and existing_user.official_id != spec["official_id"]:
                raise ProvisioningError(
                    f"Conflict: Account '{norm_email}' has conflicting official ID "
                    f"'{existing_user.official_id}' (expected '{spec['official_id']}')."
                )

            user = existing_user
            updated = False
            if user.status != UserStatus.ACTIVE.value:
                user.status = UserStatus.ACTIVE.value
                updated = True
            if spec["official_id"] and not user.official_id:
                user.official_id = spec["official_id"]
                updated = True
            if not user.ward_id:
                user.ward_id = ward.id
                updated = True

            sessions_revoked = 0
            should_update_password = bool(pwd) and (
                key in update_password_keys
                if update_password_keys is not None
                else update_passwords
            )
            if should_update_password:
                user.password_hash = hash_password(pwd)
                updated = True
                revoked_res = session.execute(
                    update(RefreshToken)
                    .where(
                        RefreshToken.user_id == user.id,
                        RefreshToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=utc_now())
                )
                sessions_revoked = int(revoked_res.rowcount or 0)
                mode_flag = "--update-password-for" if update_password_keys is not None else "--update-passwords"
                logger.info(
                    "Explicitly updated password and revoked %d active refresh session(s) for %s (%s).",
                    sessions_revoked,
                    norm_email,
                    mode_flag,
                )

            if updated:
                user.updated_at = utc_now()
                session.flush()
                summary["accounts"][key] = {
                    "id": str(user.id),
                    "email": user.email,
                    "role": user.role,
                    "action": "UPDATED",
                    "sessions_revoked": sessions_revoked,
                }
            else:
                summary["accounts"][key] = {
                    "id": str(user.id),
                    "email": user.email,
                    "role": user.role,
                    "action": "REUSED",
                    "sessions_revoked": 0,
                }
            logger.info("Found existing user account: %s (%s)", user.email, user.role)
        else:
            # Check if official_id is taken by another account
            if spec["official_id"]:
                stmt_off = select(User).where(User.official_id == spec["official_id"])
                conflicting_off = session.execute(stmt_off).scalars().first()
                if conflicting_off:
                    raise ProvisioningError(
                        f"Conflict: Employee ID '{spec['official_id']}' is already assigned to "
                        f"account {conflicting_off.email}."
                    )

            if not pwd:
                raise ValueError(f"Password required to create new account for {norm_email}.")

            user = User(
                id=uuid.uuid4(),
                email=norm_email,
                password_hash=hash_password(pwd),
                role=spec["role"],
                status=UserStatus.ACTIVE.value,
                full_name=spec["full_name"],
                official_id=spec["official_id"],
                phone_number=spec["phone_number"],
                ward_id=ward.id,
                locality=spec["locality"],
                address=spec["address"],
            )
            session.add(user)
            session.flush()
            summary["accounts"][key] = {
                "id": str(user.id),
                "email": user.email,
                "role": user.role,
                "action": "CREATED",
            }
            logger.info("Created user account: %s (%s)", user.email, user.role)

        user_objects[key] = user

    # 4. Resolve or Create UserWardAssignments for operational personnel
    for op_key in ["worker", "driver", "supervisor"]:
        op_user = user_objects[op_key]
        stmt_assign = select(UserWardAssignment).where(
            UserWardAssignment.user_id == op_user.id,
            UserWardAssignment.ward_id == ward.id,
            UserWardAssignment.revoked_at.is_(None),
        )
        existing_assign = session.execute(stmt_assign).scalars().first()

        if existing_assign:
            summary["assignments"][op_key] = {"id": str(existing_assign.id), "action": "REUSED"}
            logger.info("Found active ward assignment for %s: id=%s", op_user.email, existing_assign.id)
        else:
            assign = UserWardAssignment(
                id=uuid.uuid4(),
                user_id=op_user.id,
                ward_id=ward.id,
                assigned_at=utc_now(),
            )
            session.add(assign)
            session.flush()
            summary["assignments"][op_key] = {"id": str(assign.id), "action": "CREATED"}
            logger.info("Created active ward assignment for %s: id=%s", op_user.email, assign.id)

    # 5. Resolve or Create Worker Schedule for Pilot Worker (24x7 all-hour window for live testing)
    worker_user = user_objects["worker"]
    stmt_sched = select(WorkerSchedule).where(
        WorkerSchedule.worker_id == worker_user.id,
        WorkerSchedule.ward_id == ward.id,
        WorkerSchedule.is_active == True,
    )
    existing_sched = session.execute(stmt_sched).scalars().first()

    if existing_sched:
        summary["schedule"] = {"id": str(existing_sched.id), "action": "REUSED"}
        logger.info("Found active schedule for worker: id=%s", existing_sched.id)
    else:
        sched = WorkerSchedule(
            id=uuid.uuid4(),
            worker_id=worker_user.id,
            ward_id=ward.id,
            route_id=None,
            days_of_week=[1, 2, 3, 4, 5, 6, 7],
            shift_start_time="06:00",
            shift_end_time="22:00",
            check_in_start_time="00:00",
            check_in_end_time="23:59",
            check_out_start_time="14:00",
            check_out_end_time="23:59",
            grace_period_minutes=15,
            timezone="Asia/Kolkata",
            effective_from=date(2026, 1, 1),
            is_active=True,
        )
        session.add(sched)
        session.flush()
        summary["schedule"] = {"id": str(sched.id), "action": "CREATED"}
        logger.info("Created 24x7 pilot schedule for worker: id=%s", sched.id)

    # 6. Resolve or Create Test Fleet Vehicle for Driver
    driver_user = user_objects["driver"]
    stmt_veh = select(Vehicle).where(Vehicle.registration_number == VEHICLE_REG)
    existing_veh = session.execute(stmt_veh).scalars().first()

    if existing_veh:
        veh = existing_veh
        veh_updated = False
        if veh.assigned_driver_id != driver_user.id:
            veh.assigned_driver_id = driver_user.id
            veh_updated = True
        if veh.assigned_ward_id != ward.id:
            veh.assigned_ward_id = ward.id
            veh_updated = True
        if veh_updated:
            session.flush()
            summary["vehicle"] = {"id": str(veh.id), "reg": veh.registration_number, "action": "UPDATED"}
        else:
            summary["vehicle"] = {"id": str(veh.id), "reg": veh.registration_number, "action": "REUSED"}
        logger.info("Found existing test vehicle: %s (id: %s)", veh.registration_number, veh.id)
    else:
        veh = Vehicle(
            id=uuid.uuid4(),
            registration_number=VEHICLE_REG,
            vehicle_type=VehicleType.COMPACTOR_TRUCK.value,
            status=VehicleStatus.IDLE.value,
            assigned_ward_id=ward.id,
            assigned_driver_id=driver_user.id,
            current_location=WKTElement(MUSTER_LOCATION_WKT, srid=4326),
            last_seen_at=utc_now(),
            is_simulated=True,
            is_published=True,
        )
        session.add(veh)
        session.flush()
        summary["vehicle"] = {"id": str(veh.id), "reg": veh.registration_number, "action": "CREATED"}
        logger.info("Created test vehicle: %s (id: %s, assigned to driver)", veh.registration_number, veh.id)

    # 7. Resolve or Create Test Route for Ward 4
    stmt_rt = select(CollectionRoute).where(CollectionRoute.route_code == ROUTE_CODE)
    existing_rt = session.execute(stmt_rt).scalars().first()

    if existing_rt:
        summary["route"] = {"id": str(existing_rt.id), "code": existing_rt.route_code, "action": "REUSED"}
        logger.info("Found existing test route: %s (id: %s)", existing_rt.route_code, existing_rt.id)
    else:
        rt = CollectionRoute(
            id=uuid.uuid4(),
            ward_id=ward.id,
            name=ROUTE_NAME,
            route_code=ROUTE_CODE,
            route_path=WKTElement(ROUTE_PATH_WKT, srid=4326),
            is_active=True,
            is_published=True,
            is_simulated=True,
        )
        session.add(rt)
        session.flush()
        summary["route"] = {"id": str(rt.id), "code": rt.route_code, "action": "CREATED"}
        logger.info("Created test route: %s (id: %s)", rt.route_code, rt.id)

    if dry_run:
        logger.info("[DRY RUN] All validations succeeded. Rolling back session cleanly.")
        session.rollback()

    return summary


def get_db_url_from_env() -> Optional[str]:
    """Retrieves target database URL from environment or Windows user registry without exposing secrets."""
    for key in ["RENDER_EXTERNAL_DB_URL", "DATABASE_URL"]:
        val = os.environ.get(key)
        if val:
            return val
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as reg_key:
                for key in ["RENDER_EXTERNAL_DB_URL", "DATABASE_URL"]:
                    try:
                        val, _ = winreg.QueryValueEx(reg_key, key)
                        if val:
                            return str(val)
                    except FileNotFoundError:
                        continue
        except Exception:
            pass
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Comprehensive administrative provisioning tool for NammaClean test accounts and dependencies."
    )
    parser.add_argument(
        "--db-url",
        dest="db_url",
        default=None,
        help="Target database sync connection URL (overrides .env / settings.sync_database_url).",
    )
    parser.add_argument(
        "--confirm-production",
        action="store_true",
        default=False,
        help="Required explicit confirmation when targeting a production/cloud database.",
    )
    parser.add_argument(
        "--target-staging",
        action="store_true",
        default=False,
        help="Enforce strict fail-closed staging Neon target (host, db, revision, no registry/DATABASE_URL fallback).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Perform all lookups, conflict validations, and planning without committing changes.",
    )
    parser.add_argument(
        "--update-passwords",
        action="store_true",
        default=False,
        help="Update passwords for all existing test accounts in ACCOUNT_SPECS.",
    )
    parser.add_argument(
        "--update-password-for",
        dest="update_password_for",
        action="append",
        default=None,
        help=(
            "Target a single account (ACCOUNT_SPECS key such as 'officer' or registered email) "
            "for password reset and refresh-token revocation without modifying other accounts. "
            "May be passed multiple times; always writes credentials via --output-credentials-file "
            "or a unique system-temp file without printing passwords."
        ),
    )
    parser.add_argument(
        "--passwords-file",
        dest="passwords_file",
        default=None,
        help="Path to JSON file with pre-defined initial passwords mapping role/key to password.",
    )
    parser.add_argument(
        "--output-credentials-file",
        dest="output_credentials_file",
        default=None,
        help="Optional path (recommended outside the repo, e.g. in system temp) to write provisioned credentials JSON without printing passwords to stdout.",
    )

    args = parser.parse_args()

    try:
        update_password_keys = resolve_update_password_keys(args.update_password_for)
    except ProvisioningError as exc:
        print(f"Error: {exc}")
        sys.exit(2)

    # Determine and normalize target database URL (never silently fall back to localhost or, in staging mode, to inherited production settings)
    try:
        target_db_url = resolve_target_db_url(args.db_url, target_staging=args.target_staging)
        if args.target_staging:
            validate_staging_target_url(target_db_url)
    except ProvisioningError as exc:
        print(f"Error: {exc}")
        sys.exit(2 if args.target_staging else 1)

    # Guard check for production/remote hosts
    is_prod = is_production_database_url(target_db_url)
    if is_prod and not args.confirm_production and not args.dry_run:
        print("\n" + "=" * 70)
        print("SECURITY ABORT:")
        print("Target database appears to be non-local or production.")
        print("To prevent accidental writes, you MUST pass --confirm-production.")
        print("Or use --dry-run to inspect the plan safely.")
        print("=" * 70 + "\n")
        sys.exit(2)

    # Sanitize and verify target database identity without printing secrets
    from urllib.parse import urlparse
    parsed_db = urlparse(target_db_url)
    db_clean_name = parsed_db.path.lstrip("/").split("?")[0]
    db_clean_host = parsed_db.hostname or "unknown"
    db_clean_port = parsed_db.port or 5432
    db_clean_user = parsed_db.username or "unknown"

    print("\n" + "-" * 70)
    print("TARGET DATABASE VERIFICATION:")
    print(f"  Database Name: {db_clean_name}")
    print(f"  Target Host:   {db_clean_host}:{db_clean_port}")
    print(f"  Database User: {db_clean_user}")
    print(f"  Mode:          {'DRY RUN (Simulated, Rollback guaranteed)' if args.dry_run else 'LIVE PROVISIONING'}")
    print("-" * 70 + "\n")

    # Verify migration revision on target database
    current_rev: Optional[str] = None
    try:
        engine_ver = create_engine(target_db_url, pool_pre_ping=True)
        with Session(engine_ver) as ver_sess:
            rev_row = ver_sess.execute(text("SELECT version_num FROM alembic_version;")).first()
            current_rev = rev_row[0] if rev_row else None
            print(f"[VERIFIED] Target database schema revision: {current_rev}")
        engine_ver.dispose()
    except Exception as exc:
        if args.target_staging:
            print(f"STAGING GUARD ABORT: Could not verify alembic_version ({type(exc).__name__}).")
            sys.exit(2)
        logger.warning("Could not introspect alembic_version: %s", exc)

    if args.target_staging:
        try:
            validate_staging_revision(current_rev)
        except ProvisioningError as exc:
            print(f"Error: {exc}")
            sys.exit(2)

    # Check which accounts already exist to determine password requirements
    existing_emails = set()
    try:
        engine_chk = create_engine(target_db_url, pool_pre_ping=True)
        with Session(engine_chk) as chk_sess:
            for spec in ACCOUNT_SPECS:
                norm = normalize_email(spec["email"])
                if chk_sess.execute(select(User).where(User.email == norm)).scalars().first():
                    existing_emails.add(spec["key"])
        engine_chk.dispose()
    except Exception as exc:
        logger.warning("Could not pre-check existing accounts: %s", exc)

    # Generate or load passwords
    passwords: Dict[str, str] = {}
    if args.passwords_file and Path(args.passwords_file).exists():
        import json
        with open(args.passwords_file, "r") as pf:
            passwords = json.load(pf)

    for spec in ACCOUNT_SPECS:
        key = spec["key"]
        if key not in passwords or not passwords[key]:
            # Generate a cryptographically strong 18-character password
            passwords[key] = generate_secure_password(18)

    # Fail before any DB writes if --output-credentials-file already exists
    if args.output_credentials_file and not args.dry_run:
        target_creds_path = Path(args.output_credentials_file).expanduser().resolve()
        if target_creds_path.exists():
            print(f"Error: Refusing to overwrite existing credentials file: {target_creds_path}")
            sys.exit(2)

    # Execute inside transaction
    engine = create_engine(target_db_url, pool_pre_ping=True)
    try:
        with Session(engine) as session:
            saved_path: Optional[Path] = None
            try:
                summary = provision_all_test_accounts(
                    session,
                    passwords=passwords,
                    update_passwords=args.update_passwords,
                    dry_run=args.dry_run,
                    update_password_keys=update_password_keys,
                )
                if not args.dry_run:
                    if args.output_credentials_file or update_password_keys is not None:
                        creds_target = (
                            Path(args.output_credentials_file)
                            if args.output_credentials_file
                            else default_credentials_output_path()
                        )
                        out_specs = (
                            [s for s in ACCOUNT_SPECS if s["key"] in update_password_keys]
                            if update_password_keys is not None
                            else ACCOUNT_SPECS
                        )
                        out_data = {
                            spec["key"]: {
                                "role": spec["role"],
                                "name": spec["full_name"],
                                "email": spec["email"],
                                "password": passwords[spec["key"]],
                                "portal": spec["portal"],
                                "dashboard": spec["dashboard"],
                            }
                            for spec in out_specs
                        }
                        saved_path = write_secure_credentials_file(creds_target, out_data)
                    session.commit()
                    print("\n" + "=" * 70)
                    print("[SUCCESS] Production test accounts and dependencies provisioned:")
                    print("=" * 70)
                else:
                    print("\n" + "=" * 70)
                    print("[DRY RUN COMPLETE] Simulated provisioning plan (Zero DB commits):")
                    print("=" * 70)

                print(f"  - WARD: {summary['ward'].get('action')} ({summary['ward'].get('code')})")
                print(f"  - MUSTER DEPOT: {summary['muster_point'].get('action')} (ID: {summary['muster_point'].get('id')})")
                print(f"  - FLEET VEHICLE: {summary['vehicle'].get('action')} ({summary['vehicle'].get('reg')})")
                print(f"  - ROUTE: {summary['route'].get('action')} ({summary['route'].get('code')})")
                print(f"  - WORKER SCHEDULE: {summary['schedule'].get('action')} (ID: {summary['schedule'].get('id')})")

                print("\nAccounts Plan:")
                for spec in ACCOUNT_SPECS:
                    key = spec["key"]
                    acc_info = summary["accounts"].get(key, {})
                    action = acc_info.get("action", "UNKNOWN")
                    print(f"  - [{spec['role']}] {spec['email']}: {action} (ID: {acc_info.get('id')})")

                if not args.dry_run:
                    if saved_path is not None:
                        print("\n" + "=" * 70)
                        print("[SUCCESS] Credentials updated and written securely (stdout suppressed).")
                        print(f"[INFO] Credentials file: {saved_path}")
                        print("=" * 70)
                    else:
                        print("\n" + "=" * 70)
                        print("PROVISIONED CREDENTIALS (Secure Delivery for Testing):")
                        print("=" * 70)
                        for spec in ACCOUNT_SPECS:
                            key = spec["key"]
                            print(f"  Role:      {spec['role']}")
                            print(f"  Name:      {spec['full_name']}")
                            print(f"  Email:     {spec['email']}")
                            print(f"  Portal:    {spec['portal']}")
                            print(f"  Dashboard: {spec['dashboard']}")
                            if key in existing_emails and not args.update_passwords:
                                print("  Password:  [PRESERVED EXISTING PASSWORD]")
                            else:
                                print(f"  Password:  {passwords[key]}")
                            print("-" * 50)

            except Exception as exc:
                session.rollback()
                if saved_path is not None:
                    saved_path.unlink(missing_ok=True)
                err_detail = str(exc) if isinstance(exc, ProvisioningError) else type(exc).__name__
                print(f"\n[ERROR] Provisioning failed and was rolled back cleanly: {err_detail}")
                sys.exit(3)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
