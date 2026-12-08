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


def test_staging_url_resolution_blocks_inherited_fallback_and_ambiguity(monkeypatch):
    monkeypatch.delenv("STAGING_DATABASE_URL", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_DB_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@dpg-prod.render.com/nammaclean_postgis")

    # Must not fall back to DATABASE_URL or Windows registry when target_staging=True
    with pytest.raises(ProvisioningError, match="Staging target requires an explicit"):
        resolve_target_db_url(None, target_staging=True)

    # Ambiguous when STAGING_DATABASE_URL and RENDER_EXTERNAL_DB_URL disagree
    monkeypatch.setenv("STAGING_DATABASE_URL", f"postgresql://u:p@{STAGING_EXPECTED_HOST}/{STAGING_EXPECTED_DB}")
    monkeypatch.setenv("RENDER_EXTERNAL_DB_URL", "postgresql://u:p@other-host/otherdb")
    with pytest.raises(ProvisioningError, match="Ambiguous staging target"):
        resolve_target_db_url(None, target_staging=True)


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

