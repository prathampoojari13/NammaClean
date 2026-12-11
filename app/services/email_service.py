"""
Email service for NammaClean transactional and OTP notifications.
Integrates standard SMTP with TLS support, honest delivery status, and graceful non-blocking execution.
"""

import asyncio
import base64
import logging
import smtplib
import socket
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Tuple, Optional, Dict, Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

RESEND_API_URL = "https://api.resend.com/emails"
BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"
GMAIL_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def _connect_ipv4_first(host: str, port: int, timeout: float) -> socket.socket:
    """
    Connects to host:port preferring IPv4 (AF_INET) addresses first to avoid
    [Errno 101] Network is unreachable in containers without IPv6 egress routing.
    Falls back to standard dual-stack resolution if no IPv4 address is returned.
    """
    try:
        ipv4_infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror:
        ipv4_infos = []

    last_err: Optional[OSError] = None
    for family, socktype, proto, _canonname, sockaddr in ipv4_infos:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_err = exc
            sock.close()

    try:
        return socket.create_connection((host, port), timeout)
    except OSError as exc:
        if last_err is not None and not ipv4_infos:
            raise last_err from exc
        raise


class _IPv4SMTP(smtplib.SMTP):
    """SMTP client that prefers IPv4 sockets while preserving hostname for TLS SNI."""

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return _connect_ipv4_first(host, port, timeout)


class _IPv4SMTP_SSL(smtplib.SMTP_SSL):
    """SMTP_SSL client that prefers IPv4 sockets while preserving hostname for TLS SNI."""

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return _connect_ipv4_first(host, port, timeout)


def check_smtp_connectivity(timeout_seconds: float = 5.0) -> Dict[str, Any]:
    """
    Safe, non-credentialed diagnostic checking DNS resolution and TCP connectivity
    to the configured SMTP endpoint without sending credentials or emails.
    """
    host = (settings.SMTP_HOST or "").strip()
    if not host:
        return {"configured": False, "reachable": False, "detail": "SMTP_HOST is not configured."}
    try:
        sock = _connect_ipv4_first(host, settings.SMTP_PORT, timeout_seconds)
        sock.close()
        return {"configured": True, "reachable": True, "port": settings.SMTP_PORT}
    except Exception as exc:
        return {"configured": True, "reachable": False, "port": settings.SMTP_PORT, "error": type(exc).__name__}


def _redact_secrets(text: str, extra_secrets: Tuple[str, ...] = ()) -> str:
    """Scrubs configured SMTP, Resend, Brevo, and Gmail OAuth credentials from error strings."""
    redacted = text or ""
    for secret_attr in (
        "SMTP_PASSWORD",
        "RESEND_API_KEY",
        "BREVO_API_KEY",
        "GMAIL_CLIENT_SECRET",
        "GMAIL_REFRESH_TOKEN",
    ):
        secret_val = (getattr(settings, secret_attr, None) or "").strip()
        if secret_val:
            redacted = redacted.replace(secret_val, "[REDACTED]")
    for extra in extra_secrets:
        extra_clean = (extra or "").strip()
        if extra_clean:
            redacted = redacted.replace(extra_clean, "[REDACTED]")
    return redacted


