"""Email for restore defaults, through an SMTP account (Gmail with an app password). Each email
has a plain text part and an HTML part with SARA's logo inside it (nothing is loaded from the
internet). Tests replace `sender`."""

import html
import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Callable, Optional

from app.config import get_settings

log = logging.getLogger("sara.reset")

LOGO = Path(__file__).with_name("logo.png")
INK, AMBER, PAPER, MUTED, LINE = "#111816", "#ecae3b", "#ffffff", "#5f6b66", "#e6e9e7"


class MailError(Exception):
    pass


@dataclass
class Mail:
    subject: str
    text: str
    html: str


def ready() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.smtp_user and s.smtp_password)


def message(to: str, mail: Mail) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = f"SARA <{s.smtp_from or s.smtp_user}>"
    msg["To"] = to
    msg["Subject"] = mail.subject
    msg.set_content(mail.text)
    logo = make_msgid(domain="sara.home")
    msg.add_alternative(mail.html.replace("cid:logo", f"cid:{logo[1:-1]}"), subtype="html")
    if LOGO.exists():
        msg.get_payload()[1].add_related(LOGO.read_bytes(), "image", "png", cid=logo, filename="sara.png")
    return msg


def _smtp(msg: EmailMessage) -> None:
    s = get_settings()
    try:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ssl.create_default_context(), timeout=20) as smtp:
            smtp.login(s.smtp_user, "".join(s.smtp_password.split()))  # Google shows it as 4 groups
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Couldn't send the email ({type(exc).__name__})") from exc


sender: Callable[[EmailMessage], None] = _smtp


def send(to: str, mail: Mail) -> None:
    sender(message(to, mail))
    log.info("reset email sent: %s", mail.subject)  # never the body: it may hold a code


CLEARS = ("everyone's profiles and what SARA knows about them", "her memory of each person (and of people "
          "deleted before) and their voice recordings", "likes, dislikes, diet rules and other preferences",
          "the stock and the shopping list", "reminders", "chosen voice and models, and her mood")
KEEPS = ("the training archive (photos, bills and confirmed labels)", "what was said to SARA (without names)",
         "the AI's guesses and the AI-call log", "the product catalog and prices", "bills and spending")


def _list(items, mark: str, colour: str) -> str:
    rows = "".join(
        f'<tr><td valign="top" style="padding:3px 10px 3px 0;color:{colour};font-size:15px;line-height:20px;font-weight:bold;">{mark}</td>'
        f'<td style="padding:3px 0;color:{INK};font-size:14px;line-height:20px;">{html.escape(i)}</td></tr>'
        for i in items)
    return f'<table role="presentation" cellpadding="0" cellspacing="0" border="0">{rows}</table>'


def _page(preheader: str, title: str, body: str, footer: str) -> str:
    """The frame every email shares: a dark band with the logo, a white card, a quiet footer.
    Tables and inline styles only, so Gmail and phone mail apps show it the same."""
    font = "font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{html.escape(title)}</title></head>
