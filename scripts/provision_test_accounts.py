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
from datetime import datetime, date, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from geoalchemy2.elements import WKTElement

from app.core.config import settings
from app.core.security import hash_password
from app.models.enums import UserRole, UserStatus, VehicleStatus, VehicleType
from app.models.user import User, normalize_email, utc_now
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


def provision_all_test_accounts(
    session: Session,
    passwords: Dict[str, str],
    update_passwords: bool = False,
    dry_run: bool = False,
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

            if pwd and update_passwords:
                user.password_hash = hash_password(pwd)
                updated = True
                logger.info("Explicitly updated password for %s (--update-passwords).", norm_email)

            if updated:
                user.updated_at = utc_now()
                session.flush()
                summary["accounts"][key] = {
                    "id": str(user.id),
                    "email": user.email,
                    "role": user.role,
                    "action": "UPDATED",
                }
            else:
                summary["accounts"][key] = {
                    "id": str(user.id),
                    "email": user.email,
                    "role": user.role,
                    "action": "REUSED",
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
        "--dry-run",
        action="store_true",
        default=False,
        help="Perform all lookups, conflict validations, and planning without committing changes.",
    )
    parser.add_argument(
        "--update-passwords",
        action="store_true",
        default=False,
        help="Update passwords for accounts that already exist.",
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
        help="Optional path to write provisioned credentials JSON upon successful execution.",
    )

    args = parser.parse_args()

    # Determine database URL: explicitly require --db-url or RENDER_EXTERNAL_DB_URL; do not silently fall back to localhost
    target_db_url = args.db_url or get_db_url_from_env()
    if not target_db_url:
        print("Error: Target database URL is not configured.")
        print("Please set the RENDER_EXTERNAL_DB_URL environment variable or provide --db-url.")
        print("Silent fallback to local databases is disabled to prevent accidental misdirection.")
        sys.exit(1)

    target_db_url = target_db_url.strip().strip("'\"")
    if not (target_db_url.startswith("postgres://") or target_db_url.startswith("postgresql://") or target_db_url.startswith("postgresql+psycopg2://")):
        print("Error: The target database URL is invalid or malformed.")
        print("Expected a valid connection string starting with 'postgresql://' or 'postgres://'.")
        if target_db_url == "\x16" or len(target_db_url) < 10:
            print("Notice: The stored value appears to be a raw terminal control character (e.g. Ctrl+V).")
            print("In Windows PowerShell, use (Get-Clipboard).Trim() or right-click to paste.")
        sys.exit(1)

    # Normalize driver prefix for sync SQLAlchemy
    if target_db_url.startswith("postgres://"):
        target_db_url = target_db_url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif target_db_url.startswith("postgresql://") and not target_db_url.startswith("postgresql+psycopg2://"):
        target_db_url = target_db_url.replace("postgresql://", "postgresql+psycopg2://", 1)

    # Guard check for production hosts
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
    try:
        engine_ver = create_engine(target_db_url, pool_pre_ping=True)
        with Session(engine_ver) as ver_sess:
            rev_row = ver_sess.execute(text("SELECT version_num FROM alembic_version;")).first()
            current_rev = rev_row[0] if rev_row else "None"
            print(f"[VERIFIED] Target database schema revision: {current_rev}")
        engine_ver.dispose()
    except Exception as exc:
        logger.warning("Could not introspect alembic_version: %s", exc)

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

    # Execute inside transaction
    engine = create_engine(target_db_url, pool_pre_ping=True)
    try:
        with Session(engine) as session:
            try:
                summary = provision_all_test_accounts(
                    session,
                    passwords=passwords,
                    update_passwords=args.update_passwords,
                    dry_run=args.dry_run,
                )
                if not args.dry_run:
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
                            print(f"  Password:  [PRESERVED EXISTING PASSWORD]")
                        else:
                            print(f"  Password:  {passwords[key]}")
                        print("-" * 50)

                    if args.output_credentials_file:
                        import json
                        out_data = {
                            spec["key"]: {
                                "role": spec["role"],
                                "name": spec["full_name"],
                                "email": spec["email"],
                                "password": passwords[spec["key"]],
                                "portal": spec["portal"],
                                "dashboard": spec["dashboard"],
                            }
                            for spec in ACCOUNT_SPECS
                        }
                        with open(args.output_credentials_file, "w") as out_f:
                            json.dump(out_data, out_f, indent=2)
                        print(f"\n[INFO] Saved credentials record to: {args.output_credentials_file}")

            except Exception as exc:
                session.rollback()
                print(f"\n[ERROR] Provisioning failed and was rolled back cleanly: {exc}")
                sys.exit(3)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