def _send_smtp_sync(to_email: str, subject: str, html_body: str, text_body: str) -> Tuple[bool, str]:
    """
    Synchronous SMTP dispatch. Run in a background thread via asyncio.to_thread.
    """
    smtp_host = (settings.SMTP_HOST or "").strip()
    if not smtp_host:
        logger.info(
            "[EmailService] SMTP_HOST not configured. Email to %s skipped (simulated delivery in dev).",
            to_email,
        )
        return False, "SMTP server is not configured in this environment."

    # Determine sender email: if SMTP_FROM_EMAIL is unconfigured or default BBMP domain,
    # and SMTP_USERNAME is a valid email (e.g. Gmail), prefer SMTP_USERNAME to prevent 553 envelope rejection.
    sender_email = settings.SMTP_FROM_EMAIL
    if settings.SMTP_USERNAME and "@" in settings.SMTP_USERNAME:
        if not sender_email or sender_email == "attendance@nammaclean.karnataka.gov.in":
            sender_email = settings.SMTP_USERNAME

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender_email
    msg["To"] = to_email

    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    server = None
    try:
        timeout_seconds = 8
        tls_context = ssl.create_default_context()
        if settings.SMTP_PORT == 465:
            server = _IPv4SMTP_SSL(smtp_host, settings.SMTP_PORT, timeout=timeout_seconds, context=tls_context)
            server.ehlo()
        elif settings.SMTP_TLS:
            server = _IPv4SMTP(smtp_host, settings.SMTP_PORT, timeout=timeout_seconds)
            server.ehlo()
            server.starttls(context=tls_context)
            server.ehlo()
        else:
            server = _IPv4SMTP(smtp_host, settings.SMTP_PORT, timeout=timeout_seconds)

        if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
            server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)

        server.sendmail(sender_email, [to_email], msg.as_string())
        logger.info("[EmailService] Successfully sent email to %s via %s", to_email, smtp_host)
        return True, "Email accepted by SMTP server for delivery."
    except Exception as exc:
        # Never log or expose raw credential objects
        err_msg = _redact_secrets(str(exc))
        logger.warning("[EmailService] Failed to deliver email to %s: %s", to_email, err_msg)
        return False, f"SMTP delivery failed: {err_msg}"
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                try:
                    server.close()
                except Exception:
                    pass


def _resolve_resend_sender() -> Optional[str]:
    """Returns the configured sender address for Resend without assuming an unverified default."""
    resend_from = (getattr(settings, "RESEND_FROM_EMAIL", None) or "").strip()
    if resend_from:
        return resend_from
    smtp_from = (getattr(settings, "SMTP_FROM_EMAIL", None) or "").strip()
    return smtp_from or None


def _resolve_brevo_sender() -> Optional[Dict[str, str]]:
    """Returns the configured Brevo sender object without assuming an unverified default."""
    raw_sender = (getattr(settings, "BREVO_FROM_EMAIL", None) or "").strip()
    if not raw_sender:
        raw_sender = (getattr(settings, "SMTP_FROM_EMAIL", None) or "").strip()
    if not raw_sender:
        return None
    if "<" in raw_sender and ">" in raw_sender:
        name_part, addr_part = raw_sender.split("<", 1)
        email_addr = addr_part.split(">", 1)[0].strip()
        name_clean = name_part.strip().strip('"')
        if not email_addr:
            return None
        return {"name": name_clean, "email": email_addr} if name_clean else {"email": email_addr}
    return {"email": raw_sender}


def _resolve_gmail_api_sender() -> Optional[str]:
    """Returns the configured sender address for Gmail API without assuming an unverified default."""
    gmail_from = (getattr(settings, "GMAIL_FROM_EMAIL", None) or "").strip()
    if gmail_from:
        return gmail_from
    smtp_user = (getattr(settings, "SMTP_USERNAME", None) or "").strip()
    if smtp_user and "@" in smtp_user:
        return smtp_user
    smtp_from = (getattr(settings, "SMTP_FROM_EMAIL", None) or "").strip()
    if smtp_from and smtp_from != "attendance@nammaclean.karnataka.gov.in":
        return smtp_from
    return None


def _has_gmail_api_credentials() -> bool:
    return all(
        (getattr(settings, attr, None) or "").strip()
        for attr in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN")
    )


