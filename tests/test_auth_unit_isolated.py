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
from fastapi import HTTPException, Request, Response
from pydantic import SecretStr

# Ensure test JWT secret is configured for token creation tests
os.environ.setdefault("JWT_SECRET_KEY", "test_secret_key_for_isolated_unit_tests_32chars_min")

from app.api.v1.auth import (
    login_endpoint,
    logout_endpoint,
    refresh_endpoint,
    register_citizen_endpoint,
)
from app.core.config import settings
from app.core.rate_limit import get_client_ip
from app.core.security import (
    decode_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
)
from app.models.enums import UserRole, UserStatus
from app.models.refresh_token import RefreshToken
from app.schemas.auth import LoginRequest
from app.schemas.user import UserRegisterRequest


def _make_request(
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    scheme: str = "https",
    client_host: str = "10.0.0.5",
) -> Request:
    raw_headers = []
    if headers:
        for k, v in headers.items():
            raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    if cookies:
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_header.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "scheme": scheme,
        "path": "/api/v1/auth/refresh",
        "headers": raw_headers,
        "client": (client_host, 12345),
    }
    return Request(scope)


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
    db.flush = AsyncMock()
    db.rollback = AsyncMock()
    db.refresh = AsyncMock()
    return db


def _mock_db_sequence(results):
    db = MagicMock()
    exec_results = []
    for item in results:
        scalars_mock = MagicMock()
        scalars_mock.first.return_value = item
        exec_res = MagicMock()
        exec_res.scalars.return_value = scalars_mock
        exec_results.append(exec_res)
    db.execute = AsyncMock(side_effect=exec_results)
    db.commit = AsyncMock()
    db.flush = AsyncMock()
    db.rollback = AsyncMock()
    db.refresh = AsyncMock()
    return db


@pytest.mark.asyncio
async def test_login_returns_token_and_user_profile_without_password_hash():
    user = _make_mock_user()
    db = _mock_db_returning(user)
    payload = LoginRequest(email="citizen@example.com", password=SecretStr("SecurePassword123!"))
    response = Response()
    request = _make_request(scheme="https")

    resp = await login_endpoint(payload=payload, response=response, request=request, db=db)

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

    # Verify HttpOnly host-only refresh cookie attributes and no-store header
    set_cookie = response.headers.get("set-cookie", "")
    assert f"{settings.REFRESH_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie
    assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie
    assert f"Path={settings.REFRESH_COOKIE_PATH}" in set_cookie
    assert "Domain=" not in set_cookie
    assert response.headers.get("cache-control") == "no-store, private"

    # Verify RefreshToken persisted with hash only (not raw token)
    db.add.assert_called_once()
    added_token = db.add.call_args[0][0]
    assert isinstance(added_token, RefreshToken)
    assert len(added_token.token_hash) == 64
    assert added_token.token_hash not in set_cookie


@pytest.mark.asyncio
async def test_login_rejects_invalid_password():
    user = _make_mock_user()
    db = _mock_db_returning(user)
    payload = LoginRequest(email="citizen@example.com", password=SecretStr("WrongPassword123!"))

    with pytest.raises(HTTPException) as exc_info:
        await login_endpoint(payload=payload, response=Response(), request=_make_request(), db=db)

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_login_rejects_inactive_account():
    user = _make_mock_user(status=UserStatus.DISABLED.value)
    db = _mock_db_returning(user)
    payload = LoginRequest(email="citizen@example.com", password=SecretStr("SecurePassword123!"))

    with pytest.raises(HTTPException) as exc_info:
        await login_endpoint(payload=payload, response=Response(), request=_make_request(), db=db)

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
                    "Access-Control-Request-Headers": "content-type,authorization",
                },
            )
            assert resp.status_code == 200
            assert resp.headers.get("access-control-allow-origin") == allowed_origin
            assert resp.headers.get("access-control-allow-credentials") == "true"

            me_resp = await client.options(
                "/api/v1/users/me",
                headers={
                    "Origin": allowed_origin,
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "content-type,authorization",
                },
            )
            assert me_resp.status_code == 200
            assert me_resp.headers.get("access-control-allow-origin") == allowed_origin
            assert me_resp.headers.get("access-control-allow-credentials") == "true"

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


