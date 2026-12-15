# backend/acknowledgement/mailer.py
"""
Acknowledgement request mail, sent through Microsoft Graph with its OWN app registration:
  TENANT_AP, CLIENT_AP, CLIENT_SECRET_AP   the Azure app (needs the Mail.Send application permission)
  SENDER_AP                                the mailbox the mail is sent from

The token is fetched here on purpose: backend/buddy_referral/notify.py caches ONE Graph token for a different
app registration, so sharing it would send with the wrong app's token.
"""
import base64
import html
import logging
import os
from urllib.parse import quote

import requests

from backend.hr_policy_quiz.mailer import FONT, HTML_OPEN

log = logging.getLogger("acknowledgement.mailer")


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


# item -> (colour, soft colour, title, what is asked, button label, last step)
LOOK = {
    "ID Card": ("#4f46e5", "#eef2ff", "ID Card Acknowledgement",
                "Please confirm that your <strong>ID card</strong> has reached you.",
                "Confirm now", "Tick Yes or No and give the date you received it"),
    "Welcome Kit": ("#0f766e", "#ecfdf5", "Welcome Kit Acknowledgement",
                    "Please confirm that your <strong>welcome kit</strong> has reached you.",
                    "Confirm now", "Tick Yes or No and give the date you received it"),
    "ID Card Form": ("#7c3aed", "#f5f3ff", "ID Card Form",
                     "We need a few details and your passport size photo to make your <strong>ID card</strong>.",
                     "Fill the form", "Fill in your details and attach your photo"),
}


def _shell(colour: str, soft: str, title: str, preheader: str, rows: str) -> str:
    """The card every mail sits in. Tables and bgcolor only, so Outlook desktop draws it too."""
    return f"""{HTML_OPEN}
<body bgcolor="#eef0f7" style="margin:0;padding:0;background:#eef0f7;">
<div style="display:none;max-height:0;overflow:hidden;mso-hide:all;font-size:1px;color:#eef0f7;">{preheader}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#eef0f7"><tr><td align="center" style="padding:32px 12px;">
 <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="width:600px;max-width:100%;background:#ffffff;border-radius:16px;overflow:hidden;font-family:{FONT};color:#1f2937;">
  <tr><td bgcolor="{colour}" align="center" style="background-color:{colour};padding:34px 28px 30px 28px;font-family:{FONT};">
    <div style="font-size:12px;font-weight:700;letter-spacing:3px;color:#ffffff;">JHS ASSOCIATES</div>
    <div style="font-size:27px;line-height:34px;font-weight:700;color:#ffffff;padding-top:10px;">{html.escape(title)}</div>
  </td></tr>
  <tr><td bgcolor="#fbbf24" style="background-color:#fbbf24;font-size:1px;line-height:4px;height:4px;">&nbsp;</td></tr>
  {rows}
  <tr><td bgcolor="{soft}" align="center" style="background-color:{soft};padding:18px 28px;font-family:{FONT};font-size:13px;line-height:20px;color:#4b5563;">
    Warm regards,<br><strong style="color:{colour};">HR Team, JHS Associates</strong>
  </td></tr>
 </table>
</td></tr></table>
</body></html>"""


def _button(url: str, label: str, colour: str) -> str:
    """A centred button. Outlook desktop needs the VML version to get a filled, rounded shape."""
    u, text = html.escape(url, quote=True), html.escape(label)
    return (
        '<!--[if mso]>'
        f'<v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" xmlns:w="urn:schemas-microsoft-com:office:word" href="{u}" '
        f'style="height:50px;v-text-anchor:middle;width:260px;" arcsize="50%" stroke="f" fillcolor="{colour}">'
        f'<w:anchorlock/><center style="color:#ffffff;font-family:{FONT};font-size:16px;font-weight:bold;">{text}</center>'
        '</v:roundrect><![endif]-->'
        '<!--[if !mso]><!-->'
        f'<a href="{u}" target="_blank" style="display:inline-block;background-color:{colour};border-radius:30px;'
        f'padding:15px 56px;font-family:{FONT};font-size:16px;font-weight:bold;color:#ffffff;text-decoration:none;">{text}</a>'
        '<!--<![endif]-->'
    )


