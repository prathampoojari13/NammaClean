"""
Unit tests for the comprehensive test accounts provisioning script.
"""

import json
import os
import stat
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from unittest.mock import MagicMock, patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.core.config import settings
from app.models.enums import UserRole, UserStatus
from app.models.refresh_token import RefreshToken
from app.models.user import User
from scripts.provision_test_accounts import (
    generate_secure_password,
    validate_password_policy,
    is_production_database_url,
    normalize_sync_db_url,
    resolve_target_db_url,
    validate_staging_target_url,
    validate_staging_revision,
    resolve_update_password_keys,
    default_credentials_output_path,
    write_secure_credentials_file,
    provision_all_test_accounts,
    main as provision_main,
    ProvisioningError,
    STAGING_EXPECTED_HOST,
    STAGING_EXPECTED_DB,
    STAGING_EXPECTED_REVISION,
    ACCOUNT_SPECS,
)


def test_password_generation():
    """Verify generated passwords meet all length and complexity constraints."""
    for _ in range(10):
        pwd = generate_secure_password(18)
        assert len(pwd) == 18
        assert any(c.isupper() for c in pwd)
        assert any(c.islower() for c in pwd)
        assert any(c.isdigit() for c in pwd)
        assert any(c in "!@#$%^&*" for c in pwd)
        validate_password_policy(pwd)


def test_password_policy_rejection():
    """Verify validation fails on passwords under 16 characters or over 128."""
    with pytest.raises(ValueError, match="at least 16 characters"):
        validate_password_policy("Short123456789!")

    with pytest.raises(ValueError, match="at least 16 characters"):
        validate_password_policy("")

    with pytest.raises(ValueError, match="exceed 128 characters"):
        validate_password_policy("A" * 129)


def test_production_url_detector():
    """Verify production database URL detection."""
    assert is_production_database_url("postgresql+psycopg2://user:pass@localhost:5433/nammaclean_db") is False
    assert is_production_database_url("postgresql+psycopg2://user:pass@127.0.0.1:5433/nammaclean_db") is False
    assert is_production_database_url("postgresql://user:pass@dpg-dc3dofgm7kps73e003k0-a.singapore-postgres.render.com/nammaclean") is True
    assert is_production_database_url("postgresql+psycopg2://admin:secret@aws.rds.amazonaws.com:5432/db") is True


def test_account_specs_structure():
    """Verify all 5 requested roles and accounts are properly specified."""
    roles = [s["role"] for s in ACCOUNT_SPECS]
    assert "CITIZEN" in roles
    assert "MUNICIPAL_ADMIN" in roles
    assert "SANITATION_WORKER" in roles
    assert "DRIVER" in roles
    assert "WARD_SUPERVISOR" in roles

    emails = [s["email"] for s in ACCOUNT_SPECS]
    assert "nammaclean.citizen.test@gmail.com" in emails
    assert "nammaclean.officer.test@gmail.com" in emails
    assert "pratikgokavi2007@gmail.com" in emails
    assert "nammaclean.driver.test@gmail.com" in emails
    assert "nammaclean.supervisor.test@gmail.com" in emails


def test_staging_target_validation_accepts_expected_and_rejects_prod_or_wrong_db():
    staging_url = f"postgresql://user:secret_pass@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}?sslmode=require"
    norm = normalize_sync_db_url(staging_url)
    host, port, db = validate_staging_target_url(norm)
    assert host == STAGING_EXPECTED_HOST
    assert port == 5432
    assert db == STAGING_EXPECTED_DB

    # Reject production host without leaking credentials
    prod_url = "postgresql+psycopg2://prod_user:super_secret_pw@dpg-dc3dofgm7kps73e003k0-a.oregon-postgres.render.com:5432/nammaclean_postgis"
    with pytest.raises(ProvisioningError) as prod_exc:
        validate_staging_target_url(prod_url)
    assert "STAGING GUARD ABORT" in str(prod_exc.value)
    assert "super_secret_pw" not in str(prod_exc.value)
    assert "prod_user" not in str(prod_exc.value)

    # Reject wrong database name on staging host
    wrong_db_url = f"postgresql+psycopg2://user:secret_pw@{STAGING_EXPECTED_HOST}:5432/otherdb"
    with pytest.raises(ProvisioningError, match="STAGING GUARD ABORT"):
        validate_staging_target_url(wrong_db_url)