<body style="margin:0;padding:0;background:#f3f5f4;{font}">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{html.escape(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f3f5f4;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="max-width:560px;background:{PAPER};border-radius:14px;overflow:hidden;border:1px solid {LINE};">
<tr><td style="background:{INK};padding:18px 24px;">
  <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
    <td valign="middle"><img src="cid:logo" width="44" height="44" alt="SARA"
        style="display:block;border:0;border-radius:10px;"></td>
    <td valign="middle" style="padding-left:12px;color:{AMBER};font-size:20px;font-weight:bold;
        letter-spacing:3px;{font}">SARA</td>
  </tr></table>
</td></tr>
<tr><td style="padding:28px 28px 8px;{font}">
  <h1 style="margin:0 0 14px;font-size:22px;line-height:28px;color:{INK};">{html.escape(title)}</h1>
  {body}
</td></tr>
<tr><td style="padding:18px 28px 26px;border-top:1px solid {LINE};color:{MUTED};font-size:12px;
    line-height:18px;{font}">{footer}</td></tr>
</table>
</td></tr></table>
</body></html>"""


def _what_happens() -> str:
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            f'style="margin:22px 0 10px;"><tr>'
            f'<td valign="top" width="50%" style="padding-right:10px;">'
            f'<div style="font-size:12px;font-weight:bold;letter-spacing:1px;color:#b3261e;margin-bottom:6px;">'
            f'THIS CLEARS</div>{_list(CLEARS, "&#10005;", "#b3261e")}</td>'
            f'<td valign="top" width="50%" style="padding-left:10px;">'
            f'<div style="font-size:12px;font-weight:bold;letter-spacing:1px;color:#2e7d32;margin-bottom:6px;">'
            f'THIS KEEPS</div>{_list(KEEPS, "&#10003;", "#2e7d32")}</td>'
            f'</tr></table>')


def code_email(code: str, minutes: float) -> Mail:
    lines = "\n".join(f"  - {c}" for c in CLEARS)
    kept = "\n".join(f"  - {k}" for k in KEEPS)
    text = (f"Someone asked SARA to restore defaults. Your code: {code}\n\n"
            f"It works for {minutes:.0f} minutes, together with the code sent to the other approver. "
            "Only give it to the person doing this if you agree.\n\n"
            f"This clears:\n{lines}\n\nIt keeps:\n{kept}\n\n"
            "If you didn't expect this, ignore this email: nothing happens without both codes.\n")
    body = (f'<p style="margin:0 0 18px;font-size:15px;line-height:22px;color:{INK};">Someone asked SARA to '
            f'restore defaults. Both approvers got a code; both are needed.</p>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td align="center" style="background:#fdf6e7;border:1px solid {AMBER};border-radius:12px;'
            f'padding:18px 12px;">'
            f'<div style="font-size:12px;letter-spacing:1px;color:{MUTED};margin-bottom:6px;">YOUR CODE</div>'
            f'<div style="font-family:Menlo,Consolas,monospace;font-size:34px;font-weight:bold;'
            f'letter-spacing:8px;color:{INK};">{html.escape(code)}</div>'
            f'<div style="font-size:13px;color:{MUTED};margin-top:6px;">works for {minutes:.0f} minutes</div>'
            f'</td></tr></table>'
            f'<p style="margin:18px 0 0;font-size:14px;line-height:21px;color:{INK};"><b>Only give it to the '
            f'person doing this if you agree.</b> A copy of what is cleared stays on the Jetson for a week.</p>'
            f'{_what_happens()}')
    footer = ("Didn't expect this? Ignore this email: nothing happens without both codes, and the "
              "request runs out by itself.")
    return Mail("SARA: code to restore defaults", text,
                _page(f"Your code works for {minutes:.0f} minutes. Only share it if you agree.",
                      "Code to restore defaults", body, footer))


DONE_COUNTS = (("people", "profiles"), ("remembered_people", "remembered people"), ("facts", "things she knew"),
               ("voice_recordings", "voice recordings"), ("preferences", "preferences"),
               ("stock_lots", "stock entries"), ("list_entries", "shopping list items"), ("reminders", "reminders"))


def done_email(when: str, cleared: Optional[dict] = None, backup_days: float = 7) -> Mail:
    counts = [(label, cleared[key]) for key, label in DONE_COUNTS if cleared and cleared.get(key)]
    summary = ", ".join(f"{n} {label}" for label, n in counts)
    text = (f"SARA was restored to defaults at {when}, with both codes.\n\n"
            + (f"Cleared: {summary}.\n\n" if summary else "")
            + f"A copy of what was cleared is kept on the Jetson for {backup_days:.0f} days, in case it was "
              "a mistake.\n")
    cells = "".join(
        f'<td align="center" style="padding:10px 6px;border:1px solid {LINE};border-radius:10px;">'
        f'<div style="font-size:22px;font-weight:bold;color:{INK};">{n}</div>'
        f'<div style="font-size:12px;color:{MUTED};">{html.escape(label)}</div></td>'
        f'<td width="8"></td>' for label, n in counts[:4])
    tiles = (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:6px 0 16px;">'
             f'<tr>{cells}</tr></table>') if counts else ""
    rest = (f'<p style="margin:0 0 14px;font-size:14px;color:{MUTED};">Also: '
            f'{html.escape(", ".join(f"{n} {label}" for label, n in counts[4:]))}.</p>') if len(counts) > 4 else ""
    body = (f'<p style="margin:0 0 16px;font-size:15px;line-height:22px;color:{INK};">SARA was restored to '
            f'defaults at <b>{html.escape(when)}</b>, approved with both codes. She starts fresh: nobody in '
            f'the household yet, an empty stock and shopping list.</p>{tiles}{rest}'
            f'<p style="margin:0 0 6px;font-size:14px;line-height:21px;color:{INK};">A copy of what was cleared '
            f'is kept on the Jetson for <b>{backup_days:.0f} days</b>, in case it was a mistake.</p>')
    footer = "The training archive, bills, spending and the product catalog were kept."
    return Mail("SARA was restored to defaults", text,
                _page(f"Restored at {when}. A copy is kept for {backup_days:.0f} days.",
                      "SARA was restored to defaults", body, footer))
