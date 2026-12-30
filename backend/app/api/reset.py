"""Restore defaults (app.reset): clear the household but keep the collected data, once both
approvers have sent back the code each was emailed. On the screen only, never by voice."""

from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.config import get_settings
from app.db.models import utcnow
from app.db.session import get_session
from app.reset import clear, codes, mail

router = APIRouter(prefix="/reset", tags=["reset"])


class ResetInfo(BaseModel):
    ready: bool  # approvers and the email account are set up on the Jetson
    clears: list[str]
    keeps: list[str]
    code_minutes: float


class ResetStart(BaseModel):
    emails: list[str] = Field(min_length=2, max_length=2, description="Both approvers' emails")


class ResetStarted(BaseModel):
    request_id: str
    expires_at: str


class ResetConfirm(BaseModel):
    codes: list[str] = Field(min_length=2, max_length=2, description="The code each approver got, in any order")


def _approvers() -> list[str]:
    if not mail.ready():
        raise HTTPException(503, "Restore defaults isn't set up: the email account (SARA_SMTP_*) is missing")
    try:
        return codes.approvers(get_settings().reset_emails)
    except codes.NotSetUp as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("", response_model=ResetInfo)
def reset_info():
    """What restore defaults clears and keeps, and whether it's set up. The approvers' emails are
    never shown."""
    try:
        _approvers()
        ready = True
    except HTTPException:
        ready = False
    return ResetInfo(ready=ready, clears=list(mail.CLEARS), keeps=list(mail.KEEPS),
                     code_minutes=get_settings().reset_code_minutes)


@router.post("/start", response_model=ResetStarted, status_code=202)
async def start_reset(body: ResetStart):
    """Email a code to each of the two approvers (the emails given must be exactly them). Both
    codes, sent to /reset/{request_id}/confirm within the time, restore defaults."""
    configured = _approvers()
    clear.prune_backups()
    try:
        request, sent = codes.start(body.emails, configured, get_settings().reset_code_minutes)
    except codes.NotApprovers as exc:
        raise HTTPException(403, str(exc)) from exc
    except codes.TooMany as exc:
        raise HTTPException(429, str(exc)) from exc
    try:
        for email, code in sent.items():
            subject, text = mail.code_email(code, get_settings().reset_code_minutes)
            await run_in_threadpool(mail.send, email, subject, text)
    except mail.MailError as exc:
        codes.clear_request()
        raise HTTPException(503, str(exc)) from exc
    finally:
        sent.clear()
    return ResetStarted(request_id=request.id,
                        expires_at=request.expires_at.astimezone(timezone.utc).isoformat())


@router.post("/{request_id}/confirm")
async def confirm_reset(request_id: str, body: ResetConfirm, session: Session = Depends(get_session)) -> dict:
    """Both codes: everything listed under `clears` goes (a copy is kept on the Jetson for
    SARA_RESET_BACKUP_DAYS). Returns what was cleared."""
    configured = _approvers()
    try:
        codes.check(request_id, body.codes)
    except codes.NoMatch as exc:
        raise HTTPException(403, f"The codes don't match ({exc.tries_left} tries left)") from exc
    except codes.Gone as exc:
        raise HTTPException(410, str(exc)) from exc
    cleared = await run_in_threadpool(clear.restore_defaults, session)
    when = utcnow().astimezone().strftime("%d %b %Y, %H:%M")
    for email in configured:
        try:
            subject, text = mail.done_email(when)
            await run_in_threadpool(mail.send, email, subject, text)
        except mail.MailError:
            pass  # it's done; the log says so
    return cleared
