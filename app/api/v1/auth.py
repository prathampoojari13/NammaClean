"""
Authentication and registration endpoints for NammaClean API v1.
"""

import asyncio
from datetime import datetime, timezone
import logging
import re
import time
import uuid
from typing import Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy import select, update

from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    verify_password,
    create_access_token,
    hash_password,
    generate_refresh_token,
    hash_refresh_token,
    get_refresh_token_expiry,
)
from app.models.enums import UserRole, UserStatus
from app.models.refresh_token import RefreshToken
from app.models.user import User, normalize_email
from app.schemas.user import UserRegisterRequest, UserResponse
from app.schemas.auth import LoginRequest, TokenResponse
from app.services.user_service import register_citizen, DuplicateEmailError

from app.core.rate_limit import RateLimiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Authentication"])

# Constant dummy hash used to equalize execution timing and prevent user-enumeration attacks
_DUMMY_ARGON2_HASH = hash_password("dummy_password_for_timing_mitigation_constant_time")

# Rate limiters: 10 login attempts, 5 registration attempts, and 30 refresh attempts per 60s per client IP
login_rate_limiter = RateLimiter(max_requests=10, window_seconds=60, key_prefix="auth_login")
register_rate_limiter = RateLimiter(max_requests=5, window_seconds=60, key_prefix="auth_register")
refresh_rate_limiter = RateLimiter(max_requests=30, window_seconds=60, key_prefix="auth_refresh")

_VALID_USER_ROLES = {role.value for role in UserRole}


def _is_https_request(request: Optional[Request]) -> bool:
    if settings.APP_ENV == "production":
        return True
    if request is None:
        return False
    if request.scope.get("scheme") == "https" or request.url.scheme == "https":
        return True
    return request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


def _set_refresh_cookie(response: Response, raw_token: str, request: Optional[Request] = None) -> None:
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=raw_token,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path=settings.REFRESH_COOKIE_PATH,
        httponly=True,
        secure=_is_https_request(request),
        samesite=settings.REFRESH_COOKIE_SAMESITE,
    )


def _clear_refresh_cookie(response: Response, request: Optional[Request] = None) -> None:
    response.delete_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        path=settings.REFRESH_COOKIE_PATH,
        httponly=True,
        secure=_is_https_request(request),
        samesite=settings.REFRESH_COOKIE_SAMESITE,
    )


def _is_trusted_origin(origin: Optional[str]) -> bool:
    if not origin:
        return False
    if origin in settings.BACKEND_CORS_ORIGINS:
        return True
    if settings.BACKEND_CORS_ORIGIN_REGEX:
        return bool(re.match(settings.BACKEND_CORS_ORIGIN_REGEX, origin))
    return False


