"""Free lookups SARA uses to answer questions: the weather (Open-Meteo) and facts (Wikipedia).
No keys and nothing to sign up for. Only the place or the topic is sent, never the name of anyone
in the household. Answers are cached for a while, so asking twice costs nothing."""

import threading
import time
from typing import Any, Optional

import httpx

USER_AGENT = "SARA-home/0.1 (self-hosted home assistant)"
TIMEOUT = 4.0
transport: Optional[httpx.BaseTransport] = None  # tests put an httpx.MockTransport here


class Unavailable(Exception):
    """The service didn't answer in time, or answered with an error."""


def get_json(url: str, params: Optional[dict] = None) -> Any:
    try:
        with httpx.Client(transport=transport, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT},
                          follow_redirects=True) as client:
            response = client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise Unavailable(type(exc).__name__) from exc
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        raise Unavailable(f"HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError as exc:
        raise Unavailable("not JSON") from exc


class Cache:
    """A small in-memory cache with an expiry for each entry."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self._items: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: Any) -> tuple[bool, Any]:
        with self._lock:
            item = self._items.get(key)
            if item is None or item[0] < time.monotonic():
                self._items.pop(key, None)
                return False, None
            return True, item[1]

    def put(self, key: Any, value: Any) -> Any:
        with self._lock:
            if len(self._items) > 500:
                self._items.clear()
            self._items[key] = (time.monotonic() + self.seconds, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_caches: list[Cache] = []


def cache(seconds: float) -> Cache:
    made = Cache(seconds)
    _caches.append(made)
    return made


def clear_caches() -> None:
    for each in _caches:
        each.clear()