def test_staging_url_resolution_precedence_and_validation(monkeypatch):
    monkeypatch.delenv("STAGING_DATABASE_URL", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_DB_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@dpg-prod.render.com/nammaclean_postgis")

    # Must not fall back to DATABASE_URL or Windows registry when target_staging=True
    with pytest.raises(ProvisioningError, match="Staging target requires an explicit"):
        resolve_target_db_url(None, target_staging=True)

    # Explicit STAGING_DATABASE_URL takes precedence over inherited production RENDER_EXTERNAL_DB_URL
    staging_url = f"postgresql://u:p@{STAGING_EXPECTED_HOST}/{STAGING_EXPECTED_DB}"
    prod_url = "postgresql://u:secret_pw@dpg-prod.render.com/nammaclean_postgis"
    monkeypatch.setenv("STAGING_DATABASE_URL", staging_url)
    monkeypatch.setenv("RENDER_EXTERNAL_DB_URL", prod_url)
    resolved = resolve_target_db_url(None, target_staging=True)
    host, port, db = validate_staging_target_url(resolved)
    assert host == STAGING_EXPECTED_HOST
    assert db == STAGING_EXPECTED_DB

    # When STAGING_DATABASE_URL is unset, inherited production RENDER_EXTERNAL_DB_URL is rejected by staging guard
    monkeypatch.delenv("STAGING_DATABASE_URL", raising=False)
    fallback_prod = resolve_target_db_url(None, target_staging=True)
    with pytest.raises(ProvisioningError, match="STAGING GUARD ABORT"):
        validate_staging_target_url(fallback_prod)

    # Malformed STAGING_DATABASE_URL raises ProvisioningError without leaking input
    monkeypatch.setenv("STAGING_DATABASE_URL", "not-a-valid-postgres-url-secret123")
    with pytest.raises(ProvisioningError, match="invalid or malformed") as mal_exc:
        resolve_target_db_url(None, target_staging=True)
    assert "secret123" not in str(mal_exc.value)

    # Set-but-empty STAGING_DATABASE_URL fails clearly instead of silently falling back to RENDER_EXTERNAL_DB_URL
    monkeypatch.setenv("STAGING_DATABASE_URL", "   ")
    monkeypatch.setenv("RENDER_EXTERNAL_DB_URL", prod_url)
    with pytest.raises(ProvisioningError, match="STAGING_DATABASE_URL is empty"):
        resolve_target_db_url(None, target_staging=True)

    # Neon 'psql ...' copy-paste snippet is rejected clearly without leaking credentials
    monkeypatch.setenv("STAGING_DATABASE_URL", f"psql 'postgresql://u:secret_pw@{STAGING_EXPECTED_HOST}/{STAGING_EXPECTED_DB}'")
    with pytest.raises(ProvisioningError, match="starts with 'psql' command prefix") as psql_exc:
        resolve_target_db_url(None, target_staging=True)
    assert "secret_pw" not in str(psql_exc.value)

    # 'KEY=postgresql://...' assignment copy-paste is rejected clearly without leaking credentials
    monkeypatch.setenv("STAGING_DATABASE_URL", f"DATABASE_URL=postgresql://u:secret_pw@{STAGING_EXPECTED_HOST}/{STAGING_EXPECTED_DB}")
    with pytest.raises(ProvisioningError, match="includes a 'KEY=' prefix") as key_exc:
        resolve_target_db_url(None, target_staging=True)
    assert "secret_pw" not in str(key_exc.value)

    # Missing hostname in URL fails clearly
    monkeypatch.setenv("STAGING_DATABASE_URL", "postgresql:///neondb")
    with pytest.raises(ProvisioningError, match="missing database hostname"):
        resolve_target_db_url(None, target_staging=True)


def test_normalize_sync_db_url_valid_schemes():
    """Verify valid postgres://, postgresql://, and quoted URLs normalize to postgresql+psycopg2://."""
    expected = f"postgresql+psycopg2://u:p@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}?sslmode=require"
    assert normalize_sync_db_url(f"postgres://u:p@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}?sslmode=require") == expected
    assert normalize_sync_db_url(f"  'postgresql://u:p@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}?sslmode=require'  ") == expected
    assert normalize_sync_db_url(expected) == expected


def test_staging_revision_validation():
    validate_staging_revision(STAGING_EXPECTED_REVISION)
    for bad_rev in (None, "b2c3d4e5f6a7", "unknown"):
        with pytest.raises(ProvisioningError, match="STAGING GUARD ABORT"):
            validate_staging_revision(bad_rev)


def test_main_staging_requires_confirm_production_and_aborts_on_wrong_revision(monkeypatch, capsys):
    staging_url = f"postgresql://user:secret_pw@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}"
    monkeypatch.setenv("STAGING_DATABASE_URL", staging_url)
    monkeypatch.delenv("RENDER_EXTERNAL_DB_URL", raising=False)

    # Without --confirm-production and without --dry-run, remote staging host is blocked
    monkeypatch.setattr(sys, "argv", ["provision_test_accounts.py", "--target-staging"])
    with pytest.raises(SystemExit) as exc_confirm:
        provision_main()
    assert exc_confirm.value.code == 2
    out_confirm = capsys.readouterr().out
    assert "SECURITY ABORT" in out_confirm
    assert "secret_pw" not in out_confirm

    # With --target-staging --confirm-production, wrong Alembic revision aborts before provisioning
    fake_session = MagicMock()
    fake_session.execute.return_value.first.return_value = ("b2c3d4e5f6a7",)
    fake_session_ctx = MagicMock()
    fake_session_ctx.__enter__.return_value = fake_session
    fake_session_ctx.__exit__.return_value = False

    monkeypatch.setattr(sys, "argv", ["provision_test_accounts.py", "--target-staging", "--confirm-production"])
    with patch("scripts.provision_test_accounts.create_engine", return_value=MagicMock()), \
         patch("scripts.provision_test_accounts.Session", return_value=fake_session_ctx), \
         patch("scripts.provision_test_accounts.provision_all_test_accounts") as mock_provision:
        with pytest.raises(SystemExit) as exc_rev:
            provision_main()
        assert exc_rev.value.code == 2
        mock_provision.assert_not_called()

    out_rev = capsys.readouterr().out
    assert "STAGING GUARD ABORT" in out_rev
    assert "secret_pw" not in out_rev


def test_default_credentials_path_is_outside_repo_and_refuses_overwrite(tmp_path):
    default_path = default_credentials_output_path()
    assert not default_path.resolve().is_relative_to(PROJECT_ROOT.resolve())

    creds_file = tmp_path / "creds.json"
    written = write_secure_credentials_file(creds_file, {"citizen": {"password": "SamplePassword1234!"}})
    assert written == creds_file.resolve()
    assert json.loads(written.read_text(encoding="utf-8"))["citizen"]["password"] == "SamplePassword1234!"
    if os.name != "nt":
        assert stat.S_IMODE(written.stat().st_mode) == 0o600

    with pytest.raises(ProvisioningError, match="Refusing to overwrite"):
        write_secure_credentials_file(creds_file, {"citizen": {"password": "AnotherPassword1234!"}})


def test_main_suppresses_stdout_passwords_and_refuses_existing_credentials_file(tmp_path, monkeypatch, capsys):
    staging_url = f"postgresql://user:secret_pw@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}"
    monkeypatch.setenv("STAGING_DATABASE_URL", staging_url)
    monkeypatch.delenv("RENDER_EXTERNAL_DB_URL", raising=False)

    existing_file = tmp_path / "already_exists.json"
    existing_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "provision_test_accounts.py",
            "--target-staging",
            "--confirm-production",
            "--update-passwords",
            "--output-credentials-file",
            str(existing_file),
        ],
    )
    fake_session = MagicMock()
    fake_session.execute.return_value.first.return_value = (STAGING_EXPECTED_REVISION,)
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_session
    fake_ctx.__exit__.return_value = False

    with patch("scripts.provision_test_accounts.create_engine", return_value=MagicMock()), \
         patch("scripts.provision_test_accounts.Session", return_value=fake_ctx), \
         patch("scripts.provision_test_accounts.provision_all_test_accounts") as mock_prov:
        with pytest.raises(SystemExit) as exc_overwrite:
            provision_main()
        assert exc_overwrite.value.code == 2
        mock_prov.assert_not_called()

    # Now test fresh file: stdout must NOT contain any generated password
    fresh_file = tmp_path / "fresh_creds.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "provision_test_accounts.py",
            "--target-staging",
            "--confirm-production",
            "--update-passwords",
            "--output-credentials-file",
            str(fresh_file),
        ],
    )
    fake_summary = {
        "ward": {"action": "REUSED", "code": "BBMP-W004"},
        "muster_point": {"action": "REUSED", "id": "mp-1"},
        "vehicle": {"action": "REUSED", "reg": "KA-50-P-0401"},
        "route": {"action": "REUSED", "code": "YEL-F-04"},
        "schedule": {"action": "REUSED", "id": "sched-1"},
        "accounts": {s["key"]: {"action": "UPDATED", "id": f"id-{s['key']}"} for s in ACCOUNT_SPECS},
    }
    capsys.readouterr()
    with patch("scripts.provision_test_accounts.create_engine", return_value=MagicMock()), \
         patch("scripts.provision_test_accounts.Session", return_value=fake_ctx), \
         patch("scripts.provision_test_accounts.provision_all_test_accounts", return_value=fake_summary):
        provision_main()

    captured = capsys.readouterr()
    stdout = captured.out
    stderr = captured.err
    assert "stdout suppressed" in stdout
    assert str(fresh_file.resolve()) in stdout
    saved = json.loads(fresh_file.read_text(encoding="utf-8"))
    for spec in ACCOUNT_SPECS:
        pwd = saved[spec["key"]]["password"]
        assert len(pwd) >= 16
        assert pwd not in stdout
        assert pwd not in stderr
    assert "secret_pw" not in stderr


