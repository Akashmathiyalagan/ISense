"""
ISense Branded Email OTP & Transactional Email Templates.

Produces clean, responsive, table-safe HTML and plain-text multipart emails
for registration verification, login verification, and password-reset flows.
"""

from __future__ import annotations

import html
import re
from typing import Optional, Tuple


_PURPOSE_COPY = {
    "EMAIL_VERIFICATION": {
        "subject": "Your ISense verification code",
        "heading": "Your ISense verification code",
        "instruction": "Enter this code to verify your email address and continue.",
    },
    "LOGIN_VERIFICATION": {
        "subject": "Your ISense login verification code",
        "heading": "Your ISense login verification code",
        "instruction": "Enter this code to verify your email address and sign in to your account.",
    },
    "PASSWORD_RESET": {
        "subject": "Your ISense password reset code",
        "heading": "Your ISense password reset code",
        "instruction": "Enter this code to verify your email address and reset your password.",
    },
}


def build_otp_email_content(
    otp: str,
    purpose: str = "EMAIL_VERIFICATION",
    expiry_minutes: int = 10,
    recipient_name: Optional[str] = None,
) -> Tuple[str, str, str]:
    """
    Return (subject, plain_text_body, html_body) for a 6-digit ISense OTP email.
    Keeps the OTP unambiguous, omits unrelated numbers near the code, and avoids URLs/tracking.
    """
    clean_otp = re.sub(r"\s+", "", str(otp or ""))
    copy = _PURPOSE_COPY.get(purpose, _PURPOSE_COPY["EMAIL_VERIFICATION"])
    subject = copy["subject"]
    heading = copy["heading"]
    instruction = copy["instruction"]
    expiry_mins = max(1, int(expiry_minutes))
    greeting_line = f"Hello {recipient_name.strip()},\n\n" if (recipient_name and recipient_name.strip()) else ""
    greeting_html = (
        f'<p style="margin:0 0 12px 0;font-size:15px;line-height:22px;color:#374151;">Hello {html.escape(recipient_name.strip())},</p>'
        if (recipient_name and recipient_name.strip())
        else ""
    )

    plain_text = (
        f"{greeting_line}"
        f"{heading}: {clean_otp}\n\n"
        f"{instruction}\n"
        f"This code expires in {expiry_mins} minutes.\n\n"
        "If you did not request this code, you can safely ignore this email.\n"
        "Do not share this code with anyone.\n\n"
        "ISense — BIS Certification Assistance Platform"
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(subject)}</title>
</head>
<body style="margin:0;padding:0;background-color:#ffffff;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111827;-webkit-font-smoothing:antialiased;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#ffffff;">
    <tr>
      <td align="center" style="padding:36px 16px;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:500px;background-color:#ffffff;">
          <!-- ISense Brand Header -->
          <tr>
            <td style="padding:0 0 28px 0;">
              <table role="presentation" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td style="width:36px;height:36px;background-color:#1d4ed8;border-radius:8px;text-align:center;vertical-align:middle;color:#ffffff;font-size:15px;font-weight:700;letter-spacing:0.5px;">
                    IS
                  </td>
                  <td style="padding-left:10px;font-size:20px;font-weight:700;color:#111827;letter-spacing:-0.2px;vertical-align:middle;">
                    ISense
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Heading -->
          <tr>
            <td style="padding:0 0 12px 0;">
              <h1 style="margin:0;font-size:24px;line-height:32px;font-weight:700;color:#111827;letter-spacing:-0.3px;">
                {html.escape(heading)}
              </h1>
            </td>
          </tr>

          <!-- Greeting & Explanation -->
          <tr>
            <td style="padding:0 0 22px 0;">
              {greeting_html}
              <p style="margin:0;font-size:15px;line-height:23px;color:#4b5563;">
                {html.escape(instruction)}
              </p>
            </td>
          </tr>

          <!-- Subtle Neutral OTP Container -->
          <tr>
            <td style="padding:0 0 22px 0;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f4f5f7;border-radius:10px;">
                <tr>
                  <td align="center" style="padding:26px 16px;">
                    <span style="font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace,sans-serif;font-size:36px;line-height:42px;font-weight:700;letter-spacing:8px;color:#111827;display:inline-block;">
                      {html.escape(clean_otp)}
                    </span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Expiry & Security Warning -->
          <tr>
            <td style="padding:0 0 28px 0;">
              <p style="margin:0 0 10px 0;font-size:14px;line-height:21px;color:#374151;">
                This code expires in <strong>{expiry_mins} minutes</strong>.
              </p>
              <p style="margin:0;font-size:13px;line-height:20px;color:#6b7280;">
                If you did not request this code, you can safely ignore this email. Do not share this verification code with anyone.
              </p>
            </td>
          </tr>

          <!-- Simple Footer -->
          <tr>
            <td style="padding:20px 0 0 0;border-top:1px solid #e5e7eb;">
              <p style="margin:0;font-size:12px;line-height:18px;color:#9ca3af;">
                ISense &mdash; BIS Certification Assistance Platform
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, plain_text, html_body


