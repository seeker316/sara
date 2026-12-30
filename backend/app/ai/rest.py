"""Models (and voices) that are resting because their quota is used up.

When a provider says "quota used up, retry in 14h29m", that model isn't tried again until then:
the registry hands out its `fallback` instead (app.ai.registry), or fails at once, so nobody waits
on calls that can't work. Kept in memory: a restart tries every model again.
"""

import re
import threading
import time
from typing import Optional

MAX_REST_SECONDS = 24 * 3600
_lock = threading.Lock()
_until: dict[str, float] = {}  # model id -> time.monotonic() when it may be tried again

_RETRY = re.compile(r"retry in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", re.I)
_RETRY_DELAY = re.compile(r"retryDelay['\"]?\s*:\s*['\"](\d+(?:\.\d+)?)s", re.I)


def retry_after(message: str) -> Optional[float]:
    """Seconds until a provider says to try again ("Please retry in 14h29m51.5s", retryDelay)."""
    found = _RETRY.search(message)
    if found and any(found.groups()):
        hours, minutes, seconds = (float(g) if g else 0.0 for g in found.groups())
        return hours * 3600 + minutes * 60 + seconds
    found = _RETRY_DELAY.search(message)
    return float(found.group(1)) if found else None


def rest(model_id: str, seconds: float) -> None:
    with _lock:
        _until[model_id] = time.monotonic() + min(max(seconds, 0), MAX_REST_SECONDS)


def resting(model_id: str) -> Optional[float]:
    """Seconds it still rests, or None when it may be tried."""
    with _lock:
        left = _until.get(model_id, 0) - time.monotonic()
        if left <= 0:
            _until.pop(model_id, None)
            return None
        return left


def wake(model_id: str) -> None:
    with _lock:
        _until.pop(model_id, None)


def clear() -> None:
    with _lock:
        _until.clear()


def duration(seconds: float) -> str:
    """'14h29m' or '3 min'."""
    hours, minutes = int(seconds // 3600), int(seconds % 3600 // 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{max(minutes, 1)} min"
