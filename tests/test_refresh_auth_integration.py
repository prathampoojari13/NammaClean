"""
PostgreSQL integration tests for rotating refresh tokens, cookie security,
replay detection, logout revocation, and CSRF protection.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import login_rate_limiter, refresh_rate_limiter
from app.core.config import settings
from app.core.security import decode_access_token, hash_password, hash_refresh_token
from app.models.enums import UserRole, UserStatus
from app.models.refresh_token import RefreshToken
from app.models.user import User


@pytest.fixture(autouse=True)
def reset_auth_rate_limits():
    login_rate_limiter.reset()
    refresh_rate_limiter.reset()
    yield
    login_rate_limiter.reset()
    refresh_rate_limiter.reset()


async def _create_test_user(
    db: AsyncSession,
    role: str = UserRole.CITIZEN.value,
    status: str = UserStatus.ACTIVE.value,
    password: str = "SecurePassword123!",
) -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"refresh_int_{uuid.uuid4().hex[:10]}@example.com",
        password_hash=hash_password(password),
        role=role,
        status=status,
    )
    db.add(user)
    await db.commit()
    return user


async def _cleanup_user(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
    await db.execute(delete(User).where(User.id == user_id))
    await db.commit()


@pytest.mark.asyncio
async def test_login_refresh_rotation_and_replay_revokes_family_in_postgres(
    async_client: AsyncClient,
    async_db_session: AsyncSession,
):
    user = await _create_test_user(async_db_session, role=UserRole.DRIVER.value)
    try:
        # 1. Login issues access token + HttpOnly refresh cookie
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "SecurePassword123!"},
        )
        assert login_res.status_code == 200
        login_data = login_res.json()
        assert login_data["token_type"] == "bearer"
        assert login_data["user"]["role"] == UserRole.DRIVER.value
        assert login_res.headers.get("cache-control") == "no-store, private"

        raw_cookie_1 = login_res.cookies.get(settings.REFRESH_COOKIE_NAME)
        assert raw_cookie_1
        set_cookie_hdr = login_res.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie_hdr
        assert f"Path={settings.REFRESH_COOKIE_PATH}" in set_cookie_hdr
        assert "Domain=" not in set_cookie_hdr

        # Verify hashed token persisted (not raw)
        res1 = await async_db_session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(raw_cookie_1))
        )
        row1 = res1.scalars().first()
        assert row1 is not None
        assert row1.user_id == user.id
        assert row1.revoked_at is None

        # 2. Refresh rotates token & issues new access JWT
        refresh_headers = {
            "Origin": "https://namma-clean.vercel.app",
            "X-Requested-With": "XMLHttpRequest",
        }
        refresh_res = await async_client.post(
            "/api/v1/auth/refresh",
            headers=refresh_headers,
            cookies={settings.REFRESH_COOKIE_NAME: raw_cookie_1},
        )
        assert refresh_res.status_code == 200
        refresh_data = refresh_res.json()
        claims = decode_access_token(refresh_data["access_token"])
        assert claims["sub"] == str(user.id)
        assert claims["role"] == UserRole.DRIVER.value

        raw_cookie_2 = refresh_res.cookies.get(settings.REFRESH_COOKIE_NAME)
        assert raw_cookie_2 and raw_cookie_2 != raw_cookie_1

        await async_db_session.refresh(row1)
        assert row1.revoked_at is not None
        assert row1.replaced_by_id is not None

        # 3. Replaying old token (raw_cookie_1) revokes entire family (including raw_cookie_2)
        replay_res = await async_client.post(
            "/api/v1/auth/refresh",
            headers=refresh_headers,
            cookies={settings.REFRESH_COOKIE_NAME: raw_cookie_1},
        )
        assert replay_res.status_code == 401

        res2 = await async_db_session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(raw_cookie_2))
        )
        row2 = res2.scalars().first()
        assert row2 is not None
        assert row2.revoked_at is not None

        # 4. Subsequent refresh with raw_cookie_2 is rejected
        after_replay_res = await async_client.post(
            "/api/v1/auth/refresh",
            headers=refresh_headers,
            cookies={settings.REFRESH_COOKIE_NAME: raw_cookie_2},
        )
        assert after_replay_res.status_code == 401
    finally:
        await _cleanup_user(async_db_session, user.id)


@pytest.mark.asyncio
async def test_logout_revokes_session_and_is_idempotent_in_postgres(
    async_client: AsyncClient,
    async_db_session: AsyncSession,
):
    user = await _create_test_user(async_db_session)
    try:
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "SecurePassword123!"},
        )
        raw_cookie = login_res.cookies.get(settings.REFRESH_COOKIE_NAME)
        assert raw_cookie

        headers = {
            "Origin": "https://namma-clean.vercel.app",
            "X-Requested-With": "XMLHttpRequest",
        }
        logout_res = await async_client.post(
            "/api/v1/auth/logout",
            headers=headers,
            cookies={settings.REFRESH_COOKIE_NAME: raw_cookie},
        )
        assert logout_res.status_code == 200
        assert "Max-Age=0" in logout_res.headers.get("set-cookie", "")

        # Retrying logout without cookie succeeds idempotently
        retry_logout = await async_client.post("/api/v1/auth/logout", headers=headers)
        assert retry_logout.status_code == 200

        # Refresh with revoked cookie fails
        refresh_after_logout = await async_client.post(
            "/api/v1/auth/refresh",
            headers=headers,
            cookies={settings.REFRESH_COOKIE_NAME: raw_cookie},
        )
        assert refresh_after_logout.status_code == 401
    finally:
        await _cleanup_user(async_db_session, user.id)


@pytest.mark.asyncio
async def test_inactive_user_and_expired_token_rejected_in_postgres(
    async_client: AsyncClient,
    async_db_session: AsyncSession,
):
    user = await _create_test_user(async_db_session)
    try:
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "SecurePassword123!"},
        )
        raw_cookie = login_res.cookies.get(settings.REFRESH_COOKIE_NAME)
        assert raw_cookie

        # Disable user after login
        user.status = UserStatus.DISABLED.value
        await async_db_session.commit()

        headers = {
            "Origin": "https://namma-clean.vercel.app",
            "X-Requested-With": "XMLHttpRequest",
        }
        refresh_res = await async_client.post(
            "/api/v1/auth/refresh",
            headers=headers,
            cookies={settings.REFRESH_COOKIE_NAME: raw_cookie},
        )
        assert refresh_res.status_code == 401

        # Re-activate user and insert expired refresh token directly
        user.status = UserStatus.ACTIVE.value
        expired_raw = f"expired_{uuid.uuid4().hex}"
        expired_row = RefreshToken(
            id=uuid.uuid4(),
            user_id=user.id,
            token_family=uuid.uuid4(),
            token_hash=hash_refresh_token(expired_raw),
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
        async_db_session.add(expired_row)
        await async_db_session.commit()

        expired_res = await async_client.post(
            "/api/v1/auth/refresh",
            headers=headers,
            cookies={settings.REFRESH_COOKIE_NAME: expired_raw},
        )
        assert expired_res.status_code == 401
    finally:
        await _cleanup_user(async_db_session, user.id)
