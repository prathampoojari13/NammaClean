"""
Isolated unit tests for Attendance OTP dispatch and SMTP lifecycle handling.
Uses standard unittest.TestCase and synchronous coroutine driving to avoid
Windows sandbox socketpair/event-loop blocking while verifying all SMTP and HTTP status boundaries.
"""

import asyncio
import os
import sys
import unittest
import uuid

# Ensure workspace root is in python path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from unittest.mock import patch, MagicMock
from fastapi import HTTPException

from app.core.config import settings
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.email_service import _send_smtp_sync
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
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service.smtplib.SMTP") as mock_smtp_cls:
            mock_server = MagicMock()
            mock_smtp_cls.return_value = mock_server

            success, detail = _send_smtp_sync("worker@example.com", "Test Subject", "<p>Body</p>", "Body")
            self.assertTrue(success)
            self.assertIn("Email delivered successfully", detail)
            mock_server.sendmail.assert_called_once()
            mock_server.quit.assert_called_once()

    def test_smtp_cleanup_on_tls_exception(self):
        """Verify server.quit() or close() is invoked in finally block even if starttls fails."""
        with patch.object(settings, "SMTP_HOST", "mock-smtp-host"), \
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service.smtplib.SMTP") as mock_smtp_cls:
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
             patch.object(settings, "SMTP_TLS", True), \
             patch("app.services.email_service.smtplib.SMTP") as mock_smtp_cls:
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


if __name__ == "__main__":
    unittest.main()
