import asyncio
from email.message import EmailMessage
import logging
import smtplib
import ssl

from app.models import PlatformSettings
from app.services.security import decrypt_secret

logger = logging.getLogger(__name__)


def _send_smtp_sync(ps: PlatformSettings, to_email: str, subject: str, html_body: str, text_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = ps.smtp_from_email or ps.smtp_user
    msg["To"] = to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    smtp_pass = decrypt_secret(ps.smtp_password)
    port = int(ps.smtp_port or 587)
    if port == 465:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(ps.smtp_host, port, context=context, timeout=15) as server:
            if ps.smtp_user and smtp_pass:
                server.login(ps.smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(ps.smtp_host, port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            if ps.smtp_user and smtp_pass:
                server.login(ps.smtp_user, smtp_pass)
            server.send_message(msg)


async def send_otp_email(ps: PlatformSettings, to_email: str, name: str, otp_code: str, app_name: str) -> None:
    """Send a 6-digit verification OTP email using PlatformSettings SMTP config."""
    subject = f"{app_name} — Your Verification Code: {otp_code}"
    text_body = (
        f"Hi {name},\n\n"
        f"Your verification code for {app_name} is: {otp_code}\n\n"
        "This code expires in 15 minutes.\n"
    )
    html_body = f"""
    <div style="font-family:sans-serif;max-width:480px;margin:0 auto;padding:24px;border:1px solid #e5e7eb;border-radius:12px;">
      <h2 style="margin:0 0 12px;color:#111827;">Verify your email</h2>
      <p style="color:#4b5563;font-size:14px;">Hi {name}, use the 6-digit code below to activate your {app_name} account and start your free trial:</p>
      <div style="margin:20px 0;padding:16px;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:10px;text-align:center;font-size:28px;font-weight:800;letter-spacing:6px;color:#166534;">
        {otp_code}
      </div>
      <p style="color:#6b7280;font-size:12px;">This code expires in 15 minutes.</p>
    </div>
    """
    await asyncio.to_thread(_send_smtp_sync, ps, to_email, subject, html_body, text_body)
