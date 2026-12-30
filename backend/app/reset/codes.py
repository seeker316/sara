"""The two-person approval for a reset: a 6-digit code emailed to each approver; both are needed.

Kept in memory only (a restart voids a request), and only as HMAC hashes: codes are never
logged, stored or returned."""

import hashlib
import hmac
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from app.db.models import utcnow

MAX_TRIES = 5
MAX_STARTS_PER_HOUR = 3
_KEY = secrets.token_bytes(32)  # new every start of the backend; hashes mean nothing outside it
_lock = threading.Lock()


class NotSetUp(Exception):
    """No approvers configured (SARA_RESET_EMAILS) or no way to send email."""


class NotApprovers(Exception):
    """The emails given aren't the two approvers."""


class TooMany(Exception):
    """Too many requests (starts per hour)."""


class NoMatch(Exception):
    def __init__(self, tries_left: int):
        super().__init__("The codes don't match")
        self.tries_left = tries_left


class Gone(Exception):
    """No such request, or it expired, was used or failed too often."""


@dataclass
class Request:
    id: str
    hashes: tuple[bytes, bytes]
    expires_at: datetime
    tries: int = 0
    used: bool = False


@dataclass
class _State:
    request: Optional[Request] = None
    starts: list[datetime] = field(default_factory=list)


_state = _State()


def approvers(setting: Optional[str]) -> list[str]:
    """The configured approver emails (exactly two, different), or NotSetUp."""
    emails = sorted({e.strip().lower() for e in (setting or "").split(",") if e.strip()})
    if len(emails) != 2:
        raise NotSetUp("Restore defaults isn't set up: SARA_RESET_EMAILS needs two different emails")
    return emails


def _hash(code: str) -> bytes:
    return hmac.new(_KEY, code.strip().encode(), hashlib.sha256).digest()


def start(given: list[str], configured: list[str], minutes: float,
          now: Optional[datetime] = None) -> tuple[Request, dict[str, str]]:
    """A new request (any earlier one is void). Returns it and the code for each approver, to be
    emailed (and then forgotten by the caller)."""
    now = now or utcnow()
    if sorted({e.strip().lower() for e in given}) != configured or len(given) != 2:
        raise NotApprovers("These aren't the emails that can approve a reset")
    with _lock:
        _state.starts = [t for t in _state.starts if now - t < timedelta(hours=1)]
        if len(_state.starts) >= MAX_STARTS_PER_HOUR:
            raise TooMany("Too many reset requests; try again in an hour")
        _state.starts.append(now)
        codes = {email: f"{secrets.randbelow(10 ** 6):06d}" for email in configured}
        while len(set(codes.values())) < 2:
            codes[configured[1]] = f"{secrets.randbelow(10 ** 6):06d}"
        request = Request(id=uuid.uuid4().hex, hashes=tuple(_hash(c) for c in codes.values()),
                          expires_at=now + timedelta(minutes=minutes))
        _state.request = request
    return request, codes


def check(request_id: str, given: list[str], now: Optional[datetime] = None) -> None:
    """Both codes, in either order, or NoMatch / Gone. A request can be used once."""
    now = now or utcnow()
    with _lock:
        request = _state.request
        if request is None or not hmac.compare_digest(request.id.encode(), request_id.encode()) or request.used:
            raise Gone("No reset request waiting; send the codes again")
        if now >= request.expires_at:
            _state.request = None
            raise Gone("The codes have expired; send them again")
        hashes = [_hash(c) for c in given] if len(given) == 2 else []
        ok = len(hashes) == 2 and (
            (hmac.compare_digest(hashes[0], request.hashes[0]) and hmac.compare_digest(hashes[1], request.hashes[1]))
            or (hmac.compare_digest(hashes[0], request.hashes[1]) and hmac.compare_digest(hashes[1], request.hashes[0])))
        if not ok:
            request.tries += 1
            if request.tries >= MAX_TRIES:
                _state.request = None
                raise Gone("Too many wrong codes; send them again")
            raise NoMatch(MAX_TRIES - request.tries)
        request.used = True
        _state.request = None


def clear_request() -> None:
    """Drop the request waiting (its emails couldn't be sent)."""
    with _lock:
        _state.request = None


def clear() -> None:
    """Forget everything (tests)."""
    with _lock:
        _state.request = None
        _state.starts.clear()