def build_html(item: str, url: str) -> str:
    colour, soft, title, ask, label, last = LOOK[item]
    steps = "".join(
        f'<tr><td width="38" valign="middle" style="padding:7px 0;"><table role="presentation" cellpadding="0" cellspacing="0" border="0">'
        f'<tr><td width="28" height="28" align="center" valign="middle" bgcolor="{colour}" style="background-color:{colour};border-radius:14px;'
        f'font-family:{FONT};font-size:13px;font-weight:700;color:#ffffff;">{n}</td></tr></table></td>'
        f'<td valign="middle" style="padding:7px 0;font-family:{FONT};font-size:14px;line-height:20px;color:#374151;">{text}</td></tr>'
        for n, text in enumerate(("Click the button below", last), 1))
    rows = f"""<tr><td align="center" style="padding:30px 36px 6px 36px;font-family:{FONT};font-size:16px;line-height:25px;">
    <div style="font-size:20px;font-weight:700;padding-bottom:8px;">Hello!</div>{ask}
  </td></tr>
  <tr><td style="padding:20px 36px 4px 36px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{soft}" style="background-color:{soft};border-radius:12px;">
     <tr><td style="padding:12px 20px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{steps}</table></td></tr>
    </table>
  </td></tr>
  <tr><td align="center" style="padding:24px 36px 10px 36px;">{_button(url, label, colour)}</td></tr>
  <tr><td align="center" style="padding:4px 36px 26px 36px;font-family:{FONT};font-size:12px;line-height:18px;color:#9ca3af;">
    This link is personal to you. Please do not forward this mail.
  </td></tr>"""
    return _shell(colour, soft, title, html.escape(title) + " — it takes a minute", rows)


def send(recipient: str, item: str, url: str) -> str:
    """The mail with the person's link. -> "" when accepted, otherwise a message saying why not. Never raises."""
    return _graph_mail(recipient, f"{LOOK[item][2]} — JHS Associates", build_html(item, url))


def build_card_html(name: str) -> str:
    colour, soft, title = "#7c3aed", "#f5f3ff", "Your ID Card"
    rows = f"""<tr><td align="center" style="padding:30px 36px 8px 36px;font-family:{FONT};font-size:16px;line-height:25px;">
    <div style="font-size:20px;font-weight:700;padding-bottom:8px;">Hello {html.escape(name or "")}!</div>
    Your <strong>virtual ID card</strong> has been created. You will find it attached to this mail as a PDF.
  </td></tr>
  <tr><td align="center" style="padding:14px 36px 28px 36px;font-family:{FONT};font-size:15px;line-height:24px;color:#374151;">
    Please contact HR for your ID card.
  </td></tr>"""
    return _shell(colour, soft, title, "Your virtual ID card has been created", rows)


def send_card(recipient: str, name: str, pdf: bytes, filename: str) -> str:
    """The mail telling the employee their virtual ID card is ready, with the card PDF attached.
    -> "" when accepted, otherwise a message saying why not. Never raises."""
    return _graph_mail(recipient, "Your virtual ID card — JHS Associates", build_card_html(name),
                       [(filename, "application/pdf", pdf)])


def _graph_mail(recipient: str, subject: str, body: str, attachments: tuple = ()) -> str:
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
                              "toRecipients": [{"emailAddress": {"address": recipient}}],
                              **({"attachments": [{"@odata.type": "#microsoft.graph.fileAttachment", "name": n, "contentType": t,
                                                   "contentBytes": base64.b64encode(data).decode()} for n, t, data in attachments]}
                                 if attachments else {})},
                  "saveToSentItems": True},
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
