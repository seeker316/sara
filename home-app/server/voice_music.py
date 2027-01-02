"""Music by voice from Spotify: finds what was asked for. Off until it is switched on, on the Developer page.

Spotify's developer policy does not allow voice control, so this file is kept out of the public repository.
Without it, everything else works as before (see sara_api.py).
"""
import difflib
import re
import unicodedata
import urllib.parse

import around
from common import ApiError

KINDS = {"song": "track", "artist": "playlist", "album": "album", "playlist": "playlist"}
CLOSE = 0.72  # how alike two names must be, from 0 to 1
SMALL_WORDS = {"playlist", "song", "songs", "music", "the", "my", "ka", "ki", "ke", "by"}


def is_on():
    return bool(around.read_file("voice-music.json").get("on")) and bool(around.read_file("spotify.json").get("refresh"))


def report(_db=None, _body=None):
    return {"on": bool(around.read_file("voice-music.json").get("on")), "connected": bool(around.read_file("spotify.json").get("refresh"))}


def switch(_db, body):
    around.write_file("voice-music.json", {"on": body.get("on") is True})
    return report()


def plain(name):
    """'Séedhe Maut - Playlist (2024)' -> 'seedhe maut 2024'"""
    name = "".join(c for c in unicodedata.normalize("NFKD", str(name or "").lower()) if not unicodedata.combining(c) or ord(c) > 0x900)
    words = re.sub(r"[^\w\u0900-\u097f\u0a00-\u0a7f]+", " ", name).split()
    return " ".join([w for w in words if w not in SMALL_WORDS] or words)


def alike(wanted, name):
    """1 for the same name. A longer name with all the wanted words in it is nearly as good."""
    a, b = plain(wanted), plain(name)
    if not a or not b:
        return 0
    whole = difflib.SequenceMatcher(None, a, b).ratio()
    return max(whole, 0.85 if set(a.split()) <= set(b.split()) else 0)


def people(item):
    return [str(a.get("name") or "") for a in item.get("artists") or [] if a]


def found(item):
    kind = item["uri"].split(":")[1]
    by = ", ".join(people(item)[:3]) or str((item.get("owner") or {}).get("display_name") or "")
    return {"uri": item["uri"], "title": str(item.get("name") or ""), "by": by, "kind": "song" if kind == "track" else kind}


def usable(items):
    """Spotify leaves holes (null) in its lists."""
    return [i for i in items or [] if i and re.fullmatch(r"spotify:(track|album|playlist):\w{10,40}", str(i.get("uri")))]


def own_playlist(name, least):
    best, score = None, least
    for start in range(0, 200, 50):
        page = around.spotify("GET", "/me/playlists?limit=50&offset={}".format(start))
        for item in usable(page.get("items")):
            if alike(name, item.get("name")) > score:
                best, score = item, alike(name, item.get("name"))
        if not page.get("next"):
            break
    return best


def look_for(words, kinds):
    got = around.spotify("GET", "/search?" + urllib.parse.urlencode({"q": words, "type": ",".join(kinds), "limit": 10}))
    return {k: usable((got.get(k + "s") or {}).get("items")) for k in kinds}


def pick(name, artist, kind, mine):
    """The person's own playlists come first; after that, what is named most like it."""
    if kind in (None, "playlist") or mine:
        try:
            own = own_playlist(name, CLOSE if kind == "playlist" or mine else 0.9)
        except ApiError:
            own = None  # an older sign-in may not read them; the search still can
        if own:
            return own
        if mine:
            raise ApiError(404, "I couldn't find your playlist {}.".format(name))
    if kind:
        kinds = [KINDS[kind]]
    else:
        kinds = ["track", "album", "playlist"]
    results = look_for(name + (" " + artist if artist else ""), kinds)
    if kind is None and not artist:
        # only an artist's name: their songs together, not one song that happens to be called that
        singer = [i for k in ("track", "album") for i in results[k] if any(alike(name, p) >= 0.9 for p in people(i))]
        if len(singer) >= 3 and not any(plain(name) == plain(t["name"]) for t in results["track"][:3]):
            kind, kinds = "artist", ["playlist", "album"]
    rows = []
    for k in kinds:
        for place, item in enumerate(results.get(k) or []):
            score = alike(name, item.get("name"))
            if artist and k != "playlist":
                score = score * 0.6 + 0.4 * max([alike(artist, p) for p in people(item)] or [0])
            rows.append((score - place * 0.01, item))
    best = max(rows, key=lambda r: r[0], default=(0, None))
    if best[0] >= CLOSE - 0.1:
        return best[1]
    if kind == "artist":  # no playlist with that name: an album of theirs
        for item in results.get("album") or look_for(name, ["album"])["album"]:
            if any(alike(name, p) >= CLOSE for p in people(item)):
                return item
    raise ApiError(404, "I couldn't find {} on Spotify.".format(name))


def find(_db, body):
    name, artist, kind = (" ".join(str(body.get(k) or "").split())[:100] for k in ("name", "artist", "kind"))
    if not is_on():
        raise ApiError(403, "Music by voice is off. Switch it on, on the Developer page.")
    if not name:
        raise ApiError(400, "What should I play?")
    return found(pick(name, artist, kind if kind in KINDS else None, body.get("mine") is True))


ROUTES = [("GET", r"/music/voice", report), ("POST", r"/music/voice", switch), ("POST", r"/music/find", find)]
