import html
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import logging

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^\s@<>\r\n]+@[^\s@<>\r\n]+\.[^\s@<>\r\n]+$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_HEADER_CTRL_RE = re.compile(r"[\r\n\x00]+")
_MAX_RECIPIENTS = 20


def is_smtp_configured() -> bool:
    return bool(
        os.environ.get("SMTP_HOST", "").strip()
        and os.environ.get("SMTP_FROM", "").strip()
    )


def _smtp_settings() -> tuple[str, int, str | None, str | None, str, bool]:
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    smtp_port_raw = os.environ.get("SMTP_PORT", "587").strip()
    try:
        smtp_port = int(smtp_port_raw)
    except ValueError:
        smtp_port = 587
    smtp_user = os.environ.get("SMTP_USER", "").strip() or None
    smtp_password = os.environ.get("SMTP_PASSWORD", "").strip() or None
    smtp_from = os.environ.get("SMTP_FROM", "").strip()
    smtp_tls = os.environ.get("SMTP_TLS", "true").strip().lower() in ("true", "1", "yes")
    return smtp_host, smtp_port, smtp_user, smtp_password, smtp_from, smtp_tls


def _sanitize_filename(filename: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("-", filename or "").lstrip(".-")
    return cleaned or "report.pdf"


def send_email_with_attachment(
    recipients: list[str],
    subject: str,
    body: str,
    attachment_bytes: bytes,
    attachment_filename: str,
    content_type: str = "application/pdf",
) -> bool:
    if not is_smtp_configured():
        raise RuntimeError("SMTP is not configured (set SMTP_HOST and SMTP_FROM).")

    cleaned_recipients: list[str] = []
    seen: set[str] = set()
    for raw in recipients:
        if not isinstance(raw, str) or "\r" in raw or "\n" in raw or "\x00" in raw:
            raise ValueError("Invalid recipient email.")
        addr = raw.strip()
        if not addr:
            continue
        if len(addr) > 254 or not _EMAIL_RE.match(addr):
            raise ValueError(f"Invalid recipient email: {addr}")
        lower = addr.lower()
        if lower not in seen:
            seen.add(lower)
            cleaned_recipients.append(addr)

    if not cleaned_recipients:
        raise ValueError("At least one recipient email is required.")
    if len(cleaned_recipients) > _MAX_RECIPIENTS:
        raise ValueError(f"At most {_MAX_RECIPIENTS} recipients are allowed.")

    smtp_host, smtp_port, smtp_user, smtp_password, smtp_from, smtp_tls = _smtp_settings()
    safe_from = _HEADER_CTRL_RE.sub("", smtp_from).strip()
    safe_subject = _HEADER_CTRL_RE.sub(" ", subject or "").strip()
    safe_filename = _sanitize_filename(attachment_filename)

    subtype = "pdf"
    if "/" in (content_type or ""):
        parsed = content_type.split("/", 1)[1].split(";", 1)[0].strip().lower()
        if parsed and _SAFE_FILENAME_RE.search(parsed) is None:
            subtype = parsed

    msg = MIMEMultipart("mixed")
    msg["From"] = safe_from
    msg["To"] = ", ".join(cleaned_recipients)
    msg["Subject"] = safe_subject
    msg.attach(MIMEText(body or "", "plain", "utf-8"))

    attachment = MIMEApplication(attachment_bytes, _subtype=subtype)
    attachment["Content-Disposition"] = f'attachment; filename="{safe_filename}"'
    msg.attach(attachment)

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15, context=_tls_context()) as server:
            if smtp_user and smtp_password:
                server.login(smtp_user, smtp_password)
            server.send_message(msg, from_addr=safe_from, to_addrs=cleaned_recipients)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            if smtp_tls:
                server.starttls(context=_tls_context())
            if smtp_user and smtp_password:
                server.login(smtp_user, smtp_password)
            server.send_message(msg, from_addr=safe_from, to_addrs=cleaned_recipients)

    logger.info("Scheduled email sent to %d recipient(s) with attachment %s", len(cleaned_recipients), safe_filename)
    return True


def _tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=os.getenv("SMTP_CA_FILE") or None)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def send_password_reset_email(to_email: str, reset_url: str) -> bool:
    """Send a password reset link to user's registered email using standard library smtplib."""
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    if not smtp_host:
        logger.warning(
            "SMTP_HOST is not configured; password reset email skipped",
        )
        return False

    smtp_port_raw = os.environ.get("SMTP_PORT", "587").strip()
    try:
        smtp_port = int(smtp_port_raw)
    except ValueError:
        smtp_port = 587

    smtp_user = os.environ.get("SMTP_USER", "").strip() or None
    smtp_password = os.environ.get("SMTP_PASSWORD", "").strip() or None
    smtp_from = os.environ.get("SMTP_FROM", "").strip()
    if not smtp_from:
        smtp_from = smtp_user if (smtp_user and "@" in smtp_user) else "noreply@snoomp.local"

    smtp_tls = os.environ.get("SMTP_TLS", "true").strip().lower() in ("true", "1", "yes")

    msg = EmailMessage()
    msg["Subject"] = "Snoomp: Reset Password"
    msg["From"] = smtp_from
    msg["To"] = to_email

    text_body = (
        "We received a request to reset your Snoomp password.\n\n"
        f"Open this link to choose a new password:\n{reset_url}\n\n"
        "This link expires in 1 hour.\n"
        "If you did not request a password reset, ignore this email.\n"
    )

    safe_url = html.escape(reset_url, quote=True)
    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Reset your password</title>
</head>
<body style="margin: 0; padding: 24px; background-color: #08101d; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #e2e8f0;">
  <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" style="max-width: 500px; background: #101a2b; border: 1px solid #263552; border-radius: 8px; padding: 32px;" border="0" cellspacing="0" cellpadding="0">
          <tr>
            <td>
              <h2 style="margin: 0 0 16px 0; font-size: 20px; font-weight: 700; color: #ffffff;">Snoomp</h2>
              <p style="margin: 0 0 20px 0; font-size: 14px; line-height: 1.6; color: #a0a9bd;">
                We received a request to reset your password. Select the button below to choose a new one.
              </p>
              <div style="margin: 24px 0;">
                <a href="{safe_url}" target="_blank" rel="noopener noreferrer" style="background-color: #2563eb; color: #ffffff; text-decoration: none; padding: 12px 24px; border-radius: 8px; font-weight: 600; font-size: 14px; display: inline-block;">
                  Reset Password
                </a>
              </div>
              <p style="margin: 0 0 16px 0; font-size: 12px; line-height: 1.5; color: #a0a9bd;">
                Or copy this link into your browser:<br>
                <a href="{safe_url}" style="color: #7aa7ff; word-break: break-all;">{safe_url}</a>
              </p>
              <hr style="border: none; border-top: 1px solid rgba(255,255,255,0.08); margin: 20px 0;">
              <p style="margin: 0; font-size: 12px; line-height: 1.4; color: #a0a9bd;">
                This link expires in 1 hour. If you did not request a reset, ignore this email.
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10, context=_tls_context()) as server:
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                if smtp_tls:
                    server.starttls(context=_tls_context())
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg)

        logger.info("Password reset email successfully sent to %s", to_email)
        return True
    except Exception as e:
        logger.error("Failed to send password reset email to %s: %s", to_email, e)
        return False