def test_windows_acl_failure_and_missing_username_delete_credentials_file(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.provision_test_accounts.os.name", "nt")

    # Case 1: Missing Windows username must delete created file and raise ProvisioningError
    monkeypatch.delenv("USERNAME", raising=False)
    monkeypatch.delenv("USER", raising=False)
    missing_user_file = tmp_path / "missing_user_creds.json"
    with pytest.raises(ProvisioningError, match="Windows username"):
        write_secure_credentials_file(missing_user_file, {"citizen": {"password": "SamplePassword1234!"}})
    assert not missing_user_file.exists()

    # Case 2: icacls non-zero exit (CalledProcessError) must delete created file and raise ProvisioningError
    monkeypatch.setenv("USERNAME", "testuser")
    acl_fail_file = tmp_path / "acl_fail_creds.json"
    with patch(
        "scripts.provision_test_accounts.subprocess.run",
        side_effect=subprocess.CalledProcessError(returncode=5, cmd=["icacls"]),
    ):
        with pytest.raises(ProvisioningError, match="restrictive Windows ACLs"):
            write_secure_credentials_file(acl_fail_file, {"citizen": {"password": "SamplePassword1234!"}})
    assert not acl_fail_file.exists()


def test_db_commit_failure_deletes_newly_created_credentials_file(tmp_path, monkeypatch, capsys):
    staging_url = f"postgresql://user:secret_pw@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}"
    monkeypatch.setenv("STAGING_DATABASE_URL", staging_url)
    monkeypatch.delenv("RENDER_EXTERNAL_DB_URL", raising=False)

    creds_file = tmp_path / "commit_fail_creds.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "provision_test_accounts.py",
            "--target-staging",
            "--confirm-production",
            "--update-passwords",
            "--output-credentials-file",
            str(creds_file),
        ],
    )

    fake_session = MagicMock()
    fake_session.execute.return_value.first.return_value = (STAGING_EXPECTED_REVISION,)
    fake_session.commit.side_effect = RuntimeError("simulated commit failure")
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_session
    fake_ctx.__exit__.return_value = False

    fake_summary = {
        "ward": {"action": "REUSED", "code": "BBMP-W004"},
        "muster_point": {"action": "REUSED", "id": "mp-1"},
        "vehicle": {"action": "REUSED", "reg": "KA-50-P-0401"},
        "route": {"action": "REUSED", "code": "YEL-F-04"},
        "schedule": {"action": "REUSED", "id": "sched-1"},
        "accounts": {s["key"]: {"action": "UPDATED", "id": f"id-{s['key']}"} for s in ACCOUNT_SPECS},
    }

    with patch("scripts.provision_test_accounts.create_engine", return_value=MagicMock()), \
         patch("scripts.provision_test_accounts.Session", return_value=fake_ctx), \
         patch("scripts.provision_test_accounts.provision_all_test_accounts", return_value=fake_summary):
        with pytest.raises(SystemExit) as exc_commit:
            provision_main()
        assert exc_commit.value.code == 3

    fake_session.rollback.assert_called_once()
    assert not creds_file.exists()
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.out
    assert "secret_pw" not in captured.out
    assert "secret_pw" not in captured.err


