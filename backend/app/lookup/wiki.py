"""Facts from Wikipedia (free, no key): the best page for a topic and the start of its summary."""

import re
from typing import Optional
from urllib.parse import quote

from app.lookup import cache, get_json

SEARCH = "https://en.wikipedia.org/w/rest.php/v1/search/page"
SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/{key}"
MAX_CHARS = 450

_found = cache(24 * 3600)


def _first_sentences(text: str, count: int = 2) -> str:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", " ".join(text.split()))
    kept = " ".join(parts[:count])
    return kept if len(kept) <= MAX_CHARS else kept[:MAX_CHARS].rsplit(" ", 1)[0] + "..."


def summary(topic: str) -> Optional[tuple[str, str]]:
    """(page title, the first sentences of its summary), or None when nothing fits. Unavailable
    when Wikipedia doesn't answer."""
    key = " ".join(topic.lower().split())
    if not key:
        return None
    hit, value = _found.get(key)
    if hit:
        return value
    pages = (get_json(SEARCH, {"q": topic, "limit": 1}) or {}).get("pages") or []
    if not pages:
        return _found.put(key, None)
    page = get_json(SUMMARY.format(key=quote(pages[0]["key"], safe=""))) or {}
    text = page.get("extract") or ""
    if not text or page.get("type") == "disambiguation":
        return _found.put(key, None)
    return _found.put(key, (page.get("title") or pages[0].get("title") or topic, _first_sentences(text)))