def resolve_email_provider() -> Optional[str]:
    """
    Determines which configured email provider ('gmail_api', 'brevo', 'smtp', or 'resend') to use without silent fallback.
    In 'auto' mode:
    1. Prefer Gmail API when OAuth credentials and sender address are configured (HTTPS port 443).
    2. Prefer Brevo when BREVO_API_KEY and a sender address are configured (HTTPS port 443).
    3. Otherwise prefer SMTP when SMTP_HOST is configured and Resend is unset or uses '@resend.dev' sandbox.
    4. Otherwise use Resend when RESEND_API_KEY is configured, or SMTP when SMTP_HOST is configured.
    """
    mode = (getattr(settings, "EMAIL_PROVIDER", "auto") or "auto").strip().lower()
    gmail_ready = _has_gmail_api_credentials()
    brevo_key = (getattr(settings, "BREVO_API_KEY", None) or "").strip()
    smtp_host = (getattr(settings, "SMTP_HOST", None) or "").strip()
    resend_key = (getattr(settings, "RESEND_API_KEY", None) or "").strip()

    if mode == "gmail_api":
        return "gmail_api" if (gmail_ready and _resolve_gmail_api_sender() is not None) else None
    if mode == "brevo":
        return "brevo" if brevo_key else None
    if mode == "smtp":
        return "smtp" if smtp_host else None
    if mode == "resend":
        return "resend" if resend_key else None

    if gmail_ready and _resolve_gmail_api_sender() is not None:
        return "gmail_api"
    if brevo_key and _resolve_brevo_sender() is not None:
        return "brevo"

    resend_sender = (_resolve_resend_sender() or "").lower()
    is_sandbox_sender = resend_sender.endswith("@resend.dev") or "@resend.dev>" in resend_sender
    if smtp_host and (not resend_key or is_sandbox_sender):
        return "smtp"
    if resend_key:
        return "resend"
    if smtp_host:
        return "smtp"
    return None