def test_update_passwords_revokes_target_refresh_tokens_only():
    """Verifies --update-passwords revokes targeted users' refresh tokens without affecting unrelated users."""
    assert "nammaclean_test_db" in settings.sync_database_url
    engine = create_engine(settings.sync_database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session:
            # Create an unrelated user with an active refresh token
            unrelated_user = User(
                id=uuid.uuid4(),
                email=f"unrelated_{uuid.uuid4().hex[:8]}@example.com",
                password_hash="not-used-in-login",
                role=UserRole.CITIZEN.value,
                status=UserStatus.ACTIVE.value,
            )
            session.add(unrelated_user)
            session.flush()

            unrelated_rt = RefreshToken(
                id=uuid.uuid4(),
                user_id=unrelated_user.id,
                token_family=uuid.uuid4(),
                token_hash=uuid.uuid4().hex * 2,
                expires_at=datetime.now(timezone.utc) + timedelta(days=7),
                revoked_at=None,
            )
            session.add(unrelated_rt)
            session.flush()

            initial_passwords = {s["key"]: generate_secure_password(18) for s in ACCOUNT_SPECS}
            provision_all_test_accounts(session, passwords=initial_passwords, update_passwords=False, dry_run=False)

            citizen_spec = next(s for s in ACCOUNT_SPECS if s["key"] == "citizen")
            citizen_user = session.execute(
                select(User).where(User.email == citizen_spec["email"])
            ).scalars().one()

            citizen_rt = RefreshToken(
                id=uuid.uuid4(),
                user_id=citizen_user.id,
                token_family=uuid.uuid4(),
                token_hash=uuid.uuid4().hex * 2,
                expires_at=datetime.now(timezone.utc) + timedelta(days=7),
                revoked_at=None,
            )
            session.add(citizen_rt)
            session.flush()

            rotated_passwords = {s["key"]: generate_secure_password(18) for s in ACCOUNT_SPECS}
            summary = provision_all_test_accounts(
                session, passwords=rotated_passwords, update_passwords=True, dry_run=False
            )

            session.refresh(citizen_rt)
            session.refresh(unrelated_rt)
            assert citizen_rt.revoked_at is not None
            assert summary["accounts"]["citizen"]["sessions_revoked"] >= 1
            assert unrelated_rt.revoked_at is None

            # Roll back so nammaclean_test_db remains completely untouched
            session.rollback()
    finally:
        engine.dispose()


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell helper test is Windows-specific")
def test_powershell_helper_validation_and_guard():
    """Verify scripts/run_staging_provisioning.ps1 validates Neon URLs and rejects prod/malformed URLs without leaking secrets."""
    helper_path = PROJECT_ROOT / "scripts" / "run_staging_provisioning.ps1"
    assert helper_path.exists()

    def run_ps_check(raw_url: str) -> subprocess.CompletedProcess:
        # Pass raw_url via environment variable only to test Test-StagingDatabaseUrl without shell escaping issues
        env = os.environ.copy()
        env["_TEST_RAW_URL"] = raw_url
        cmd = [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f". '{helper_path}'; $res = Test-StagingDatabaseUrl -RawUrl $env:_TEST_RAW_URL; Write-Output ($res.Host + '|' + $res.Port + '|' + $res.Database)",
        ]
        return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=15)

    valid_res = run_ps_check(
        f"postgresql://neondb_owner:secret_pw_123@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}?sslmode=require"
    )
    assert valid_res.returncode == 0, valid_res.stderr
    assert valid_res.stdout.strip() == f"{STAGING_EXPECTED_HOST}|5432|{STAGING_EXPECTED_DB}"
    assert "secret_pw_123" not in valid_res.stdout
    assert "secret_pw_123" not in valid_res.stderr

    empty_res = run_ps_check("   ")
    assert empty_res.returncode != 0
    assert "STAGING_DATABASE_URL is empty" in empty_res.stderr

    psql_res = run_ps_check(f"psql 'postgresql://u:secret_pw_123@{STAGING_EXPECTED_HOST}/{STAGING_EXPECTED_DB}'")
    assert psql_res.returncode != 0
    assert "psql" in psql_res.stderr
    assert "secret_pw_123" not in psql_res.stderr

    prod_res = run_ps_check("postgresql://prod_u:secret_pw_123@dpg-dc3dofgm7kps73e003k0-a.oregon-postgres.render.com/nammaclean_postgis")
    assert prod_res.returncode != 0
    assert "STAGING GUARD ABORT" in prod_res.stderr
    assert "secret_pw_123" not in prod_res.stderr

    wrong_db_res = run_ps_check(f"postgresql://u:secret_pw_123@{STAGING_EXPECTED_HOST}/otherdb")
    assert wrong_db_res.returncode != 0
    assert "STAGING GUARD ABORT" in wrong_db_res.stderr
    assert "secret_pw_123" not in wrong_db_res.stderr