@pytest.mark.asyncio
async def test_refresh_rotates_token_and_reissues_access_jwt():
    from datetime import timedelta

    user = _make_mock_user(role=UserRole.DRIVER.value)
    raw_token = generate_refresh_token()
    family_id = uuid.uuid4()
    old_record = RefreshToken(
        id=uuid.uuid4(),
        user_id=user.id,
        token_family=family_id,
        token_hash=hash_refresh_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=10),
        revoked_at=None,
        replaced_by_id=None,
    )
    db = _mock_db_sequence([old_record, user])
    request = _make_request(
        headers={
            "Origin": "https://namma-clean.vercel.app",
            "X-Requested-With": "XMLHttpRequest",
        },
        cookies={settings.REFRESH_COOKIE_NAME: raw_token},
    )
    response = Response()

    resp = await refresh_endpoint(request=request, response=response, db=db)

    assert resp.access_token
    claims = decode_access_token(resp.access_token)
    assert claims["sub"] == str(user.id)
    assert claims["role"] == UserRole.DRIVER.value
    assert old_record.revoked_at is not None
    assert old_record.replaced_by_id is not None

    db.add.assert_called_once()
    new_record = db.add.call_args[0][0]
    assert isinstance(new_record, RefreshToken)
    assert new_record.token_family == family_id
    assert new_record.token_hash != old_record.token_hash
    assert old_record.replaced_by_id == new_record.id
    assert settings.REFRESH_COOKIE_NAME in response.headers.get("set-cookie", "")
    assert response.headers.get("cache-control") == "no-store, private"


@pytest.mark.asyncio
async def test_refresh_rejects_expired_token_and_clears_cookie():
    from datetime import timedelta

    raw_token = generate_refresh_token()
    expired_record = RefreshToken(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        token_family=uuid.uuid4(),
        token_hash=hash_refresh_token(raw_token),
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        revoked_at=None,
        replaced_by_id=None,
    )
    db = _mock_db_sequence([expired_record])
    request = _make_request(
        headers={"Origin": "https://namma-clean.vercel.app", "X-Requested-With": "XMLHttpRequest"},
        cookies={settings.REFRESH_COOKIE_NAME: raw_token},
    )
    response = Response()

    with pytest.raises(HTTPException) as exc_info:
        await refresh_endpoint(request=request, response=response, db=db)

    assert exc_info.value.status_code == 401
    assert expired_record.revoked_at is not None
    assert "Max-Age=0" in response.headers.get("set-cookie", "")


@pytest.mark.asyncio
async def test_refresh_detects_replay_and_revokes_entire_family():
    from datetime import timedelta

    raw_token = generate_refresh_token()
    family_id = uuid.uuid4()
    reused_record = RefreshToken(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        token_family=family_id,
        token_hash=hash_refresh_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=10),
        revoked_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        replaced_by_id=uuid.uuid4(),
    )
    db = _mock_db_sequence([reused_record, None])
    request = _make_request(
        headers={"Origin": "https://namma-clean.vercel.app", "X-Requested-With": "XMLHttpRequest"},
        cookies={settings.REFRESH_COOKIE_NAME: raw_token},
    )
    response = Response()

    with pytest.raises(HTTPException) as exc_info:
        await refresh_endpoint(request=request, response=response, db=db)

    assert exc_info.value.status_code == 401
    assert db.execute.await_count == 2  # SELECT + family UPDATE revocation
    db.commit.assert_awaited_once()
    assert "Max-Age=0" in response.headers.get("set-cookie", "")