async def _send_resend_async(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> Tuple[bool, str]:
    """
    Dispatches email via Resend HTTPS API (port 443) for environments where outbound SMTP is blocked.
    """
    api_key = (getattr(settings, "RESEND_API_KEY", None) or "").strip()
    if not api_key:
        return False, "RESEND_API_KEY is not configured."

    sender_email = _resolve_resend_sender()
    if not sender_email:
        return False, "Sender email address is not configured for Resend."

    payload = {
        "from": sender_email,
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0)) as client:
            response = await client.post(RESEND_API_URL, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        logger.warning("[EmailService] Resend API request timed out for %s", to_email)
        raise asyncio.TimeoutError("Resend API request timed out.") from exc
    except httpx.RequestError as exc:
        logger.warning("[EmailService] Resend connection error for %s: %s", to_email, type(exc).__name__)
        return False, f"Resend connection failed: {type(exc).__name__}"
    except Exception as exc:
        logger.warning("[EmailService] Unexpected Resend error for %s: %s", to_email, type(exc).__name__)
        return False, f"Resend delivery failed: {type(exc).__name__}"

    if 200 <= response.status_code < 300:
        logger.info("[EmailService] Successfully sent email to %s via Resend HTTPS API", to_email)
        return True, "Email accepted by Resend API for delivery."

    err_detail = f"HTTP {response.status_code}"
    try:
        data = response.json()
        if isinstance(data, dict) and data.get("message"):
            err_detail = f"HTTP {response.status_code}: {str(data['message'])[:200]}"
    except Exception:
        pass
    logger.warning("[EmailService] Resend API rejected email to %s (%s)", to_email, _redact_secrets(err_detail))
    return False, f"Resend delivery failed ({_redact_secrets(err_detail)})"


async def _send_brevo_async(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> Tuple[bool, str]:
    """
    Dispatches email via Brevo Transactional Email HTTPS API (port 443) for environments
    where outbound SMTP is blocked and custom-domain verification is not required.
    """
    api_key = (getattr(settings, "BREVO_API_KEY", None) or "").strip()
    if not api_key:
        return False, "BREVO_API_KEY is not configured."

    sender = _resolve_brevo_sender()
    if not sender:
        return False, "Sender email address is not configured for Brevo."

    payload = {
        "sender": sender,
        "to": [{"email": to_email}],
        "subject": subject,
        "htmlContent": html_body,
        "textContent": text_body,
    }
    headers = {
        "api-key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0)) as client:
            response = await client.post(BREVO_API_URL, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        logger.warning("[EmailService] Brevo API request timed out for %s", to_email)
        raise asyncio.TimeoutError("Brevo API request timed out.") from exc
    except httpx.RequestError as exc:
        logger.warning("[EmailService] Brevo connection error for %s: %s", to_email, type(exc).__name__)
        return False, f"Brevo connection failed: {type(exc).__name__}"
    except Exception as exc:
        logger.warning("[EmailService] Unexpected Brevo error for %s: %s", to_email, type(exc).__name__)
        return False, f"Brevo delivery failed: {type(exc).__name__}"

    if 200 <= response.status_code < 300:
        logger.info("[EmailService] Successfully sent email to %s via Brevo HTTPS API", to_email)
        return True, "Email accepted by Brevo API for delivery."

    err_detail = f"HTTP {response.status_code}"
    try:
        data = response.json()
        if isinstance(data, dict) and data.get("message"):
            err_detail = f"HTTP {response.status_code}: {str(data['message'])[:200]}"
    except Exception:
        pass
    redacted_detail = _redact_secrets(err_detail)
    logger.warning("[EmailService] Brevo API rejected email to %s (%s)", to_email, redacted_detail)
    return False, f"Brevo delivery failed ({redacted_detail})"


async def _send_gmail_api_async(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> Tuple[bool, str]:
    """
    Dispatches email via Google Gmail REST API over HTTPS (port 443) using OAuth2 refresh-token exchange.
    """
    client_id = (getattr(settings, "GMAIL_CLIENT_ID", None) or "").strip()
    client_secret = (getattr(settings, "GMAIL_CLIENT_SECRET", None) or "").strip()
    refresh_token = (getattr(settings, "GMAIL_REFRESH_TOKEN", None) or "").strip()
    if not (client_id and client_secret and refresh_token):
        return False, "Gmail API OAuth credentials are not configured."

    sender_email = _resolve_gmail_api_sender()
    if not sender_email:
        return False, "Sender email address is not configured for Gmail API."

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender_email
    msg["To"] = to_email
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

    access_token = ""
    try:
        # Bound each sequential HTTP call to 4.5s so token refresh + send fit within the 10s outer timeout.
        async with httpx.AsyncClient(timeout=httpx.Timeout(4.5, connect=3.0)) as client:
            token_resp = await client.post(
                GMAIL_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            if not (200 <= token_resp.status_code < 300):
                tok_err = f"HTTP {token_resp.status_code}"
                try:
                    tok_data = token_resp.json()
                    if isinstance(tok_data, dict):
                        err_code = tok_data.get("error") or ""
                        err_desc = tok_data.get("error_description") or ""
                        combined = ": ".join(p for p in (str(err_code).strip(), str(err_desc).strip()) if p)
                        if combined:
                            tok_err = f"HTTP {token_resp.status_code}: {combined[:200]}"
                except Exception:
                    pass
                redacted_tok_err = _redact_secrets(tok_err)
                logger.warning("[EmailService] Gmail OAuth token refresh failed (%s)", redacted_tok_err)
                return False, f"Gmail OAuth token refresh failed ({redacted_tok_err})"

            try:
                tok_json = token_resp.json()
                access_token = (tok_json.get("access_token") or "").strip() if isinstance(tok_json, dict) else ""
            except Exception:
                access_token = ""

            if not access_token:
                logger.warning("[EmailService] Gmail OAuth token response missing access_token")
                return False, "Gmail OAuth token response missing access_token."

            send_resp = await client.post(
                GMAIL_SEND_URL,
                json={"raw": raw_b64},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
            )
    except httpx.TimeoutException as exc:
        logger.warning("[EmailService] Gmail API request timed out for %s", to_email)
        raise asyncio.TimeoutError("Gmail API request timed out.") from exc
    except httpx.RequestError as exc:
        logger.warning("[EmailService] Gmail API connection error for %s: %s", to_email, type(exc).__name__)
        return False, f"Gmail API connection failed: {type(exc).__name__}"
    except Exception as exc:
        logger.warning("[EmailService] Unexpected Gmail API error for %s: %s", to_email, type(exc).__name__)
        return False, f"Gmail API delivery failed: {type(exc).__name__}"

    if 200 <= send_resp.status_code < 300:
        logger.info("[EmailService] Successfully sent email to %s via Gmail HTTPS API", to_email)
        return True, "Email accepted by Gmail API for delivery."

    err_detail = f"HTTP {send_resp.status_code}"
    try:
        data = send_resp.json()
        if isinstance(data, dict):
            err_obj = data.get("error")
            msg_val = err_obj.get("message") if isinstance(err_obj, dict) else data.get("message")
            if msg_val:
                err_detail = f"HTTP {send_resp.status_code}: {str(msg_val)[:200]}"
    except Exception:
        pass
    redacted_detail = _redact_secrets(err_detail, extra_secrets=(access_token,))
    logger.warning("[EmailService] Gmail API rejected email to %s (%s)", to_email, redacted_detail)
    return False, f"Gmail API delivery failed ({redacted_detail})"


async def send_attendance_otp_email(to_email: str, otp: str, expiry_minutes: int = 5) -> Tuple[bool, str]:
    """
    Dispatches a single-use attendance verification OTP to the worker's registered email.
    """
    subject = f"NammaClean — Attendance Verification Code: {otp}"
    text_body = (
        f"Namaskara,\n\n"
        f"Your single-use attendance verification code is: {otp}\n\n"
        f"This code will expire in {expiry_minutes} minutes. Please do not share this code with anyone.\n\n"
        f"Bruhat Bengaluru Mahanagara Palike (BBMP) — NammaClean Portal"
    )
    html_body = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <title>NammaClean Attendance Code</title>
    </head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #F5F9F5; padding: 24px;">
      <div style="max-width: 500px; margin: 0 auto; background-color: #FFFFFF; border-radius: 12px; border: 1px solid #D5E3D7; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05);">
        <div style="background-color: #183B2A; padding: 20px 24px; text-align: center;">
          <h1 style="color: #FFFFFF; margin: 0; font-size: 20px; font-weight: 750; letter-spacing: -0.02em;">NammaClean</h1>
          <p style="color: #74C69D; margin: 4px 0 0 0; font-size: 13px;">BBMP Civic Workforce Attendance</p>
        </div>
        <div style="padding: 28px 24px; text-align: center;">
          <p style="color: #2F3E35; font-size: 15px; margin: 0 0 16px 0;">Your single-use roll-call attendance verification code is:</p>
          <div style="display: inline-block; background-color: #E8F5E9; border: 2px dashed #2E7D32; border-radius: 8px; padding: 12px 28px; margin: 0 auto 20px auto;">
            <span style="font-size: 32px; font-weight: 800; letter-spacing: 6px; color: #1B5E20; font-family: monospace;">{otp}</span>
          </div>
          <p style="color: #5A7565; font-size: 13px; margin: 0 0 8px 0;">This code is valid for <strong>{expiry_minutes} minutes</strong> and can only be used once.</p>
          <p style="color: #94A3B8; font-size: 12px; margin: 0;">If you did not request this attendance verification code, please inform your Ward Supervisor immediately.</p>
        </div>
        <div style="background-color: #F8FAF8; padding: 14px 24px; border-top: 1px solid #E2E8F0; text-align: center;">
          <p style="color: #64748B; font-size: 11px; margin: 0;">Govt of Karnataka • Bruhat Bengaluru Mahanagara Palike (BBMP)</p>
        </div>
      </div>
    </body>
    </html>
    """
    provider = resolve_email_provider()
    if provider == "gmail_api":
        # When Gmail API is selected, do not silently fall back to other providers on failure.
        return await _send_gmail_api_async(to_email, subject, html_body, text_body)
    if provider == "brevo":
        # When Brevo is selected, do not silently fall back to SMTP/Resend on failure.
        return await _send_brevo_async(to_email, subject, html_body, text_body)
    if provider == "resend":
        # When Resend is selected, do not silently fall back to SMTP on failure.
        return await _send_resend_async(to_email, subject, html_body, text_body)

    return await asyncio.to_thread(_send_smtp_sync, to_email, subject, html_body, text_body)