def test_resolve_update_password_keys_and_unknown_rejection(monkeypatch, capsys):
    """Verify --update-password-for accepts keys or emails and rejects unknown identifiers before DB access."""
    assert resolve_update_password_keys(None) is None
    assert resolve_update_password_keys(["officer"]) == {"officer"}
    assert resolve_update_password_keys(["  NammaClean.Officer.Test@gmail.com  "]) == {"officer"}
    assert resolve_update_password_keys(["officer", "driver"]) == {"officer", "driver"}

    with pytest.raises(ProvisioningError, match="Unknown account identifier"):
        resolve_update_password_keys(["nonexistent_role"])

    monkeypatch.setattr(
        sys,
        "argv",
        ["provision_test_accounts.py", "--target-staging", "--update-password-for", "not-a-valid-account"],
    )
    with patch("scripts.provision_test_accounts.create_engine") as mock_engine:
        with pytest.raises(SystemExit) as exc:
            provision_main()
        assert exc.value.code == 2
        mock_engine.assert_not_called()
    assert "Unknown account identifier" in capsys.readouterr().out


def test_single_account_reset_and_global_reset_isolation():
    """Verify update_password_keys={'officer'} updates only officer password/tokens, while update_passwords=True updates all."""
    from app.core.security import verify_password

    ward_id = uuid.uuid4()
    fake_ward = MagicMock(id=ward_id, ward_code="BBMP-W004")
    fake_mp = MagicMock(id=uuid.uuid4(), name="Muster", is_active=True)
    fake_sched = MagicMock(id=uuid.uuid4())
    fake_veh = MagicMock(id=uuid.uuid4(), registration_number="KA-50-P-0401", assigned_ward_id=ward_id)
    fake_rt = MagicMock(id=uuid.uuid4(), route_code="YEL-F-04")

    def make_users():
        users = {}
        for spec in ACCOUNT_SPECS:
            u = MagicMock(
                id=uuid.uuid4(),
                email=spec["email"],
                role=spec["role"],
                status=UserStatus.ACTIVE.value,
                official_id=spec["official_id"],
                ward_id=ward_id,
                password_hash=f"orig_hash_{spec['key']}",
            )
            users[spec["key"]] = u
        fake_veh.assigned_driver_id = users["driver"].id
        return users

    def run_with_users(users, update_passwords: bool, update_password_keys):
        revoked_user_ids = []
        # Sequence of select() queries in provision_all_test_accounts:
        # 1: Ward, 2: MusterPoint, 3..7: 5 Users, 8..10: 3 UserWardAssignments, 11: WorkerSchedule, 12: Vehicle, 13: CollectionRoute
        select_results = [
            fake_ward,
            fake_mp,
            users["citizen"],
            users["officer"],
            users["worker"],
            users["driver"],
            users["supervisor"],
            MagicMock(id=uuid.uuid4()),
            MagicMock(id=uuid.uuid4()),
            MagicMock(id=uuid.uuid4()),
            fake_sched,
            fake_veh,
            fake_rt,
        ]
        sel_iter = iter(select_results)

        class FakeSession:
            def execute(self, stmt):
                res = MagicMock()
                stmt_str = str(stmt)
                if stmt_str.lstrip().upper().startswith("UPDATE"):
                    params = stmt.compile().params
                    for uid in params.values():
                        if isinstance(uid, uuid.UUID):
                            revoked_user_ids.append(uid)
                    res.rowcount = 1
                    return res
                obj = next(sel_iter)
                res.scalars.return_value.first.return_value = obj
                return res

            def flush(self):
                pass

            def rollback(self):
                pass

        pwds = {s["key"]: generate_secure_password(18) for s in ACCOUNT_SPECS}
        summary = provision_all_test_accounts(
            FakeSession(),
            passwords=pwds,
            update_passwords=update_passwords,
            dry_run=False,
            update_password_keys=update_password_keys,
        )
        return summary, pwds, revoked_user_ids

    # 1. Targeted reset for officer only
    users_targeted = make_users()
    summary_t, pwds_t, revoked_t = run_with_users(users_targeted, update_passwords=False, update_password_keys={"officer"})
    assert summary_t["accounts"]["officer"]["action"] == "UPDATED"
    assert summary_t["accounts"]["officer"]["sessions_revoked"] == 1
    assert verify_password(pwds_t["officer"], users_targeted["officer"].password_hash) is True
    assert revoked_t == [users_targeted["officer"].id]

    for other_key in ("citizen", "worker", "driver", "supervisor"):
        assert summary_t["accounts"][other_key]["action"] == "REUSED"
        assert summary_t["accounts"][other_key]["sessions_revoked"] == 0
        assert users_targeted[other_key].password_hash == f"orig_hash_{other_key}"
        assert users_targeted[other_key].id not in revoked_t

    # 2. Global reset (--update-passwords without --update-password-for) still updates all 5
    users_global = make_users()
    summary_g, pwds_g, revoked_g = run_with_users(users_global, update_passwords=True, update_password_keys=None)
    for spec in ACCOUNT_SPECS:
        k = spec["key"]
        assert summary_g["accounts"][k]["action"] == "UPDATED"
        assert verify_password(pwds_g[k], users_global[k].password_hash) is True
        assert users_global[k].id in revoked_g