def _validate_csrf_origin_and_header(request: Request) -> None:
    """
    Enforces CSRF protection on cookie-authenticated endpoints (/refresh, /logout):
    1. Requires a non-empty X-Requested-With custom header.
    2. Requires an explicit Origin header matching trusted production, dev, or scoped preview origins.
    """
    if not request.headers.get("X-Requested-With", "").strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden.",
        )

    origin = request.headers.get("Origin")
    if not _is_trusted_origin(origin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden.",
        )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Citizen Account Registration",
    description="Registers a new citizen account with email and password.",
    dependencies=[Depends(register_rate_limiter)],
)
async def register_citizen_endpoint(
    payload: UserRegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """
    Registers a new citizen user.

    Transaction Ownership:
    The API layer owns the transaction boundary for this request:
    - Commits the transaction upon successful registration.
    - Rolls back the transaction on duplicate conflict or unexpected errors.
    - Maps DuplicateEmailError to HTTP 409 Conflict with sanitized messaging.
    - Sanitizes internal exceptions to ensure no SQL queries or credentials are leaked.
    """
    try:
        t0 = time.perf_counter()
        user = await register_citizen(db, payload)
        await db.commit()
        await db.refresh(user)
        logger.info("auth.register completed in %.1fms", (time.perf_counter() - t0) * 1000)
        return UserResponse.model_validate(user)
    except DuplicateEmailError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    except HTTPException:
        await db.rollback()
        raise
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during citizen registration: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred during registration. Please try again.",
        )


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="User Authentication & Token Issuance",
    description="Authenticates active users and issues a signed HS256 JWT access token.",
    dependencies=[Depends(login_rate_limiter)],
)
async def login_endpoint(
    payload: LoginRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Authenticates a user via email and password credentials.

    Security & Business Rules:
    - Normalizes the email address before database lookup.
    - Constant-time verification prevents user-enumeration timing discrepancies.
    - Restricts login strictly to accounts with status == ACTIVE.
    - Rejects disabled or pending-verification accounts with generic 401 Unauthorized.
    - Issues a signed HS256 JWT access token with standard claims (sub, iat, exp, jti).
    - Read-only database operation: does not commit unrelated transaction changes.
    - Sanitizes internal exceptions to avoid leaking database internals.
    """
    generic_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password.",
    )

    try:
        t0 = time.perf_counter()
        normalized_email = normalize_email(payload.email)
        plain_password = payload.password.get_secret_value()

        stmt = select(User).where(User.email == normalized_email)
        result = await db.execute(stmt)
        user = result.scalars().first()

        if user is None:
            # Equalize execution timing against enumeration by performing a dummy hash verification
            await asyncio.to_thread(verify_password, plain_password, _DUMMY_ARGON2_HASH)
            logger.info("auth.login failed (unknown) in %.1fms", (time.perf_counter() - t0) * 1000)
            raise generic_error

        password_valid = await asyncio.to_thread(verify_password, plain_password, user.password_hash)
        if not password_valid:
            logger.info("auth.login failed (invalid_credentials) in %.1fms", (time.perf_counter() - t0) * 1000)
            raise generic_error

        # Permit login strictly for ACTIVE accounts
        if user.status != UserStatus.ACTIVE.value:
            logger.info("auth.login failed (inactive) in %.1fms", (time.perf_counter() - t0) * 1000)
            raise generic_error

        # Issue signed HS256 access token with user UUID as subject
        token = create_access_token(
            subject=user.id,
            extra_claims={"role": user.role},
        )
        raw_refresh_token = generate_refresh_token()
        refresh_record = RefreshToken(
            id=uuid.uuid4(),
            user_id=user.id,
            token_family=uuid.uuid4(),
            token_hash=hash_refresh_token(raw_refresh_token),
            expires_at=get_refresh_token_expiry(),
        )
        db.add(refresh_record)
        await db.commit()

        _set_refresh_cookie(response, raw_refresh_token, request)
        _set_no_store_headers(response)
        logger.info("auth.login succeeded in %.1fms", (time.perf_counter() - t0) * 1000)
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            user=UserResponse.model_validate(user),
        )

    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during login: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred during login. Please try again.",
        )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate Refresh Token & Reissue Access JWT",
    description="Validates the HttpOnly refresh cookie, rotates the refresh token, and issues a fresh access JWT.",
    dependencies=[Depends(refresh_rate_limiter)],
)
async def refresh_endpoint(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Rotates a database-backed refresh token from the HttpOnly cookie.

    Security & Concurrency Policy:
    - Enforces CSRF protection (trusted Origin + X-Requested-With header).
    - Uses row-level locking (SELECT ... FOR UPDATE) to serialize concurrent requests
      for the same token row.
    - Detects reuse of an already-revoked/rotated token and revokes the entire token family.
    - Rejects expired tokens, missing tokens, and inactive/invalid-role users with generic 401.
    """
    _set_no_store_headers(response)
    _validate_csrf_origin_and_header(request)

    invalid_session_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired session.",
    )

    raw_token = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if not raw_token or not raw_token.strip():
        _clear_refresh_cookie(response, request)
        raise invalid_session_error

    try:
        token_hash = hash_refresh_token(raw_token)
        stmt = (
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
        result = await db.execute(stmt)
        token_record = result.scalars().first()

        if token_record is None:
            _clear_refresh_cookie(response, request)
            raise invalid_session_error

        now = datetime.now(timezone.utc)

        # Replay / reuse detection: revoke the entire token family
        if token_record.revoked_at is not None:
            await db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.token_family == token_record.token_family,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            await db.commit()
            _clear_refresh_cookie(response, request)
            raise invalid_session_error

        expires_at = token_record.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if expires_at <= now:
            token_record.revoked_at = now
            await db.commit()
            _clear_refresh_cookie(response, request)
            raise invalid_session_error

        user_res = await db.execute(select(User).where(User.id == token_record.user_id))
        user = user_res.scalars().first()
        if (
            user is None
            or user.status != UserStatus.ACTIVE.value
            or user.role not in _VALID_USER_ROLES
        ):
            await db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.token_family == token_record.token_family,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            await db.commit()
            _clear_refresh_cookie(response, request)
            raise invalid_session_error

        new_token_id = uuid.uuid4()
        new_raw_token = generate_refresh_token()
        new_record = RefreshToken(
            id=new_token_id,
            user_id=user.id,
            token_family=token_record.token_family,
            token_hash=hash_refresh_token(new_raw_token),
            expires_at=get_refresh_token_expiry(now),
        )
        db.add(new_record)
        await db.flush()

        token_record.revoked_at = now
        token_record.replaced_by_id = new_token_id
        await db.commit()

        access_token = create_access_token(
            subject=user.id,
            extra_claims={"role": user.role},
        )
        _set_refresh_cookie(response, new_raw_token, request)
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",
            user=UserResponse.model_validate(user),
        )
    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        logger.error("Unexpected error during token refresh: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while refreshing the session.",
        )


@router.post(
    "/logout",
    status_code=status.HTTP_200_OK,
    summary="Revoke Refresh Session & Clear Cookie",
    description="Revokes the active refresh token family in the database and clears the HttpOnly refresh cookie.",
)
async def logout_endpoint(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, str]:
    """
    Revokes the user's refresh-token family and clears the HttpOnly refresh cookie.
    Safe to retry (idempotent even when no valid cookie is present).
    """
    _set_no_store_headers(response)
    _validate_csrf_origin_and_header(request)

    raw_token = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if raw_token and raw_token.strip():
        try:
            token_hash = hash_refresh_token(raw_token)
            res = await db.execute(
                select(RefreshToken).where(RefreshToken.token_hash == token_hash)
            )
            token_record = res.scalars().first()
            if token_record is not None:
                now = datetime.now(timezone.utc)
                await db.execute(
                    update(RefreshToken)
                    .where(
                        RefreshToken.token_family == token_record.token_family,
                        RefreshToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                )
                await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.error("Unexpected error during logout revocation: %s", type(exc).__name__)

    _clear_refresh_cookie(response, request)
    return {"message": "Logged out successfully."}

