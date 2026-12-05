"""
Isolated unit tests for authentication performance & correctness fixes.
Runs without a live PostgreSQL instance (mocks AsyncSession).
"""

import os
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import SecretStr

# Ensure test JWT secret is configured for token creation tests
os.environ.setdefault("JWT_SECRET_KEY", "test_secret_key_for_isolated_unit_tests_32chars_min")

from app.api.v1.auth import login_endpoint, register_citizen_endpoint
from app.core.security import decode_access_token, hash_password
from app.models.enums import UserRole, UserStatus
from app.schemas.auth import LoginRequest
from app.schemas.user import UserRegisterRequest


def _make_mock_user(
    email: str = "citizen@example.com",
    password: str = "SecurePassword123!",
    role: str = UserRole.CITIZEN.value,
    status: str = UserStatus.ACTIVE.value,
):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=uuid.uuid4(),
        email=email,
        password_hash=hash_password(password),
        role=role,
        status=status,
        ward_id=None,
        locality=None,
        address=None,
        full_name=None,
        official_id=None,
        phone_number=None,
        created_at=now,
        updated_at=now,
    )


def _mock_db_returning(user_obj):
    db = MagicMock()
    scalars_mock = MagicMock()
    scalars_mock.first.return_value = user_obj
    exec_result = MagicMock()
    exec_result.scalars.return_value = scalars_mock
    db.execute = AsyncMock(return_value=exec_result)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.refresh = AsyncMock()
    return db


@pytest.mark.asyncio
async def test_login_returns_token_and_user_profile_without_password_hash():
    user = _make_mock_user()
    db = _mock_db_returning(user)
    payload = LoginRequest(email="citizen@example.com", password=SecretStr("SecurePassword123!"))

    resp = await login_endpoint(payload=payload, db=db)

    assert resp.access_token
    assert resp.token_type == "bearer"
    claims = decode_access_token(resp.access_token)
    assert claims["sub"] == str(user.id)
    assert claims["role"] == UserRole.CITIZEN.value

    assert resp.user is not None
    assert resp.user.id == user.id
    assert resp.user.email == user.email
    assert resp.user.role == UserRole.CITIZEN.value
    assert not hasattr(resp.user, "password_hash")


@pytest.mark.asyncio
async def test_login_rejects_invalid_password():
    user = _make_mock_user()
    db = _mock_db_returning(user)
    payload = LoginRequest(email="citizen@example.com", password=SecretStr("WrongPassword123!"))

    with pytest.raises(HTTPException) as exc_info:
        await login_endpoint(payload=payload, db=db)

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_login_rejects_inactive_account():
    user = _make_mock_user(status=UserStatus.DISABLED.value)
    db = _mock_db_returning(user)
    payload = LoginRequest(email="citizen@example.com", password=SecretStr("SecurePassword123!"))

    with pytest.raises(HTTPException) as exc_info:
        await login_endpoint(payload=payload, db=db)

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_register_duplicate_email_returns_409():
    existing = _make_mock_user()
    db = _mock_db_returning(existing)
    payload = UserRegisterRequest(email="citizen@example.com", password=SecretStr("SecurePassword123!"))

    with pytest.raises(HTTPException) as exc_info:
        await register_citizen_endpoint(payload=payload, db=db)

    assert exc_info.value.status_code == 409
    db.rollback.assert_awaited_once()


def test_ensure_migrations_applied_skips_when_env_flag_set(monkeypatch):
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "_migrations_applied", False)
    monkeypatch.setenv("SKIP_STARTUP_MIGRATIONS", "1")

    with patch("scripts.pre_deploy.run_pre_deploy") as mock_pre_deploy:
        main_mod.ensure_migrations_applied()
        mock_pre_deploy.assert_not_called()
        assert main_mod._migrations_applied is True


@pytest.mark.asyncio
async def test_cors_allows_production_and_scoped_vercel_preview_rejects_arbitrary_origins():
    from httpx import AsyncClient, ASGITransport
    from app.main import app

    preview_origin = "https://namma-clean-git-feat-driver-map-citizen-nea-725674-pratham-7a67.vercel.app"
    prod_origin = "https://namma-clean.vercel.app"
    untrusted_origin = "https://evil-attacker.vercel.app"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        for allowed_origin in (prod_origin, preview_origin):
            resp = await client.options(
                "/api/v1/auth/login",
                headers={
                    "Origin": allowed_origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            assert resp.status_code == 200
            assert resp.headers.get("access-control-allow-origin") == allowed_origin

        blocked = await client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": untrusted_origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert blocked.status_code == 400
        assert "access-control-allow-origin" not in blocked.headers