def test_main_update_password_for_writes_only_targeted_credentials_and_suppresses_stdout(tmp_path, monkeypatch, capsys):
    """Verify main() with --update-password-for writes only the targeted account's credentials to file."""
    staging_url = f"postgresql://user:secret_pw@{STAGING_EXPECTED_HOST}:5432/{STAGING_EXPECTED_DB}"
    monkeypatch.setenv("STAGING_DATABASE_URL", staging_url)
    monkeypatch.delenv("RENDER_EXTERNAL_DB_URL", raising=False)

    creds_file = tmp_path / "officer_only_creds.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "provision_test_accounts.py",
            "--target-staging",
            "--confirm-production",
            "--update-password-for",
            "officer",
            "--output-credentials-file",
            str(creds_file),
        ],
    )
    fake_session = MagicMock()
    fake_session.execute.return_value.first.return_value = (STAGING_EXPECTED_REVISION,)
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_session
    fake_ctx.__exit__.return_value = False

    fake_summary = {
        "ward": {"action": "REUSED", "code": "BBMP-W004"},
        "muster_point": {"action": "REUSED", "id": "mp-1"},
        "vehicle": {"action": "REUSED", "reg": "KA-50-P-0401"},
        "route": {"action": "REUSED", "code": "YEL-F-04"},
        "schedule": {"action": "REUSED", "id": "sched-1"},
        "accounts": {
            s["key"]: {
                "action": "UPDATED" if s["key"] == "officer" else "REUSED",
                "id": f"id-{s['key']}",
            }
            for s in ACCOUNT_SPECS
        },
    }

    with patch("scripts.provision_test_accounts.create_engine", return_value=MagicMock()), \
         patch("scripts.provision_test_accounts.Session", return_value=fake_ctx), \
         patch("scripts.provision_test_accounts.provision_all_test_accounts", return_value=fake_summary) as mock_prov:
        provision_main()

    assert mock_prov.call_args.kwargs["update_password_keys"] == {"officer"}
    assert creds_file.exists()
    written = json.loads(creds_file.read_text(encoding="utf-8"))
    assert list(written.keys()) == ["officer"]
    assert written["officer"]["email"] == "nammaclean.officer.test@gmail.com"
    captured = capsys.readouterr()
    assert written["officer"]["password"] not in captured.out
    assert written["officer"]["password"] not in captured.err
    assert "secret_pw" not in captured.out
    assert "secret_pw" not in captured.err


if __name__ == "__main__":
    test_password_generation()
    print("test_password_generation passed")
    test_password_policy_rejection()
    print("test_password_policy_rejection passed")
    test_production_url_detector()
    print("test_production_url_detector passed")
    test_account_specs_structure()
    print("test_account_specs_structure passed")
    print("ALL TESTS PASSED!")