@pytest.mark.asyncio
async def test_refresh_rejects_inactive_user_and_revokes_family():
    from datetime import timedelta

    inactive_user = _make_mock_user(status=UserStatus.DISABLED.value)
    raw_token = generate_refresh_token()
    record = RefreshToken(
        id=uuid.uuid4(),
        user_id=inactive_user.id,
        token_family=uuid.uuid4(),
        token_hash=hash_refresh_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=10),
        revoked_at=None,
        replaced_by_id=None,
    )
    db = _mock_db_sequence([record, inactive_user, None])
    request = _make_request(
        headers={"Origin": "https://namma-clean.vercel.app", "X-Requested-With": "XMLHttpRequest"},
        cookies={settings.REFRESH_COOKIE_NAME: raw_token},
    )
    response = Response()

    with pytest.raises(HTTPException) as exc_info:
        await refresh_endpoint(request=request, response=response, db=db)

    assert exc_info.value.status_code == 401
    assert db.execute.await_count == 3  # SELECT token + SELECT user + UPDATE family
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_and_logout_enforce_trusted_origin_and_custom_header():
    request_no_header = _make_request(headers={"Origin": "https://namma-clean.vercel.app"})
    with pytest.raises(HTTPException) as exc1:
        await refresh_endpoint(request=request_no_header, response=Response(), db=_mock_db_returning(None))
    assert exc1.value.status_code == 403

    request_missing_origin = _make_request(headers={"X-Requested-With": "XMLHttpRequest"})
    with pytest.raises(HTTPException) as exc2:
        await refresh_endpoint(request=request_missing_origin, response=Response(), db=_mock_db_returning(None))
    assert exc2.value.status_code == 403

    request_evil_origin = _make_request(
        headers={"Origin": "https://evil-attacker.vercel.app", "X-Requested-With": "XMLHttpRequest"}
    )
    with pytest.raises(HTTPException) as exc3:
        await logout_endpoint(request=request_evil_origin, response=Response(), db=_mock_db_returning(None))
    assert exc3.value.status_code == 403

    # Scoped Vercel preview origin succeeds
    preview_logout_req = _make_request(
        headers={
            "Origin": "https://namma-clean-git-feat-driver-map-citizen-nea-725674-pratham-7a67.vercel.app",
            "X-Requested-With": "XMLHttpRequest",
        }
    )
    logout_resp = Response()
    res = await logout_endpoint(request=preview_logout_req, response=logout_resp, db=_mock_db_returning(None))
    assert res["message"] == "Logged out successfully."
    assert "Max-Age=0" in logout_resp.headers.get("set-cookie", "")


@pytest.mark.asyncio
async def test_refresh_rolls_back_on_database_error():
    from datetime import timedelta

    user = _make_mock_user()
    raw_token = generate_refresh_token()
    record = RefreshToken(
        id=uuid.uuid4(),
        user_id=user.id,
        token_family=uuid.uuid4(),
        token_hash=hash_refresh_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=5),
        revoked_at=None,
        replaced_by_id=None,
    )
    db = _mock_db_sequence([record, user])
    db.commit = AsyncMock(side_effect=RuntimeError("DB failure"))
    request = _make_request(
        headers={"Origin": "https://namma-clean.vercel.app", "X-Requested-With": "XMLHttpRequest"},
        cookies={settings.REFRESH_COOKIE_NAME: raw_token},
    )

    with pytest.raises(HTTPException) as exc_info:
        await refresh_endpoint(request=request, response=Response(), db=db)

    assert exc_info.value.status_code == 500
    db.rollback.assert_awaited_once()


def test_get_client_ip_resists_spoofed_x_forwarded_for():
    # Spoofed leftmost IP must be ignored; rightmost trusted proxy hop (TRUSTED_PROXY_COUNT=1) is used
    req = _make_request(
        headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.77"},
        client_host="10.0.0.1",
    )
    assert get_client_ip(req) == "198.51.100.77"

    # Malformed X-Forwarded-For falls back to request.client.host
    bad_req = _make_request(
        headers={"X-Forwarded-For": "not-an-ip"},
        client_host="10.0.0.2",
    )
    assert get_client_ip(bad_req) == "10.0.0.2"


def test_refresh_token_migration_revises_current_head():
    import importlib.util
    from pathlib import Path

    mig_path = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "2026_12_05_1730-c3d4e5f6a7b8_add_refresh_tokens_table.py"
    )
    spec = importlib.util.spec_from_file_location("refresh_mig", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "c3d4e5f6a7b8"
    assert mod.down_revision == "b2c3d4e5f6a7"
