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
    BREVO_API_URL,
    GMAIL_SEND_URL,
    GMAIL_TOKEN_URL,
    RESEND_API_URL,
    _connect_ipv4_first,
    _send_brevo_async,
    _send_gmail_api_async,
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

    # --------------------------------------------------------------------------
    # Brevo Transactional Email HTTPS API Integration
    # --------------------------------------------------------------------------
    def test_brevo_https_api_success_for_driver_and_worker(self):
        """When BREVO_API_KEY and sender are set, OTP dispatches via Brevo HTTPS API and returns DISPATCHED_SMTP_BREVO."""
        driver = User(
            id=uuid.uuid4(),
            email="prathamk@gmail.com",
            password_hash="mock_hash",
            role=UserRole.DRIVER.value,
            status=UserStatus.ACTIVE.value,
        )
        fake_response = MagicMock()
        fake_response.status_code = 201
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_response)
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "auto"), \
             patch.object(settings, "BREVO_API_KEY", "xkeysib-test-brevo-123"), \
             patch.object(settings, "BREVO_FROM_EMAIL", "NammaClean <prathamnettanige@gmail.com>"), \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp, \
             patch("app.services.email_service._send_resend_async") as mock_resend, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            self.assertEqual(resolve_email_provider(), "brevo")
            res = asyncio.run(request_attendance_otp(current_user=driver, db=None))

        self.assertEqual(res.delivery_status, "DISPATCHED_SMTP_BREVO")
        self.assertIsNone(res.dev_otp)
        self.assertEqual(res.worker_email, driver.email)
        mock_smtp.assert_not_called()
        mock_resend.assert_not_called()
        fake_client.post.assert_awaited_once()
        call_args = fake_client.post.call_args
        self.assertEqual(call_args.args[0], BREVO_API_URL)
        self.assertEqual(call_args.kwargs["headers"]["api-key"], "xkeysib-test-brevo-123")
        self.assertEqual(
            call_args.kwargs["json"]["sender"],
            {"name": "NammaClean", "email": "prathamnettanige@gmail.com"},
        )
        self.assertEqual(call_args.kwargs["json"]["to"], [{"email": "prathamk@gmail.com"}])
        self.assertIn("Attendance Verification Code", call_args.kwargs["json"]["subject"])

    def test_brevo_provider_error_does_not_fallback_and_returns_502(self):
        """Brevo HTTP 4xx/5xx must NOT fall back to SMTP/Resend and must invalidate challenge + return 502."""
        fake_response = MagicMock()
        fake_response.status_code = 400
        fake_response.json.return_value = {"message": "Sender not verified"}
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_response)
        fake_client_cm = MagicMock()
        fake_client_cm.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "brevo"), \
             patch.object(settings, "BREVO_API_KEY", "xkeysib-test-brevo-123"), \
             patch.object(settings, "BREVO_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch.object(settings, "SMTP_HOST", "smtp.gmail.com"), \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp, \
             patch("app.services.email_service._send_resend_async") as mock_resend, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=fake_client_cm):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx.exception.status_code, 502)
        mock_smtp.assert_not_called()
        mock_resend.assert_not_called()
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_brevo_connection_failure_and_timeout_invalidate_challenge(self):
        """Brevo ConnectError maps to 502 and ReadTimeout maps to 504, both invalidating challenge."""
        fake_client_conn = MagicMock()
        fake_client_conn.post = AsyncMock(side_effect=httpx.ConnectError("Connection failed"))
        cm_conn = MagicMock()
        cm_conn.__aenter__ = AsyncMock(return_value=fake_client_conn)
        cm_conn.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "brevo"), \
             patch.object(settings, "BREVO_API_KEY", "xkeysib-test-brevo-123"), \
             patch.object(settings, "BREVO_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm_conn):
            with self.assertRaises(HTTPException) as ctx_conn:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
        self.assertEqual(ctx_conn.exception.status_code, 502)
        self.assertEqual(len(otp_manager._challenges), 0)

        otp_manager._last_requested_at.clear()
        fake_client_to = MagicMock()
        fake_client_to.post = AsyncMock(side_effect=httpx.ReadTimeout("Timed out"))
        cm_to = MagicMock()
        cm_to.__aenter__ = AsyncMock(return_value=fake_client_to)
        cm_to.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "brevo"), \
             patch.object(settings, "BREVO_API_KEY", "xkeysib-test-brevo-123"), \
             patch.object(settings, "BREVO_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm_to):
            with self.assertRaises(HTTPException) as ctx_to:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
        self.assertEqual(ctx_to.exception.status_code, 504)
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_brevo_missing_api_key_returns_503_and_error_redacts_key_and_otp(self):
        """Explicit EMAIL_PROVIDER='brevo' without BREVO_API_KEY returns 503; errors redact API key and OTP."""
        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "brevo"), \
             patch.object(settings, "BREVO_API_KEY", None):
            self.assertIsNone(resolve_email_provider())
            with self.assertRaises(HTTPException) as ctx_503:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx_503.exception.status_code, 503)

        otp_manager._last_requested_at.clear()
        secret_key = "xkeysib-super-secret-999"
        test_otp = "739104"
        fake_response = MagicMock()
        fake_response.status_code = 401
        fake_response.json.return_value = {"message": f"Invalid key {secret_key}"}
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_response)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=fake_client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "brevo"), \
             patch.object(settings, "BREVO_API_KEY", secret_key), \
             patch.object(settings, "BREVO_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm), \
             patch.object(otp_manager, "request_otp", return_value=("ch-brevo-redact", 300, test_otp)), \
             self.assertLogs("app.services.email_service", level="WARNING") as log_cm:
            ok, detail = asyncio.run(_send_brevo_async("driver@example.com", f"Code {test_otp}", "<p>Hi</p>", "Hi"))
            self.assertFalse(ok)
            self.assertNotIn(secret_key, detail)
            self.assertNotIn(test_otp, detail)
            with self.assertRaises(HTTPException) as ctx_502:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx_502.exception.status_code, 502)
        self.assertNotIn(secret_key, str(ctx_502.exception.detail))
        self.assertNotIn(test_otp, str(ctx_502.exception.detail))
        joined_logs = "\n".join(log_cm.output)
        self.assertNotIn(secret_key, joined_logs)
        self.assertNotIn(test_otp, joined_logs)

    # --------------------------------------------------------------------------
    # Gmail REST API HTTPS Integration (OAuth2 Refresh Token)
    # --------------------------------------------------------------------------
    def test_gmail_api_https_success_for_driver_and_worker(self):
        """When GMAIL_* OAuth credentials and sender are set, OTP dispatches via Gmail API and returns DISPATCHED_SMTP_GMAIL_API."""
        import base64

        driver = User(
            id=uuid.uuid4(),
            email="prathamk@gmail.com",
            password_hash="mock_hash",
            role=UserRole.DRIVER.value,
            status=UserStatus.ACTIVE.value,
        )
        token_resp = MagicMock()
        token_resp.status_code = 200
        token_resp.json.return_value = {"access_token": "ya29.test-access-token"}

        send_resp = MagicMock()
        send_resp.status_code = 200
        send_resp.json.return_value = {"id": "msg_123"}

        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=[token_resp, send_resp])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=fake_client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "auto"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "client-id-123"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "client-secret-123"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", "refresh-token-123"), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service._send_brevo_async") as mock_brevo, \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp, \
             patch("app.services.email_service._send_resend_async") as mock_resend, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm):
            self.assertEqual(resolve_email_provider(), "gmail_api")
            res = asyncio.run(request_attendance_otp(current_user=driver, db=None))

        self.assertEqual(res.delivery_status, "DISPATCHED_SMTP_GMAIL_API")
        self.assertIsNone(res.dev_otp)
        self.assertEqual(res.worker_email, "prathamk@gmail.com")
        mock_brevo.assert_not_called()
        mock_smtp.assert_not_called()
        mock_resend.assert_not_called()
        self.assertEqual(fake_client.post.await_count, 2)

        token_call, send_call = fake_client.post.call_args_list
        self.assertEqual(token_call.args[0], GMAIL_TOKEN_URL)
        self.assertEqual(token_call.kwargs["data"]["grant_type"], "refresh_token")
        self.assertEqual(send_call.args[0], GMAIL_SEND_URL)
        self.assertEqual(send_call.kwargs["headers"]["Authorization"], "Bearer ya29.test-access-token")
        import email as email_lib
        from email.header import decode_header

        raw_mime = base64.urlsafe_b64decode(send_call.kwargs["json"]["raw"].encode("ascii")).decode("utf-8")
        self.assertIn("From: prathamnettanige@gmail.com", raw_mime)
        self.assertIn("To: prathamk@gmail.com", raw_mime)
        parsed_msg = email_lib.message_from_string(raw_mime)
        decoded_subj = "".join(
            part.decode(enc or "utf-8") if isinstance(part, bytes) else part
            for part, enc in decode_header(parsed_msg["Subject"])
        )
        self.assertIn("Attendance Verification Code", decoded_subj)

    def test_gmail_api_oauth_and_send_failures_invalidate_challenge_without_fallback(self):
        """OAuth refresh rejection and Gmail send rejection both return 502, invalidate challenge, and never fall back."""
        oauth_err_resp = MagicMock()
        oauth_err_resp.status_code = 400
        oauth_err_resp.json.return_value = {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
        fake_client_1 = MagicMock()
        fake_client_1.post = AsyncMock(return_value=oauth_err_resp)
        cm_1 = MagicMock()
        cm_1.__aenter__ = AsyncMock(return_value=fake_client_1)
        cm_1.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", "rtok"), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service._send_brevo_async") as mock_brevo, \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm_1):
            with self.assertRaises(HTTPException) as ctx1:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
        self.assertEqual(ctx1.exception.status_code, 502)
        self.assertEqual(len(otp_manager._challenges), 0)
        mock_brevo.assert_not_called()
        mock_smtp.assert_not_called()

        otp_manager._last_requested_at.clear()
        tok_ok = MagicMock()
        tok_ok.status_code = 200
        tok_ok.json.return_value = {"access_token": "ya29.temp"}
        send_err = MagicMock()
        send_err.status_code = 403
        send_err.json.return_value = {"error": {"message": "Insufficient Permission"}}
        fake_client_2 = MagicMock()
        fake_client_2.post = AsyncMock(side_effect=[tok_ok, send_err])
        cm_2 = MagicMock()
        cm_2.__aenter__ = AsyncMock(return_value=fake_client_2)
        cm_2.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", "rtok"), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service._send_smtp_sync") as mock_smtp2, \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm_2):
            with self.assertRaises(HTTPException) as ctx2:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
        self.assertEqual(ctx2.exception.status_code, 502)
        self.assertEqual(len(otp_manager._challenges), 0)
        mock_smtp2.assert_not_called()

    def test_gmail_api_connection_failure_and_timeout_invalidate_challenge(self):
        """Gmail API ConnectError maps to 502 and ReadTimeout maps to 504, both invalidating challenge."""
        fake_client_conn = MagicMock()
        fake_client_conn.post = AsyncMock(side_effect=httpx.ConnectError("Connection failed"))
        cm_conn = MagicMock()
        cm_conn.__aenter__ = AsyncMock(return_value=fake_client_conn)
        cm_conn.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", "rtok"), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm_conn):
            with self.assertRaises(HTTPException) as ctx_conn:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
        self.assertEqual(ctx_conn.exception.status_code, 502)
        self.assertEqual(len(otp_manager._challenges), 0)

        otp_manager._last_requested_at.clear()
        fake_client_to = MagicMock()
        fake_client_to.post = AsyncMock(side_effect=httpx.ReadTimeout("Timed out"))
        cm_to = MagicMock()
        cm_to.__aenter__ = AsyncMock(return_value=fake_client_to)
        cm_to.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", "rtok"), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm_to):
            with self.assertRaises(HTTPException) as ctx_to:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
        self.assertEqual(ctx_to.exception.status_code, 504)
        self.assertEqual(len(otp_manager._challenges), 0)

    def test_gmail_api_missing_config_returns_503_and_error_redacts_secrets_and_otp(self):
        """Missing GMAIL_REFRESH_TOKEN with EMAIL_PROVIDER='gmail_api' returns 503; errors redact secret/token/OTP."""
        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", None):
            self.assertIsNone(resolve_email_provider())
            with self.assertRaises(HTTPException) as ctx_503:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx_503.exception.status_code, 503)

        otp_manager._last_requested_at.clear()
        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", "rtok"), \
             patch.object(settings, "GMAIL_FROM_EMAIL", None), \
             patch.object(settings, "SMTP_USERNAME", None), \
             patch.object(settings, "SMTP_FROM_EMAIL", "attendance@nammaclean.karnataka.gov.in"):
            self.assertIsNone(resolve_email_provider())
            with self.assertRaises(HTTPException) as ctx_sender_503:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))
            self.assertEqual(ctx_sender_503.exception.status_code, 503)

        otp_manager._last_requested_at.clear()
        secret_csec = "GOCSPX-super-secret-999"
        secret_rtok = "1//0g-refresh-secret-888"
        secret_atok = "ya29.access-secret-777"
        test_otp = "619428"

        tok_ok = MagicMock()
        tok_ok.status_code = 200
        tok_ok.json.return_value = {"access_token": secret_atok}
        send_err = MagicMock()
        send_err.status_code = 500
        send_err.json.return_value = {"error": {"message": f"Failed {secret_csec} {secret_rtok} {secret_atok}"}}
        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=[tok_ok, send_err, tok_ok, send_err])
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=fake_client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", secret_csec), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", secret_rtok), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm), \
             patch.object(otp_manager, "request_otp", return_value=("ch-gmail-redact", 300, test_otp)), \
             self.assertLogs("app.services.email_service", level="WARNING") as log_cm:
            ok, detail = asyncio.run(_send_gmail_api_async("driver@example.com", f"Code {test_otp}", "<p>Hi</p>", "Hi"))
            self.assertFalse(ok)
            for s in (secret_csec, secret_rtok, secret_atok, test_otp):
                self.assertNotIn(s, detail)
            with self.assertRaises(HTTPException) as ctx_502:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx_502.exception.status_code, 502)
        self.assertIn("Gmail API rejected the message", str(ctx_502.exception.detail))
        joined_logs = "\n".join(log_cm.output)
        for s in (secret_csec, secret_rtok, secret_atok, test_otp):
            self.assertNotIn(s, str(ctx_502.exception.detail))
            self.assertNotIn(s, joined_logs)

    def test_gmail_oauth_refresh_failure_surfaces_sanitized_cause_in_502_and_logs(self):
        """Expired/revoked Gmail refresh token produces sanitized OAuth hint in 502 and logs provider category."""
        from app.api.v1.attendance import _classify_sanitized_email_failure

        category, hint = _classify_sanitized_email_failure(
            "gmail_api",
            "Gmail OAuth token refresh failed (HTTP 400: invalid_grant: Token has been expired or revoked.)",
        )
        self.assertEqual(category, "gmail_oauth_refresh_failed")
        self.assertIn("Gmail OAuth refresh token", hint)

        secret_rtok = "1//expired-refresh-token-value"
        token_fail_resp = MagicMock(status_code=400)
        token_fail_resp.json.return_value = {
            "error": "invalid_grant",
            "error_description": f"Token has been expired or revoked {secret_rtok}",
        }
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=token_fail_resp)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=fake_client)
        cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(settings, "APP_ENV", "production"), \
             patch.object(settings, "APP_DEBUG", False), \
             patch.object(settings, "EMAIL_PROVIDER", "gmail_api"), \
             patch.object(settings, "GMAIL_CLIENT_ID", "cid"), \
             patch.object(settings, "GMAIL_CLIENT_SECRET", "csec-123"), \
             patch.object(settings, "GMAIL_REFRESH_TOKEN", secret_rtok), \
             patch.object(settings, "GMAIL_FROM_EMAIL", "prathamnettanige@gmail.com"), \
             patch("app.services.email_service.httpx.AsyncClient", return_value=cm), \
             self.assertLogs("app.api.v1.attendance", level="WARNING") as att_logs:
            with self.assertRaises(HTTPException) as ctx_502:
                asyncio.run(request_attendance_otp(current_user=self.worker, db=None))

        self.assertEqual(ctx_502.exception.status_code, 502)
        self.assertIn("Unable to deliver verification code via email server", str(ctx_502.exception.detail))
        self.assertIn("Gmail OAuth refresh token is invalid, revoked, or expired", str(ctx_502.exception.detail))
        self.assertNotIn(secret_rtok, str(ctx_502.exception.detail))
        att_joined = "\n".join(att_logs.output)
        self.assertIn("provider=gmail_api", att_joined)
        self.assertIn("category=gmail_oauth_refresh_failed", att_joined)
        self.assertNotIn(secret_rtok, att_joined)

    def test_validate_attendance_schedule_for_otp_daily_vs_recurring_and_window_400(self):
        """Strict half-open [start, start + 30 min) window for DailyWorkSchedule; inactive recurring raises 400."""
        from datetime import datetime
        from app.api.v1.attendance import _validate_attendance_schedule_for_otp
        from app.models.enums import DailyScheduleStatus
        from app.models.schedule import DailyWorkSchedule
        from app.schemas.schedule import ResolvedDailySchedule
        from app.services.daily_schedule_service import (
            evaluate_daily_check_in_window,
            validate_recurrence,
        )
        from app.services.schedule_service import KOLKATA_TZ

        fake_db = MagicMock()
        today_date = datetime(2026, 12, 22, 7, 0, tzinfo=KOLKATA_TZ).date()
        inactive_recurring = ResolvedDailySchedule(
            is_scheduled_workday=False,
            schedule_id=uuid.uuid4(),
            reason="Day off",
        )

        # 1. No published daily schedule -> HTTP 400 (legacy recurring never overrides or blocks)
        with patch("app.api.v1.attendance.resolve_applicable_daily_schedule", AsyncMock(return_value=None)), \
             patch("app.api.v1.attendance.get_resolved_worker_schedule", AsyncMock(return_value=inactive_recurring)):
            with self.assertRaises(HTTPException) as ctx_off:
                asyncio.run(_validate_attendance_schedule_for_otp(fake_db, self.worker_id, today_date))
            self.assertEqual(ctx_off.exception.status_code, 400)
            self.assertIn("No published daily shift is assigned to you for today", ctx_off.exception.detail)

        daily_shift = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=today_date,
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            status=DailyScheduleStatus.PUBLISHED.value,
        )

        # 2. Before shift start (06:59:59 IST) -> NOT_OPEN / HTTP 400
        before_start = datetime(2026, 12, 22, 6, 59, 59, tzinfo=KOLKATA_TZ)
        self.assertEqual(evaluate_daily_check_in_window(daily_shift, before_start)[0], "NOT_OPEN")
        with patch("app.api.v1.attendance.get_resolved_worker_schedule", AsyncMock(return_value=inactive_recurring)), \
             patch("app.api.v1.attendance.get_kolkata_now", return_value=before_start):
            with self.assertRaises(HTTPException) as ctx_early:
                asyncio.run(
                    _validate_attendance_schedule_for_otp(
                        fake_db, self.worker_id, today_date, daily_sched=daily_shift
                    )
                )
            self.assertEqual(ctx_early.exception.status_code, 400)
            self.assertIn("not opened yet", ctx_early.exception.detail)

        # 3. Exactly at shift start (07:00:00 IST) -> OPEN / allowed
        at_start = datetime(2026, 12, 22, 7, 0, 0, tzinfo=KOLKATA_TZ)
        self.assertEqual(evaluate_daily_check_in_window(daily_shift, at_start)[0], "OPEN")
        with patch("app.api.v1.attendance.get_resolved_worker_schedule", AsyncMock(return_value=inactive_recurring)), \
             patch("app.api.v1.attendance.get_kolkata_now", return_value=at_start):
            sched_id, exc_reason = asyncio.run(
                _validate_attendance_schedule_for_otp(
                    fake_db, self.worker_id, today_date, daily_sched=daily_shift
                )
            )
            self.assertIsNone(sched_id)
            self.assertIsNone(exc_reason)

        # 4. Just before 30-min deadline (07:29:59 IST) -> OPEN / allowed
        just_before_close = datetime(2026, 12, 22, 7, 29, 59, tzinfo=KOLKATA_TZ)
        self.assertEqual(evaluate_daily_check_in_window(daily_shift, just_before_close)[0], "OPEN")

        # 5. Exactly at 30-min deadline (07:30:00 IST) -> EXPIRED / HTTP 400
        at_close = datetime(2026, 12, 22, 7, 30, 0, tzinfo=KOLKATA_TZ)
        self.assertEqual(evaluate_daily_check_in_window(daily_shift, at_close)[0], "EXPIRED")
        with patch("app.api.v1.attendance.get_resolved_worker_schedule", AsyncMock(return_value=inactive_recurring)), \
             patch("app.api.v1.attendance.get_kolkata_now", return_value=at_close):
            with self.assertRaises(HTTPException) as ctx_exp:
                asyncio.run(
                    _validate_attendance_schedule_for_otp(
                        fake_db, self.worker_id, today_date, daily_sched=daily_shift
                    )
                )
            self.assertEqual(ctx_exp.exception.status_code, 400)
            self.assertIn("30-minute check-in window ended", ctx_exp.exception.detail)

        # 6. Recurrence validation boundaries
        self.assertEqual(validate_recurrence(False, today_date, None, [1, 2]), (None, None))
        with self.assertRaises(HTTPException) as ctx_end:
            validate_recurrence(True, today_date, datetime(2026, 12, 21, tzinfo=KOLKATA_TZ).date(), None)
        self.assertEqual(ctx_end.exception.status_code, 422)
        with self.assertRaises(HTTPException) as ctx_day:
            validate_recurrence(True, today_date, None, [0, 8])
        self.assertEqual(ctx_day.exception.status_code, 422)
        self.assertEqual(validate_recurrence(True, today_date, None, [5, 1, 5, 3]), (None, [1, 3, 5]))

    def test_schedule_removal_helpers(self):
        """Unit tests for cancel, delete-draft, and stop-recurrence service helpers."""
        from datetime import date, datetime
        from app.models.enums import DailyScheduleStatus
        from app.models.schedule import DailyWorkSchedule
        from app.services.daily_schedule_service import (
            cancel_daily_schedule,
            delete_draft_daily_schedule,
            stop_daily_schedule_recurrence,
        )

        # Helpers for mocking SQLAlchemy async db.execute(...).scalar_one()
        def make_scalar_result(val):
            res = MagicMock()
            res.scalar_one.return_value = val
            return res

        # 1. cancel_daily_schedule appends audit note and sets CANCELLED
        sched_pub = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=date(2026, 12, 23),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            status=DailyScheduleStatus.PUBLISHED.value,
            notes="Morning route",
        )
        db = MagicMock()
        db.commit = AsyncMock()
        with patch("app.services.daily_schedule_service._get_schedule_or_404", AsyncMock(return_value=sched_pub)), \
             patch("app.services.daily_schedule_service.serialize_daily_schedules", AsyncMock(return_value=[sched_pub])):
            res = asyncio.run(cancel_daily_schedule(db, sched_pub, "sup@bbmp.gov.in", "Vehicle breakdown"))
        self.assertEqual(res.status, DailyScheduleStatus.CANCELLED.value)
        self.assertIsNotNone(res.cancelled_at)
        self.assertIn("Cancelled by sup@bbmp.gov.in", res.notes)
        self.assertIn("Vehicle breakdown", res.notes)

        # 2. cancel_daily_schedule rejects COMPLETED or CANCELLED with 409
        for bad_status in (DailyScheduleStatus.COMPLETED.value, DailyScheduleStatus.CANCELLED.value):
            bad_sched = DailyWorkSchedule(
                id=uuid.uuid4(),
                ward_id=uuid.uuid4(),
                work_date=date(2026, 12, 23),
                shift_start_time="07:00",
                shift_end_time="14:00",
                is_overnight=False,
                status=bad_status,
            )
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(cancel_daily_schedule(db, bad_sched, "sup@bbmp.gov.in"))
            self.assertEqual(ctx.exception.status_code, 409)

        # 3. delete_draft_daily_schedule allows clean DRAFT
        draft = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=date(2026, 12, 23),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            status=DailyScheduleStatus.DRAFT.value,
        )
        db_del = MagicMock()
        db_del.execute = AsyncMock(side_effect=[make_scalar_result(0), make_scalar_result(0)])
        db_del.delete = AsyncMock()
        db_del.commit = AsyncMock()
        asyncio.run(delete_draft_daily_schedule(db_del, draft))
        db_del.delete.assert_awaited_once_with(draft)

        # 4. delete_draft_daily_schedule rejects non-DRAFT with 409
        with self.assertRaises(HTTPException) as ctx_non_draft:
            asyncio.run(delete_draft_daily_schedule(db_del, sched_pub))
        self.assertEqual(ctx_non_draft.exception.status_code, 409)

        # 5. delete_draft_daily_schedule rejects DRAFT with linked attendance
        db_att = MagicMock()
        db_att.execute = AsyncMock(side_effect=[make_scalar_result(1)])
        with self.assertRaises(HTTPException) as ctx_att:
            asyncio.run(delete_draft_daily_schedule(db_att, draft))
        self.assertEqual(ctx_att.exception.status_code, 409)

        # 6. delete_draft_daily_schedule rejects DRAFT with child occurrences
        db_child = MagicMock()
        db_child.execute = AsyncMock(side_effect=[make_scalar_result(0), make_scalar_result(2)])
        with self.assertRaises(HTTPException) as ctx_child:
            asyncio.run(delete_draft_daily_schedule(db_child, draft))
        self.assertEqual(ctx_child.exception.status_code, 409)

        # 7. stop_daily_schedule_recurrence sets recurrence_end_date
        rec = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=date(2026, 12, 23),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            is_recurring=True,
            status=DailyScheduleStatus.PUBLISHED.value,
        )
        db_rec = MagicMock()
        db_rec.commit = AsyncMock()
        with patch("app.services.daily_schedule_service._get_schedule_or_404", AsyncMock(return_value=rec)), \
             patch("app.services.daily_schedule_service.serialize_daily_schedules", AsyncMock(return_value=[rec])):
            out = asyncio.run(stop_daily_schedule_recurrence(db_rec, rec, date(2026, 12, 25)))
        self.assertTrue(out.is_recurring)
        self.assertEqual(out.recurrence_end_date, date(2026, 12, 25))

        # 8. stop_daily_schedule_recurrence disables recurrence if cutoff < work_date
        with patch("app.services.daily_schedule_service._get_schedule_or_404", AsyncMock(return_value=rec)), \
             patch("app.services.daily_schedule_service.serialize_daily_schedules", AsyncMock(return_value=[rec])):
            out2 = asyncio.run(stop_daily_schedule_recurrence(db_rec, rec, date(2026, 12, 22)))
        self.assertFalse(out2.is_recurring)
        self.assertIsNone(out2.recurrence_end_date)

        # 9. stop_daily_schedule_recurrence rejects non-recurring schedule with 409
        with self.assertRaises(HTTPException) as ctx_not_rec:
            asyncio.run(stop_daily_schedule_recurrence(db_rec, draft, date(2026, 12, 23)))
        self.assertEqual(ctx_not_rec.exception.status_code, 409)

    def test_list_my_daily_schedules_filters_to_user_and_excludes_cancelled(self):
        """Ensure /daily-schedules/me query scopes strictly to user_id and excludes DRAFT/CANCELLED."""
        from app.services.daily_schedule_service import list_my_daily_schedules

        captured_sql = []

        async def fake_execute(stmt):
            captured_sql.append(str(stmt))
            res = MagicMock()
            res.scalars.return_value.unique.return_value.all.return_value = []
            return res

        db = MagicMock()
        db.execute = fake_execute
        with patch("app.services.daily_schedule_service.reconcile_expired_schedules", AsyncMock(return_value=0)), \
             patch("app.services.daily_schedule_service.ensure_recurring_occurrences", AsyncMock(return_value=0)), \
             patch("app.services.daily_schedule_service.serialize_daily_schedules", AsyncMock(return_value=[])):
            out = asyncio.run(list_my_daily_schedules(db=db, user_id=self.worker_id))

        self.assertEqual(out, [])
        self.assertEqual(len(captured_sql), 1)
        sql_text = captured_sql[0]
        self.assertIn("driver_id", sql_text)
        self.assertIn("daily_schedule_workers", sql_text)
        self.assertIn("status IN", sql_text)
        self.assertNotIn("CANCELLED", sql_text)
        self.assertNotIn("DRAFT", sql_text)

    def test_update_recurring_daily_schedule_guards_and_propagation(self):
        """Unit tests for update_recurring_daily_schedule safety, history preservation, and conflicts."""
        from datetime import date
        from app.models.enums import DailyScheduleStatus
        from app.models.schedule import DailyWorkSchedule
        from app.schemas.daily_schedule import DailyScheduleRecurringUpdateRequest
        from app.services.daily_schedule_service import update_recurring_daily_schedule

        db = MagicMock()
        db.commit = AsyncMock()
        db.expire_all = MagicMock()

        # 1. Non-recurring schedule rejected with 409
        non_rec = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=date(2026, 12, 23),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            is_recurring=False,
            status=DailyScheduleStatus.PUBLISHED.value,
        )
        with self.assertRaises(HTTPException) as ctx1:
            asyncio.run(update_recurring_daily_schedule(db, non_rec, DailyScheduleRecurringUpdateRequest()))
        self.assertEqual(ctx1.exception.status_code, 409)

        # 2. CANCELLED recurring template rejected with 409
        cancelled_rec = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=date(2026, 12, 22),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            is_recurring=True,
            status=DailyScheduleStatus.CANCELLED.value,
        )
        with self.assertRaises(HTTPException) as ctx2:
            asyncio.run(update_recurring_daily_schedule(db, cancelled_rec, DailyScheduleRecurringUpdateRequest()))
        self.assertEqual(ctx2.exception.status_code, 409)

        # 3. COMPLETED recurring template preserves COMPLETED status, updates future safe child, skips COMPLETED/conflicting
        tmpl = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=uuid.uuid4(),
            work_date=date(2026, 12, 22),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            is_recurring=True,
            status=DailyScheduleStatus.COMPLETED.value,
            notes="Original",
            worker_assignments=[],
        )
        safe_child = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=tmpl.ward_id,
            work_date=date(2026, 12, 24),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            parent_schedule_id=tmpl.id,
            status=DailyScheduleStatus.PUBLISHED.value,
            worker_assignments=[],
        )
        conflict_child = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=tmpl.ward_id,
            work_date=date(2026, 12, 25),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            parent_schedule_id=tmpl.id,
            status=DailyScheduleStatus.PUBLISHED.value,
            worker_assignments=[],
        )
        done_child = DailyWorkSchedule(
            id=uuid.uuid4(),
            ward_id=tmpl.ward_id,
            work_date=date(2026, 12, 26),
            shift_start_time="07:00",
            shift_end_time="14:00",
            is_overnight=False,
            parent_schedule_id=tmpl.id,
            status=DailyScheduleStatus.COMPLETED.value,
            worker_assignments=[],
        )

        child_res = MagicMock()
        child_res.scalars.return_value.unique.return_value.all.return_value = [
            safe_child, conflict_child, done_child
        ]
        att_res = MagicMock()
        att_res.scalars.return_value.all.return_value = []
        db_ok = MagicMock()
        db_ok.execute = AsyncMock(side_effect=[child_res, att_res])
        db_ok.commit = AsyncMock()
        db_ok.expire_all = MagicMock()

        async def fake_conflict(*args, **kwargs):
            if kwargs.get("work_date") == date(2026, 12, 25):
                raise HTTPException(status_code=409, detail="Driver conflict")

        from datetime import datetime, timezone
        from app.schemas.daily_schedule import DailyScheduleResponse
        now_utc = datetime.now(timezone.utc)
        fake_serialized = DailyScheduleResponse(
            id=tmpl.id,
            ward_id=tmpl.ward_id,
            work_date=tmpl.work_date,
            shift_start_time="08:00",
            shift_end_time="15:00",
            is_overnight=False,
            is_recurring=True,
            status=DailyScheduleStatus.COMPLETED.value,
            created_at=now_utc,
            updated_at=now_utc,
        )
        with patch("app.services.daily_schedule_service._validate_schedule_resources", AsyncMock()), \
             patch("app.services.daily_schedule_service._check_schedule_conflicts_locked", side_effect=fake_conflict), \
             patch("app.services.daily_schedule_service.get_kolkata_today", return_value=date(2026, 12, 22)), \
             patch("app.services.daily_schedule_service._get_schedule_or_404", AsyncMock(return_value=tmpl)), \
             patch("app.services.daily_schedule_service.serialize_daily_schedules", AsyncMock(return_value=[fake_serialized])):
            out = asyncio.run(
                update_recurring_daily_schedule(
                    db_ok,
                    tmpl,
                    DailyScheduleRecurringUpdateRequest(
                        shift_start_time="08:00",
                        shift_end_time="15:00",
                        notes="Updated",
                        apply_to_future=True,
                    ),
                )
            )

        self.assertEqual(tmpl.status, DailyScheduleStatus.COMPLETED.value)
        self.assertEqual(tmpl.shift_start_time, "08:00")
        self.assertEqual(safe_child.shift_start_time, "08:00")
        self.assertEqual(conflict_child.shift_start_time, "07:00")
        self.assertEqual(done_child.shift_start_time, "07:00")
        self.assertEqual(out.updated_future_count, 1)
        self.assertEqual(out.skipped_future_count, 2)
        self.assertEqual(out.skipped_conflicts, [date(2026, 12, 25)])


if __name__ == "__main__":
    unittest.main()
