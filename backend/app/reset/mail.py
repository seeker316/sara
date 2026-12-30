"""Email for restore defaults, through an SMTP account (Gmail with an app password). Tests
replace `sender`."""

import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Callable, Optional

from app.config import get_settings

log = logging.getLogger("sara.reset")


class MailError(Exception):
    pass


def ready() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.smtp_user and s.smtp_password)


def _smtp(to: str, subject: str, body: str) -> None:
    s = get_settings()
    message = EmailMessage()
    message["From"] = s.smtp_from or s.smtp_user
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    try:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ssl.create_default_context(), timeout=20) as smtp:
            smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Couldn't send the email ({type(exc).__name__})") from exc


sender: Callable[[str, str, str], None] = _smtp


def send(to: str, subject: str, body: str) -> None:
    sender(to, subject, body)
    log.info("reset email sent: %s", subject)  # never the body: it may hold a code


CLEARS = ("everyone's profiles and what SARA knows about them", "her memory of each person (and of people "
          "deleted before) and their voice recordings", "likes, dislikes, diet rules and other preferences",
          "the stock and the shopping list", "chosen voice and models, and her mood")
KEEPS = ("the training archive (photos, bills and confirmed labels)", "what was said to SARA (without names)",
         "the AI's guesses and the AI-call log", "the product catalog and prices", "bills and spending")


def code_email(code: str, minutes: float, other: Optional[str] = None) -> tuple[str, str]:
    lines = "\n".join(f"  - {c}" for c in CLEARS)
    kept = "\n".join(f"  - {k}" for k in KEEPS)
    return ("SARA: code to restore defaults",
            f"Someone asked SARA to restore defaults. Your code: {code}\n\n"
            f"It works for {minutes:.0f} minutes, together with the code sent to the other approver. "
            "Only give it to the person doing this if you agree.\n\n"
            f"This clears:\n{lines}\n\nIt keeps:\n{kept}\n\n"
            "If you didn't expect this, ignore this email: nothing happens without both codes.\n")


def done_email(when: str) -> tuple[str, str]:
    return ("SARA was restored to defaults",
            f"SARA was restored to defaults at {when}, with both codes.\n\n"
            "A copy of what was cleared is kept on the Jetson for a week, in case it was a mistake.\n")
