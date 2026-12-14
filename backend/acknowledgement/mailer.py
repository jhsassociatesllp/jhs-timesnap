# backend/acknowledgement/mailer.py
"""
Acknowledgement request mail, sent through Microsoft Graph with its OWN app registration:
  TENANT_AP, CLIENT_AP, CLIENT_SECRET_AP   the Azure app (needs the Mail.Send application permission)
  SENDER_AP                                the mailbox the mail is sent from

The token is fetched here on purpose: backend/buddy_referral/notify.py caches ONE Graph token for a different
app registration, so sharing it would send with the wrong app's token.
"""
import html
import logging
import os
from urllib.parse import quote

import requests

from backend.hr_policy_quiz.mailer import HTML_OPEN, button_html, header_html

log = logging.getLogger("acknowledgement.mailer")


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def build_html(item: str, url: str) -> str:
    u, it = html.escape(url, quote=True), html.escape(item)
    if item == "ID Card Form":
        title, button = item, "Fill the ID card form"
        ask = "Please fill in your details and upload your passport size photo so that your ID card can be made."
    else:
        title, button = f"{item} Acknowledgement", "Submit acknowledgement"
        ask = f"Please confirm whether you have received your <strong>{it}</strong> and, if you have, the date you received it."
    return f"""{HTML_OPEN}
<body bgcolor="#f3f4f8" style="margin:0;padding:0;background:#f3f4f8;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f4f8;padding:24px 0;">
 <tr><td align="center">
  <table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;border-radius:12px;overflow:hidden;font-family:Segoe UI,Arial,sans-serif;color:#2c3e50;">
   {header_html(title)}
   <tr><td style="padding:26px 28px 26px 28px;font-size:15px;line-height:1.6;">
     <p style="margin:0 0 14px 0;">Hello,</p>
     <p style="margin:0 0 18px 0;">{ask}</p>
     <p style="margin:0 0 18px 0;font-size:13px;color:#6b7280;">This link is personal to you. When you open it, a one-time code is mailed to this address.</p>
     <div style="margin:0 0 22px 0;">{button_html(url, button)}</div>
     <p style="margin:0 0 18px 0;font-size:13px;color:#6b7280;">If the button does not open, copy this link into your browser:<br><a href="{u}" style="color:#667eea;word-break:break-all;">{u}</a></p>
     <p style="margin:0;font-size:14px;">Regards,<br>HR Team, JHS Associates</p>
   </td></tr>
  </table>
 </td></tr>
</table>
</body></html>"""


def send(recipient: str, item: str, url: str) -> str:
    """The mail with the person's link. -> "" when accepted, otherwise a message saying why not. Never raises."""
    subject = item if item == "ID Card Form" else f"{item} Acknowledgement"
    return _graph_mail(recipient, f"{subject} — JHS Associates", build_html(item, url))


def send_code(recipient: str, item: str, code: str, minutes: int) -> str:
    """The one-time code that opens the link. Same return value as send()."""
    body = f"""{HTML_OPEN}
<body style="margin:0;padding:24px;font-family:Segoe UI,Arial,sans-serif;color:#2c3e50;font-size:15px;line-height:1.6;">
 <p>Hello,</p>
 <p>Your one-time code for the <strong>{html.escape(item)}</strong> link is:</p>
 <p style="font-family:Consolas,monospace;font-size:28px;font-weight:700;letter-spacing:6px;margin:8px 0;">{html.escape(code)}</p>
 <p>It works for {minutes} minutes. Do not share it. If you did not ask for it, you can ignore this mail.</p>
 <p>Regards,<br>HR Team, JHS Associates</p>
</body></html>"""
    return _graph_mail(recipient, f"Your one-time code — {item}", body)


def _graph_mail(recipient: str, subject: str, body: str) -> str:
    tenant, client_id = _env("TENANT_AP"), _env("CLIENT_AP")
    secret, sender = _env("CLIENT_SECRET_AP"), _env("SENDER_AP")
    if not (tenant and client_id and secret and sender):
        return "Mail is not set up on the server (TENANT_AP, CLIENT_AP, CLIENT_SECRET_AP, SENDER_AP)."
    try:
        token = requests.post(
            f"https://login.microsoftonline.com/{quote(tenant, safe='')}/oauth2/v2.0/token",
            data={"client_id": client_id, "client_secret": secret,
                  "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"},
            timeout=15,
        )
        if token.status_code >= 300:
            log.warning("Graph sign-in failed (%s)", token.status_code)
            return "Microsoft Graph sign-in failed. Check TENANT_AP, CLIENT_AP and CLIENT_SECRET_AP."
        resp = requests.post(
            f"https://graph.microsoft.com/v1.0/users/{quote(sender, safe='@')}/sendMail",
            json={"message": {"subject": subject,
                              "body": {"contentType": "HTML", "content": body},
                              "toRecipients": [{"emailAddress": {"address": recipient}}]},
                  "saveToSentItems": False if "one-time code" in subject else True},
            headers={"Authorization": f"Bearer {token.json()['access_token']}"},
            timeout=20,
        )
        if resp.status_code in (200, 202):
            return ""
        log.warning("Graph refused the mail (%s %s)", resp.status_code, resp.text[:200])
        return "Microsoft Graph refused the mail. Check the app has Mail.Send permission and SENDER_AP is a real mailbox."
    except Exception as exc:
        log.warning("acknowledgement mail failed: %s", str(exc)[:240])
        return "Could not reach Microsoft Graph. Try again."
