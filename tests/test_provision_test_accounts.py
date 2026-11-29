"""
Unit tests for the comprehensive test accounts provisioning script.
"""

import sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from scripts.provision_test_accounts import (
    generate_secure_password,
    validate_password_policy,
    is_production_database_url,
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

