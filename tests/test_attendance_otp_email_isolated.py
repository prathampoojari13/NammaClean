"""
Isolated unit tests for Attendance OTP dispatch and SMTP lifecycle handling.
Uses standard unittest.TestCase and synchronous coroutine driving to avoid
Windows sandbox socketpair/event-loop blocking while verifying all SMTP and HTTP status boundaries.
"""

import asyncio
import os
import smtplib
import socket
import sys
import unittest
import uuid

# Ensure workspace root is in python path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from unittest.mock import AsyncMock, patch, MagicMock
import httpx
from fastapi import HTTPException

from app.core.config import settings
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.email_service import (
    RESEND_API_URL,
    _connect_ipv4_first,
    _send_resend_async,
    _send_smtp_sync,
    resolve_email_provider,
    send_attendance_otp_email,
)
from app.api.v1.attendance import request_attendance_otp
from app.services.otp_service import otp_manager


def run_sync(coro):
    """Executes a coroutine synchronously."""
    try:
        return coro.send(None)
    except StopIteration as exc:
        return exc.value


class TestAttendanceOtpEmailLifecycle(unittest.TestCase):
    def setUp(self):
        self.worker_id = uuid.uuid4()
        self.worker = User(
            id=self.worker_id,
            email="worker.test@bbmp.gov.in",
            password_hash="mock_hash",
            role=UserRole.SANITATION_WORKER.value,
            status=UserStatus.ACTIVE.value,
        )
        otp_manager._challenges.clear()
        otp_manager._last_requested_at.clear()

    # --------------------------------------------------------------------------
    # FIX 2: SMTP Connection Cleanup & Exception Safety
    # --------------------------------------------------------------------------
    def test_smtp_cleanup_on_successful_send(self):
        """Verify server.quit() is called upon successful transmission."""
        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch.object(settings, "SMTP_PORT", 587), \
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service._IPv4SMTP") as mock_smtp_cls:
            mock_server = MagicMock()
            mock_smtp_cls.return_value = mock_server

            success, detail = _send_smtp_sync("worker@example.com", "Test Subject", "<p>Body</p>", "Body")
            self.assertTrue(success)
            self.assertIn("Email accepted by SMTP server", detail)
            mock_server.sendmail.assert_called_once()
            mock_server.quit.assert_called_once()

    def test_smtp_cleanup_on_tls_exception(self):
        """Verify server.quit() or close() is invoked in finally block even if starttls fails."""
        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch.object(settings, "SMTP_PORT", 587), \
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service._IPv4SMTP") as mock_smtp_cls:
            mock_server = MagicMock()
            mock_server.starttls.side_effect = ConnectionResetError("TLS handshake reset")
            mock_smtp_cls.return_value = mock_server

            success, detail = _send_smtp_sync("worker@example.com", "Test Subject", "<p>Body</p>", "Body")
            self.assertFalse(success)
            self.assertIn("TLS handshake reset", detail)
            mock_server.quit.assert_called_once()

    def test_smtp_cleanup_exception_does_not_mask_original_error(self):
        """Verify cleanup failure in finally block does not suppress the original delivery failure."""
        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch.object(settings, "SMTP_PORT", 587), \
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service._IPv4SMTP") as mock_smtp_cls:
            mock_server = MagicMock()
            mock_server.sendmail.side_effect = RuntimeError("SMTP relay network dropped")
            mock_server.quit.side_effect = Exception("Socket already closed")
            mock_smtp_cls.return_value = mock_server

            success, detail = _send_smtp_sync("worker@example.com", "Test Subject", "<p>Body</p>", "Body")
            self.assertFalse(success)
            self.assertIn("SMTP relay network dropped", detail)

    # --------------------------------------------------------------------------
    # FIX 1: Preservation of HTTP Status Codes (502, 504, 500)
    # --------------------------------------------------------------------------
    def test_otp_dispatch_success_returns_dispatched_status(self):
        """Successful SMTP dispatch returns DISPATCHED_SMTP status."""
        async def mock_wait_for_success(coro, timeout=None):
            coro.close()
            return (True, "Delivered")

        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch("asyncio.wait_for", side_effect=mock_wait_for_success):
            res = run_sync(request_attendance_otp(current_user=self.worker, db=None))
            self.assertTrue(res.delivery_status.startswith("DISPATCHED_SMTP"))
            self.assertEqual(res.worker_email, self.worker.email)

    def test_otp_dispatch_smtp_failure_raises_http_502(self):
        """SMTP delivery failure must raise HTTP 502 Bad Gateway and NOT be swallowed as HTTP 500."""
        async def mock_wait_for_fail(coro, timeout=None):
            coro.close()
            return (False, "535 Authentication credentials invalid")

        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch("asyncio.wait_for", side_effect=mock_wait_for_fail):
            with self.assertRaises(HTTPException) as ctx:
                run_sync(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx.exception.status_code, 502)
            self.assertIn("Unable to deliver verification code", ctx.exception.detail)

    def test_otp_dispatch_timeout_raises_http_504(self):
        """SMTP delivery timeout must raise HTTP 504 Gateway Timeout and NOT be swallowed as HTTP 500."""
        async def mock_wait_for_timeout(coro, timeout=None):
            coro.close()
            raise asyncio.TimeoutError()

        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch("asyncio.wait_for", side_effect=mock_wait_for_timeout):
            with self.assertRaises(HTTPException) as ctx:
                run_sync(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx.exception.status_code, 504)
            self.assertIn("timed out", ctx.exception.detail)

    def test_otp_dispatch_unexpected_exception_produces_safe_http_500(self):
        """Unexpected internal exceptions (non-HTTPException) still produce a safe generic HTTP 500."""
        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch.object(otp_manager, "request_otp", side_effect=RuntimeError("Fatal internal memory corruption")):
            with self.assertRaises(HTTPException) as ctx:
                run_sync(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx.exception.status_code, 500)
            self.assertIn("Could not dispatch verification code", ctx.exception.detail)

    def test_production_missing_smtp_raises_http_503_and_invalidates_challenge(self):
        """Production/staging with missing SMTP_HOST must return 503 and not leave an unusable challenge."""
        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "SMTP_HOST", None):
            with self.assertRaises(HTTPException) as ctx:
                run_sync(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertEqual(len(otp_manager._challenges), 0)
            self.assertIn(self.worker_id, otp_manager._last_requested_at)

    def test_smtp_port_465_uses_smtp_ssl(self):
        """Port 465 uses _IPv4SMTP_SSL without calling starttls()."""
        with patch.object(settings, "SMTP_HOST", "smtp.example.com"), \
             patch.object(settings, "SMTP_PORT", 465), \
             patch.object(settings, "SMTP_USERNAME", "user@example.com"), \
             patch.object(settings, "SMTP_PASSWORD", "app-pass"), \
             patch("app.services.email_service._IPv4SMTP_SSL") as mock_ssl_cls:
            mock_server = MagicMock()
            mock_ssl_cls.return_value = mock_server

            success, detail = _send_smtp_sync("worker@example.com", "Test", "<p>Body</p>", "Body")
            self.assertTrue(success)
            mock_ssl_cls.assert_called_once()
            mock_server.starttls.assert_not_called()
            mock_server.login.assert_called_once_with("user@example.com", "app-pass")
            mock_server.sendmail.assert_called_once()
            mock_server.quit.assert_called_once()

    def test_smtp_network_unreachable_returns_failure_and_invalidates_challenge(self):
        """Errno 101 Network is unreachable returns False from _send_smtp_sync and 502 from endpoint."""
        with patch.object(settings, "SMTP_HOST", "smtp.example.com"), \
             patch.object(settings, "SMTP_PORT", 587), \
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service._IPv4SMTP", side_effect=OSError(101, "Network is unreachable")):
            success, detail = _send_smtp_sync("worker@example.com", "Test", "<p>Body</p>", "Body")
            self.assertFalse(success)
            self.assertIn("Network is unreachable", detail)

        async def mock_wait_for_net_err(coro, timeout=None):
            coro.close()
            return (False, "SMTP delivery failed: [Errno 101] Network is unreachable")

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "SMTP_HOST", "smtp.example.com"), \
             patch("asyncio.wait_for", side_effect=mock_wait_for_net_err):
            with self.assertRaises(HTTPException) as ctx:
                run_sync(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx.exception.status_code, 502)
            self.assertEqual(len(otp_manager._challenges), 0)

    def test_smtp_auth_failure_returns_failure_without_exposing_password(self):
        """SMTPAuthenticationError returns False and never leaks SMTP_PASSWORD."""
        secret_pw = "super_secret_smtp_pw_123"
        with patch.object(settings, "SMTP_HOST", "smtp.example.com"), \
             patch.object(settings, "SMTP_PORT", 587), \
             patch.object(settings, "SMTP_TLS", True), \
             patch.object(settings, "SMTP_USERNAME", "user@example.com"), \
             patch.object(settings, "SMTP_PASSWORD", secret_pw), \
             patch("app.services.email_service._IPv4SMTP") as mock_smtp_cls:
            mock_server = MagicMock()
            mock_server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
            mock_smtp_cls.return_value = mock_server

            success, detail = _send_smtp_sync("worker@example.com", "Test", "<p>Body</p>", "Body")
            self.assertFalse(success)
            self.assertNotIn(secret_pw, detail)
            mock_server.quit.assert_called_once()

    def test_connect_ipv4_first_prefers_af_inet_socket(self):
        """_connect_ipv4_first resolves AF_INET and connects via IPv4."""
        mock_sock = MagicMock()
        with patch("app.services.email_service.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.4.108", 587))]), \
             patch("app.services.email_service.socket.socket", return_value=mock_sock):
            sock = _connect_ipv4_first("smtp.gmail.com", 587, 8.0)
            self.assertIs(sock, mock_sock)
            mock_sock.settimeout.assert_called_once_with(8.0)
            mock_sock.connect.assert_called_once_with(("142.250.4.108", 587))

    # --------------------------------------------------------------------------
    # Resend HTTPS API Integration & Provider Selection
    # --------------------------------------------------------------------------
    def test_resend_https_api_success_for_driver_and_worker(self):
        """When RESEND_API_KEY is set, OTP dispatches via Resend HTTPS API using configured sender."""
        driver = User(
            id=uuid.uuid4(),
            email="driver.test@bbmp.gov.in",
            password_hash="mock_hash",
            role=UserRole.DRIVER.value,
            status=UserStatus.ACTIVE.value,
        )
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_response)
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "RESEND_FROM_EMAIL", "NammaClean <noreply@nammaclean.test>"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            res = asyncio.run(request_attendance_otp(current_user=driver, db=None))

        self.assertEqual(res.delivery_status, "DISPATCHED_SMTP_RESEND")
        self.assertIsNone(res.dev_otp)
        self.assertEqual(res.worker_email, driver.email)
        fake_client.post.assert_awaited_once()
        call_args = fake_client.post.call_args
        self.assertEqual(call_args.args[0], RESEND_API_URL)
        self.assertEqual(call_args.kwargs["json"]["from"], "NammaClean <noreply@nammaclean.test>")
        self.assertEqual(call_args.kwargs["json"]["to"], [driver.email])
        self.assertEqual(call_args.kwargs["headers"]["Authorization"], "Bearer re_test_key_123")

    def test_resend_provider_error_does_not_fallback_to_smtp_and_returns_502(self):
        """Resend HTTP 4xx/5xx must NOT fall back to SMTP and must invalidate challenge + return 502."""
        fake_response = MagicMock()
        fake_response.status_code = 403
        fake_response.json.return_value = {"message": "Domain not verified"}
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_response)
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "SMTP_HOST", "smtp.fallback-should-not-run.test"), \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx.exception.status_code, 502)
        mock_smtp.assert_not_called()
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_resend_connection_failure_returns_502_without_smtp_fallback(self):
        """Resend httpx.ConnectError returns 502, invalidates challenge, and never falls back to SMTP."""
        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=httpx.ConnectError("Connection failed"))
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "SMTP_HOST", "smtp.fallback-should-not-run.test"), \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx.exception.status_code, 502)
        mock_smtp.assert_not_called()
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_resend_timeout_raises_504_and_invalidates_challenge(self):
        """Resend httpx.ReadTimeout maps to HTTP 504 and invalidates the OTP challenge."""
        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=httpx.ReadTimeout("Timed out"))
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx.exception.status_code, 504)
        self.assertIn("timed out", ctx.exception.detail)
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_provider_selection_uses_smtp_when_resend_unset(self):
        """When RESEND_API_KEY is unset and SMTP_HOST is set, send_attendance_otp_email uses SMTP."""
        with patch.object(settings, "RESEND_API_KEY", None), \
             patch.object(settings, "SMTP_HOST", "smtp.example.com"), \
             patch("app.services.email_service._send_smtp_sync", return_value=(True, "SMTP OK")) as mock_smtp, \
             patch("app.services.email_service._send_resend_async") as mock_resend:
            ok, detail = asyncio.run(send_attendance_otp_email("worker@example.com", "123456"))

        self.assertTrue(ok)
        self.assertEqual(detail, "SMTP OK")
        mock_smtp.assert_called_once()
        mock_resend.assert_not_called()

    def test_resend_missing_sender_fails_without_assuming_unverified_default(self):
        """If both RESEND_FROM_EMAIL and SMTP_FROM_EMAIL are empty, _send_resend_async fails safely."""
        with patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "RESEND_FROM_EMAIL", None), \
             patch.object(settings, "SMTP_FROM_EMAIL", ""):
            ok, detail = asyncio.run(_send_resend_async("worker@example.com", "Subj", "<p>Hi</p>", "Hi"))

        self.assertFalse(ok)
        self.assertIn("Sender email address is not configured", detail)

    def test_resend_error_redacts_api_key_and_otp_from_response_and_logs(self):
        """API key and OTP must never appear in returned errors, HTTPException details, or logs."""
        secret_key = "re_super_secret_key_999"
        test_otp = "847291"

        fake_client = MagicMock()
        fake_client.post = AsyncMock(
            side_effect=httpx.ConnectError(f"Connection failed using {secret_key}")
        )
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "RESEND_API_KEY", secret_key), \
             patch.object(settings, "RESEND_FROM_EMAIL", "NammaClean <noreply@nammaclean.test>"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm), \
             patch.object(otp_manager, "request_otp", return_value=("ch-redact-1", 300, test_otp)), \
             self.assertLogs("app.services.email_service", level="WARNING") as log_cm:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertNotIn(secret_key, str(ctx.exception.detail))
        self.assertNotIn(test_otp, str(ctx.exception.detail))
        joined_logs = "\n".join(log_cm.output)
        self.assertNotIn(secret_key, joined_logs)
        self.assertNotIn(test_otp, joined_logs)

    def test_resend_non_json_error_body_returns_502_cleanly(self):
        """Non-JSON Resend error body (e.g. HTML 502 gateway page) degrades cleanly to HTTP 502."""
        fake_response = MagicMock()
        fake_response.status_code = 502
        fake_response.json.side_effect = ValueError("No JSON object could be decoded")
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_response)
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "RESEND_FROM_EMAIL", "NammaClean <noreply@nammaclean.test>"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            ok, detail = asyncio.run(_send_resend_async("worker@example.com", "Subj", "<p>Hi</p>", "Hi"))

        self.assertFalse(ok)
        self.assertEqual(detail, "Resend delivery failed (HTTP 502)")

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "RESEND_FROM_EMAIL", "NammaClean <noreply@nammaclean.test>"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_auto_provider_prefers_smtp_when_resend_uses_onboarding_sandbox_sender(self):
        """In auto mode, when both SMTP_HOST and onboarding@resend.dev Resend are set, SMTP is selected without duplicate send."""
        driver = User(
            id=uuid.uuid4(),
            email="prathamk@gmail.com",
            password_hash="mock_hash",
            role=UserRole.DRIVER.value,
            status=UserStatus.ACTIVE.value,
        )
        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "auto"), \
             patch.object(settings, "SMTP_HOST", "smtp.gmail.com"), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "RESEND_FROM_EMAIL", "onboarding@resend.dev"), \
             patch("app.services.email_service._send_smtp_sync", return_value=(True, "Email accepted")) as mock_smtp, \
             patch("app.services.email_service._send_resend_async") as mock_resend:
            self.assertEqual(resolve_email_provider(), "smtp")
            res = asyncio.run(request_attendance_otp(current_user=driver, db=None))

        self.assertEqual(res.delivery_status, "DISPATCHED_SMTP_smtp.gmail.com")
        self.assertIsNone(res.dev_otp)
        mock_smtp.assert_called_once()
        mock_resend.assert_not_called()

    def test_explicit_email_provider_smtp_or_resend_honored_without_fallback(self):
        """Explicit EMAIL_PROVIDER='smtp' uses SMTP even with custom Resend sender and returns 503 if SMTP_HOST missing."""
        with patch.object(settings, "EMAIL_PROVIDER", "smtp"), \
             patch.object(settings, "SMTP_HOST", "smtp.gmail.com"), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"), \
             patch.object(settings, "RESEND_FROM_EMAIL", "NammaClean <noreply@nammaclean.test>"):
            self.assertEqual(resolve_email_provider(), "smtp")

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "smtp"), \
             patch.object(settings, "SMTP_HOST", None), \
             patch.object(settings, "RESEND_API_KEY", "re_test_key_123"):
            self.assertIsNone(resolve_email_provider())
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx.exception.status_code, 503)

    def test_smtp_error_redacts_password_from_return_and_logs(self):
        """_send_smtp_sync must redact SMTP_PASSWORD if an exception message echoes it."""
        secret_pw = "super_secret_app_password_999"
        with patch.object(settings, "SMTP_HOST", "smtp.gmail.com"), \
             patch.object(settings, "SMTP_PORT", 587), \
             patch.object(settings, "SMTP_TLS", True), \
             patch.object(settings, "SMTP_USERNAME", "sender@gmail.com"), \
             patch.object(settings, "SMTP_PASSWORD", secret_pw), \
             patch("app.services.email_service._IPv4SMTP", side_effect=RuntimeError(f"Auth failed with {secret_pw}")), \
             self.assertLogs("app.services.email_service", level="WARNING") as log_cm:
            ok, detail = _send_smtp_sync("driver@example.com", "Subj", "<p>Hi</p>", "Hi")

        self.assertFalse(ok)
        self.assertNotIn(secret_pw, detail)
        self.assertIn("[REDACTED]", detail)
        self.assertNotIn(secret_pw, "\n".join(log_cm.output))

    def test_otp_manager_expiry_attempt_limit_cooldown_ownership_and_single_use(self):
        """Verify OTP expiry, 3-attempt lockout, 30s cooldown, user ownership isolation, and single-use redemption."""
        from datetime import datetime, timedelta, timezone

        driver_id = uuid.uuid4()
        other_user_id = uuid.uuid4()
        challenge_id, _, raw_otp = otp_manager.request_otp(driver_id, "driver@bbmp.gov.in")

        # Cooldown enforced on immediate re-request
        with self.assertRaises(ValueError):
            otp_manager.request_otp(driver_id, "driver@bbmp.gov.in")

        # Another user (e.g. citizen or another driver) cannot verify or redeem this challenge
        ok_other, msg_other, _ = otp_manager.verify_otp_detailed(challenge_id, other_user_id, raw_otp)
        self.assertFalse(ok_other)
        self.assertIn("another worker", msg_other)
        self.assertFalse(otp_manager.validate_and_redeem(challenge_id, other_user_id))

        # 3 wrong attempts lock out further verification even with the correct OTP
        for _ in range(3):
            ok_bad, _, _ = otp_manager.verify_otp_detailed(challenge_id, driver_id, "000000")
            self.assertFalse(ok_bad)
        ok_after_lock, msg_lock, _ = otp_manager.verify_otp_detailed(challenge_id, driver_id, raw_otp)
        self.assertFalse(ok_after_lock)
        self.assertIn("Maximum verification attempts exceeded", msg_lock)

        # Fresh challenge: expired OTP is rejected
        otp_manager._last_requested_at.clear()
        cid2, _, otp2 = otp_manager.request_otp(driver_id, "driver@bbmp.gov.in")
        otp_manager._challenges[cid2].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        ok_exp, msg_exp, _ = otp_manager.verify_otp_detailed(cid2, driver_id, otp2)
        self.assertFalse(ok_exp)
        self.assertIn("expired", msg_exp)

        # Valid verification + single-use redemption
        otp_manager._last_requested_at.clear()
        cid3, _, otp3 = otp_manager.request_otp(driver_id, "driver@bbmp.gov.in")
        ok_good, _, _ = otp_manager.verify_otp_detailed(cid3, driver_id, otp3)
        self.assertTrue(ok_good)
        self.assertTrue(otp_manager.validate_and_redeem(cid3, driver_id))
        self.assertFalse(otp_manager.validate_and_redeem(cid3, driver_id))


if __name__ == "__main__":
    unittest.main()