def build_workflow_notification_email(
    *,
    title: str,
    message: str,
    action_url: Optional[str] = None,
    priority: str = "important",
    application_id: Optional[str] = None,
    recipient_name: Optional[str] = None,
) -> Tuple[str, str, str]:
    """
    Return (subject, plain_text_body, html_body) for a transactional ISense workflow notification email.
    Never embeds raw secrets, OTPs, or uploaded document contents.
    """
    clean_title = " ".join(str(title or "ISense Notification").split())[:140]
    clean_message = " ".join(str(message or "").split())[:600]
    priority_label = {
        "critical": "CRITICAL ALERT",
        "important": "IMPORTANT UPDATE",
        "routine": "NOTIFICATION",
    }.get((priority or "important").lower(), "IMPORTANT UPDATE")
    badge_bg = {
        "critical": "#FEE2E2",
        "important": "#DBEAFE",
        "routine": "#F1F5F9",
    }.get((priority or "important").lower(), "#DBEAFE")
    badge_fg = {
        "critical": "#991B1B",
        "important": "#1E40AF",
        "routine": "#334155",
    }.get((priority or "important").lower(), "#1E40AF")

    subject = f"[ISense] {clean_title}"
    greeting = f"Hello {recipient_name.strip()}," if recipient_name and recipient_name.strip() else "Hello,"
    app_line = f"\nApplication Reference: {application_id}" if application_id else ""
    link_line = f"\nOpen in ISense: {action_url}" if action_url else ""

    plain_text = (
        f"{greeting}\n\n"
        f"[{priority_label}] {clean_title}\n\n"
        f"{clean_message}{app_line}{link_line}\n\n"
        "You can manage your notification preferences anytime in ISense Settings.\n"
        "— ISense Compliance Platform"
    )

    esc_greeting = html.escape(greeting)
    esc_title = html.escape(clean_title)
    esc_message = html.escape(clean_message)
    esc_badge = html.escape(priority_label)
    esc_app = html.escape(application_id) if application_id else ""
    esc_url = html.escape(action_url, quote=True) if action_url else ""

    app_block = (
        f'<p style="margin:12px 0 0;font-size:12px;color:#475569;"><strong>Application Reference:</strong> {esc_app}</p>'
        if esc_app
        else ""
    )
    cta_block = (
        f'<div style="margin:24px 0 8px;">'
        f'<a href="{esc_url}" style="display:inline-block;background:#0F172A;color:#FFFFFF;text-decoration:none;'
        f'padding:11px 20px;border-radius:8px;font-size:14px;font-weight:600;">View in ISense</a>'
        f'</div>'
        if esc_url
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc_title}</title>
</head>
<body style="margin:0;padding:0;background-color:#F8FAFC;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0F172A;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F8FAFC;padding:28px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background-color:#FFFFFF;border:1px solid #E2E8F0;border-radius:12px;overflow:hidden;">
          <tr>
            <td style="padding:24px 28px 16px;border-bottom:1px solid #F1F5F9;">
              <div style="font-size:18px;font-weight:700;color:#0F172A;letter-spacing:-0.02em;">ISense</div>
              <div style="font-size:12px;color:#64748B;margin-top:2px;">BIS Certification Compliance Platform</div>
            </td>
          </tr>
          <tr>
            <td style="padding:24px 28px;">
              <span style="display:inline-block;background-color:{badge_bg};color:{badge_fg};font-size:11px;font-weight:700;padding:4px 10px;border-radius:999px;letter-spacing:0.04em;">{esc_badge}</span>
              <h1 style="margin:14px 0 10px;font-size:20px;line-height:1.3;color:#0F172A;">{esc_title}</h1>
              <p style="margin:0 0 12px;font-size:14px;line-height:1.5;color:#334155;">{esc_greeting}</p>
              <p style="margin:0;font-size:14px;line-height:1.6;color:#1E293B;">{esc_message}</p>
              {app_block}
              {cta_block}
            </td>
          </tr>
          <tr>
            <td style="padding:16px 28px;background-color:#F8FAFC;border-top:1px solid #E2E8F0;font-size:12px;color:#64748B;">
              You are receiving this notification based on your ISense account settings. Essential security alerts remain active.
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, plain_text, html_body
