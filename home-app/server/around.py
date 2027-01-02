"""What the sleep screen shows besides the inventory: weather, the next events and the music.

Each part is off until it is set up:
  weather   the town typed on the screen's Developer page; its rough position goes to open-meteo.com
  events    SARA_CALENDAR_URL, a calendar's private iCal address (read only)
  music     a phone scans the code on the Music page and signs in to Spotify (spotify.html)
"""
import base64
import calendar
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from common import ApiError

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

FOLDER = os.path.dirname(os.path.abspath(os.environ.get("SARA_DB", "sara.db")))
WEATHER = os.environ.get("SARA_WEATHER_URL", "https://api.open-meteo.com/v1/forecast")
TOWNS = os.environ.get("SARA_TOWNS_URL", "https://geocoding-api.open-meteo.com/v1/search")
CALENDAR = os.environ.get("SARA_CALENDAR_URL", "").replace("webcal://", "https://")
SPOTIFY = os.environ.get("SARA_SPOTIFY_URL", "https://api.spotify.com/v1")
SPOTIFY_LOGIN = os.environ.get("SARA_SPOTIFY_LOGIN_URL", "https://accounts.spotify.com/api/token")
LYRICS = os.environ.get("SARA_LYRICS_URL", "https://lrclib.net/api")
DAYS = 14  # how far ahead events are shown
lock = threading.Lock()
kept = {}  # name -> (until when, value)


def fetch(url, data=None, headers=None, method=None, limit=3000000, timeout=8):
    request = urllib.request.Request(url, data, dict({"User-Agent": "SARA-home/1.0"}, **(headers or {})), method=method)
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.status, reply.read(limit)


def keep(name, seconds, work, again=120):
    """The value found last, or a new one when that is too old. If that fails, the old one for a while longer."""
    with lock:
        until, value = kept.get(name, (0, None))
        if time.time() < until:
            return value
        kept[name] = time.time() + 20, value  # others get the old one meanwhile
    try:
        value, wait = work(), seconds
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as e:
        sys.stderr.write("{}: {}\n".format(name, type(e).__name__))  # never the address: a calendar's is secret
        wait = again
    with lock:
        kept[name] = time.time() + wait, value
    return value


def read_file(name):
    try:
        with open(os.path.join(FOLDER, name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_file(name, value):
    path = os.path.join(FOLDER, name)
    with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(value, f)
    os.replace(path + ".new", path)


# ---- weather ----
SKY = [((0, 1), "Clear", "sun"), ((2,), "Partly cloudy", "cloud"), ((3,), "Cloudy", "cloud"), ((45, 48), "Fog", "cloud"),
       (range(51, 58), "Drizzle", "rain"), (range(61, 68), "Rain", "rain"), (range(71, 78), "Snow", "cloud"),
       (range(80, 83), "Showers", "rain"), (range(85, 87), "Snow", "cloud"), (range(95, 100), "Thunderstorm", "rain")]


def daylight(daily):
    """The hours of sunrise and sunset, such as [6.9, 18.1]. None where the sun does not rise or set today."""
    try:
        rise, down = (datetime.datetime.strptime(daily[name][0][:16], "%Y-%m-%dT%H:%M") for name in ("sunrise", "sunset"))
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    sun = [round(at.hour + at.minute / 60, 2) for at in (rise, down)]
    return sun if 2 < sun[0] and sun[0] + 4 < sun[1] < 22 else None


def weather():
    place = read_file("place.json")
    if not place:
        return None

    def ask():
        share_place(place)
        found = json.loads(fetch(WEATHER + "?" + urllib.parse.urlencode({
            "latitude": place["at"][0], "longitude": place["at"][1], "current": "temperature_2m,weather_code,is_day",
            "daily": "sunrise,sunset", "timezone": "auto", "forecast_days": 1}))[1].decode())
        now, sun = found["current"], daylight(found.get("daily") or {})
        words, picture = next(((w, p) for codes, w, p in SKY if now["weather_code"] in codes), ("", "cloud"))
        return {"temperature": round(now["temperature_2m"]), "words": words, "place": place["name"], "sun": sun,
                "picture": "moon" if picture == "sun" and not now["is_day"] else picture}
    return keep("weather", 900, ask)


tell_jetson = None  # with a backend: a function that gives it the town, for SARA's own answers about the weather


def share_place(place):
    """Returns whether the Jetson knows the town too. If not, weather() tries again later."""
    if tell_jetson and not place.get("told"):
        try:
            tell_jetson(place["name"])
        except ApiError:
            return False
        write_file("place.json", dict(place, told=True))
    return True


def share_place_again():
    """The Jetson was cleared, and the town with it."""
    place = read_file("place.json")
    if place:
        write_file("place.json", {k: v for k, v in place.items() if k != "told"})
        share_place(read_file("place.json"))


def set_place(_db, body):
    name = " ".join(str(body.get("name") or "").split())[:60]
    if len(name) < 2:
        raise ApiError(400, "Type the name of the town.")
    try:
        found = json.loads(fetch(TOWNS + "?" + urllib.parse.urlencode({"name": name, "count": 1}))[1].decode()).get("results")
    except (OSError, ValueError):
        raise ApiError(502, "Can't reach the weather service. Is the Pi online?")
    if not found:
        raise ApiError(404, "No town called {}. Check the spelling.".format(name))
    town = found[0]
    # A tenth of a degree, about 10 km: enough for the weather, and not where the house is.
    place = {"name": str(town["name"])[:40], "at": [round(town["latitude"], 1), round(town["longitude"], 1)]}
    write_file("place.json", place)
    with lock:
        kept.pop("weather", None)
    return dict({"name": town["name"], "region": town.get("admin1") or town.get("country") or ""},
                **({} if share_place(place) else {"later": True}))


# ---- events, from an iCal file ----
WEEK = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def when(value, params):
    """A local time without a zone, and whether it is a whole day."""
    if len(value) == 8:
        return datetime.datetime.strptime(value, "%Y%m%d"), True
    at = datetime.datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return at.replace(tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None), False
    zone = params.get("TZID", "").strip('"')
    if zone and ZoneInfo:
        try:
            return at.replace(tzinfo=ZoneInfo(zone)).astimezone().replace(tzinfo=None), False
        except (KeyError, ValueError, OSError):
            pass  # not a zone this computer knows: take it as local
    return at, False


def repeats(start, rule, first, last):
    """The days a repeating event falls on between first and last."""
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    kind, step = parts.get("FREQ"), max(1, int(parts.get("INTERVAL", 1)))
    count = int(parts["COUNT"]) if "COUNT" in parts else None
    if "UNTIL" in parts:
        last = min(last, when(parts["UNTIL"], {})[0] + (datetime.timedelta(days=1) if len(parts["UNTIL"]) == 8 else datetime.timedelta()))
    days = [d for d in parts.get("BYDAY", "").split(",") if d]
    months = [int(m) for m in parts.get("BYMONTH", "").split(",") if m]
    dates = [int(d) for d in parts.get("BYMONTHDAY", "").split(",") if d]

    def fits(day):
        gone = (day - start.date()).days
        if months and day.month not in months:
            return False
        if kind == "DAILY":
            return gone % step == 0 and (not days or WEEK[day.weekday()] in days)
        if kind == "WEEKLY":
            weeks = (gone + start.weekday()) // 7
            return weeks % step == 0 and WEEK[day.weekday()] in (days or [WEEK[start.weekday()]])
        if kind == "MONTHLY" and ((day.year - start.year) * 12 + day.month - start.month) % step:
            return False
        if kind == "YEARLY" and ((day.year - start.year) % step or not months and day.month != start.month):
            return False
        if kind not in ("MONTHLY", "YEARLY"):
            return False
        size = calendar.monthrange(day.year, day.month)[1]
        if days:
            for d in days:
                n, name = int(d[:-2] or 0), d[-2:]
                if name == WEEK[day.weekday()] and (n == 0 or n == (day.day - 1) // 7 + 1 or n == -((size - day.day) // 7 + 1)):
                    return True
            return False
        return day.day in [d if d > 0 else size + 1 + d for d in dates or [start.day]]
    day, seen = start.date(), 0
    if count is None and first.date() > day:
        day = first.date()  # no need to count from the beginning
    while day <= last.date():
        at = datetime.datetime.combine(day, start.time())
        if at > last:
            return
        if at == start or fits(day):
            seen += 1
            if count and seen > count:
                return
            if at >= first:
                yield at
        day += datetime.timedelta(days=1)


def read_calendar(text, now, days=DAYS, most=12):
    """last: only for what goes on for more than a day."""
    first, last = datetime.datetime.combine(now.date(), datetime.time()), now + datetime.timedelta(days=days)
    found, moved, event, depth = [], set(), None, 0
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        head, _, value = line.partition(":")
        name, *more = head.split(";")
        name, params = name.upper(), dict(p.split("=", 1) for p in more if "=" in p)
        if '"' in head and head.count('"') % 2:  # a colon inside quotes, only seen in names we don't use
            continue
        if name == "BEGIN":
            if value == "VEVENT":
                event, depth = {"skip": set()}, 0
            elif event is not None:
                depth += 1  # an alarm inside the event
        elif name == "END" and event is not None:
            if value != "VEVENT":
                depth -= 1
                continue
            if "start" in event and event.get("status") != "CANCELLED":
                found.append(event)
            if "moves" in event:
                moved.add((event.get("uid"), event["moves"]))
            event = None
        elif event is not None and depth == 0:
            if name == "SUMMARY":
                event["title"] = re.sub(r"\\([,;\\])", r"\1", value.replace("\\n", " ").replace("\\N", " ")).strip()[:80]
            elif name in ("DTSTART", "DTEND"):
                at = when(value, params)
                event["start" if name == "DTSTART" else "end"] = at[0]
                event["whole"] = at[1]
            elif name in ("UID", "STATUS", "RRULE"):
                event[name.lower()] = value
            elif name == "EXDATE":
                event["skip"].update(when(v, params)[0] for v in value.split(","))
            elif name == "RECURRENCE-ID":
                event["moves"] = when(value, params)[0]
    out = []
    for e in found:
        long = max(datetime.timedelta(0), e.get("end", e["start"]) - e["start"]) or datetime.timedelta(days=1 if e["whole"] else 0)
        if e.get("rrule"):
            try:
                starts = [s for s in repeats(e["start"], e["rrule"], first - long, last)
                          if s not in e["skip"] and (e.get("uid"), s) not in moved]
            except ValueError:
                starts = []  # a rule this doesn't understand
        else:
            starts = [e["start"]]
        for s in starts:
            if s <= last and s + long > now:
                out.append({"title": e.get("title") or "Busy", "at": s.isoformat(timespec="minutes"), "whole": e["whole"]})
                ends = (s + long - datetime.timedelta(seconds=1 if long else 0)).date()
                if ends > s.date():
                    out[-1]["last"] = ends.isoformat()
    return sorted(out, key=lambda x: (x["at"], not x["whole"]))[:most]


def events(start=None, days=DAYS, most=12):
    if not CALENDAR:
        return None
    text = keep("calendar", 600, lambda: fetch(CALENDAR, limit=8000000, timeout=15)[1].decode("utf-8", "replace"))
    try:
        return read_calendar(text or "", start or datetime.datetime.now(), days, most)
    except (ValueError, KeyError) as e:
        sys.stderr.write("calendar: {}\n".format(type(e).__name__))
        return []


def month(_db, _body, start, days):
    """The calendar's events on `days` days, for the planner's month. Days that have passed too."""
    try:
        first = datetime.datetime.strptime(start, "%Y-%m-%d")
    except ValueError:
        raise ApiError(400, "Give a day.")
    return events(first, min(days, 60) - 1 / 86400, 400) or []


def around(_db, _body):
    return {"weather": weather(), "town": bool(read_file("place.json")), "events": events(), "music": bool(read_file("spotify.json").get("refresh"))}


# ---- Spotify ----
signed = {"token": "", "until": 0}
cover = {"url": None, "picture": b""}
signing = threading.Lock()


def ask_login(**asked):
    """Spotify's sign-in service. Without a secret (PKCE), so SARA keeps only the app's public Client ID and one key."""
    return json.loads(fetch(SPOTIFY_LOGIN, urllib.parse.urlencode(asked).encode(),
                            {"Content-Type": "application/x-www-form-urlencoded"})[1].decode())


def signed_in(name, got, refresh=None):
    """Keeps what the sign-in service gave: the long-lived key in a file, the one for this hour in memory."""
    write_file("spotify.json", {"id": name, "refresh": got.get("refresh_token") or refresh})
    signed.update(token=got["access_token"], until=time.time() + int(got.get("expires_in", 3600)) - 60)


def spotify_token():
    with signing:
        if time.time() < signed["until"]:
            return signed["token"]
        saved = read_file("spotify.json")
        if not saved.get("refresh"):
            raise ApiError(503, "Spotify is not connected yet.")
        try:
            signed_in(saved["id"], ask_login(grant_type="refresh_token", refresh_token=saved["refresh"], client_id=saved["id"]), saved["refresh"])
        except urllib.error.HTTPError as e:
            raise ApiError(503, "Spotify wants you to sign in again. Disconnect, then connect it once more." if e.code in (400, 401)
                           else "Spotify is not answering. Try again later.")
        except (OSError, ValueError, KeyError):
            raise ApiError(502, "Can't reach Spotify.")
        return signed["token"]


# ---- connecting Spotify from a phone. The screen shows a code with a ticket in it; the phone page (spotify.html)
# has no other key, and with the ticket it can do nothing but this. ----
TICKET_SECONDS = 1800  # making the app at Spotify takes a while the first time
SIGN_IN = "https://accounts.spotify.com/authorize"
LOOPBACK = "http://127.0.0.1:8898/callback"  # leads nowhere: the person copies the address the phone ends on
WANTED = "user-read-playback-state user-modify-playback-state playlist-read-private"
joining = {"until": 0}


def back_address():
    phone = urllib.parse.urlsplit(os.environ.get("SARA_PHONE_URL", ""))
    return "https://{}/spotify/back".format(phone.netloc) if phone.scheme == "https" and phone.netloc else None


def music_connect(_db, _body):
    """For the screen: the address in the code. The same one again while it still works."""
    if not back_address():
        raise ApiError(503, "Phones are not set up yet: SARA_PHONE_URL is missing on the Pi.")
    with signing:
        if time.time() > joining["until"] - 300:
            joining.clear()
            joining.update(ticket=secrets.token_urlsafe(18), step="new", problem="", until=time.time() + TICKET_SECONDS)
        return {"url": back_address()[:-5] + "#" + joining["ticket"]}


def music_connecting(_db, _body):
    """For the screen: how far the phone is."""
    return {"connected": bool(read_file("spotify.json").get("refresh")), "step": joining.get("step", "") if time.time() < joining["until"] else "",
            "problem": joining.get("problem", "")}


def music_disconnect(_db, _body):
    with signing:
        write_file("spotify.json", {"id": read_file("spotify.json").get("id")})
        signed.update(token="", until=0)
        cover.update(url=None, picture=b"")
        joining.clear()
        joining["until"] = 0
    return {"ok": True}


def check_ticket(body):
    if time.time() > joining["until"] or not hmac.compare_digest(str(body.get("ticket")).encode(), joining["ticket"].encode()):
        raise ApiError(403, "This code no longer works. Scan the new one on SARA's Music page.")


def spotify_look(_db, body):
    check_ticket(body)
    joining["step"] = "opened"
    return {"id": read_file("spotify.json").get("id") or "", "addresses": [back_address(), LOOPBACK]}


def spotify_begin(_db, body):
    """The app's Client ID -> the address of Spotify's own sign-in page. body.copy: come back by copying the address."""
    check_ticket(body)
    name = str(body.get("id") or "").strip()
    if not re.fullmatch("[0-9a-fA-F]{32}", name):
        raise ApiError(400, "A Client ID has 32 letters and numbers. Copy it from the app's page at Spotify.")
    verifier, back = secrets.token_urlsafe(64), LOOPBACK if body.get("copy") is True else back_address()
    joining.update(id=name, verifier=verifier, back=back, state=secrets.token_urlsafe(18), step="signing", problem="",
                   until=time.time() + TICKET_SECONDS)
    proof = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return {"url": SIGN_IN + "?" + urllib.parse.urlencode({
        "client_id": name, "response_type": "code", "redirect_uri": back, "scope": WANTED, "state": joining["state"],
        "code_challenge_method": "S256", "code_challenge": proof})}


def spotify_back(query):
    """The phone comes back from Spotify with a code that works once."""
    answer = dict(urllib.parse.parse_qsl(query))
    with signing:
        state = joining.pop("state", None) if time.time() < joining["until"] else None  # once only
        if not state or not hmac.compare_digest(answer.get("state", "").encode(), state.encode()):
            raise ApiError(403, "That sign-in is too old. Start again from step 3.")
        try:
            if "code" not in answer:
                raise ApiError(403, "Spotify was not allowed to connect. Sign in again and tap Agree.")
            try:
                signed_in(joining["id"], ask_login(grant_type="authorization_code", code=answer["code"], redirect_uri=joining["back"],
                                                   client_id=joining["id"], code_verifier=joining["verifier"]))
            except urllib.error.HTTPError as e:
                raise ApiError(502, "Spotify refused the sign-in. Check the Client ID and the redirect address, then try again."
                               if e.code in (400, 401, 403) else "Spotify is not answering. Try again later.")
            except (OSError, ValueError, KeyError):
                raise ApiError(502, "Can't reach Spotify. Is the Pi online?")
        except ApiError as e:
            joining["problem"] = str(e)
            raise
        joining.clear()
        joining.update(until=0)
    return {"ok": True}


def spotify_finish(_db, body):
    """The address the phone ended on, copied by hand."""
    check_ticket(body)
    address = urllib.parse.urlsplit(str(body.get("address") or "").strip())
    if "state=" not in address.query:
        raise ApiError(400, "Copy the whole address. It starts with " + LOOPBACK)
    return spotify_back(address.query)


def spotify(method, path):
    try:
        status, data = fetch(SPOTIFY + path, b"" if method != "GET" else None, {"Authorization": "Bearer " + spotify_token()}, method)
        return json.loads(data.decode()) if status == 200 and data.strip().startswith(b"{") else {}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            signed["until"] = 0
        reason = e.read(2000)
        raise ApiError(502, "Open Spotify on a phone or speaker first, and play something." if e.code == 404 else
                       "Spotify Premium is needed for the buttons." if b"PREMIUM" in reason.upper() else
                       "Spotify can't do that right now." if e.code == 403 else
                       "Spotify wants a short break. Try again in a minute." if e.code == 429 else "Spotify did not answer. Try again.")
    except (OSError, ValueError):
        raise ApiError(502, "Can't reach Spotify.")


def music(_db, _body):
    now = spotify("GET", "/me/player?additional_types=track,episode")
    item = now.get("item") or {}
    pictures = (item.get("album") or {}).get("images") or item.get("images") or []
    wanted = min(pictures, key=lambda p: abs((p.get("width") or 0) - 300))["url"] if pictures else None
    if wanted != cover["url"]:
        cover.update(url=wanted, picture=b"")
    return {"playing": bool(now.get("is_playing")), "title": item.get("name") or "", "cover": wanted or "",
            "artist": ", ".join(a["name"] for a in item.get("artists") or []) or (item.get("show") or {}).get("name", ""),
            "at": now.get("progress_ms") or 0, "long": item.get("duration_ms") or 0, "device": (now.get("device") or {}).get("name") or ""}


def music_cover(_db, _body):
    url = cover["url"] or ""
    host = urllib.parse.urlsplit(url).hostname or ""
    if not url or not (host.endswith(".scdn.co") or host.endswith(".spotifycdn.com") or SPOTIFY.startswith("http://127.0.0.1")):
        raise ApiError(404, "No cover")
    if not cover["picture"]:
        try:
            cover["picture"] = fetch(url)[1]
        except (OSError, ValueError):
            raise ApiError(502, "Can't reach Spotify.")
    return cover["picture"]


def music_press(_db, body):
    path = {"play": ("PUT", "/me/player/play"), "pause": ("PUT", "/me/player/pause"),
            "next": ("POST", "/me/player/next"), "previous": ("POST", "/me/player/previous")}.get(body.get("press"))
    if not path:
        raise ApiError(400, "Unknown button")
    spotify(*path)
    return {"ok": True}


# ---- lyrics: from the free LRCLIB. It is told the song, its singer and its length, and nothing else ----
STAMP = re.compile(r"\[(\d{1,3}):(\d\d(?:\.\d+)?)\]")
songs, songs_lock = {}, threading.Lock()  # (title, artist, seconds) -> (until when, lines)


def timed_lines(text):
    """"[01:02.50] words" -> [[62500, "words"], ...]"""
    found = []
    for line in text.splitlines():
        stamps = STAMP.findall(line)
        words = " ".join(STAMP.sub("", line).split())[:200]
        found += [[int((int(m) * 60 + float(s)) * 1000), words] for m, s in stamps]
    return sorted(found, key=lambda one: one[0])[:500]


def find_lyrics(title, artist, seconds):
    def ask(path, **more):
        address = LYRICS + path + "?" + urllib.parse.urlencode(dict(more, artist_name=artist))
        for last in (False, False, False, True):  # it answers within a second, or the connection hangs: then a new one is quicker
            try:
                return json.loads(fetch(address, timeout=4)[1].decode())
            except urllib.error.HTTPError:
                raise
            except OSError:
                if last:
                    raise
    try:
        exact = ask("/get", track_name=title, duration=seconds)
        if exact.get("syncedLyrics") or exact.get("instrumental"):
            return timed_lines(exact.get("syncedLyrics") or "")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    time.sleep(0.3)  # they ask for a short pause between questions
    plain = re.split(r"\s+[-(\[]", title)[0]  # without '(From "Raanjhanaa")' or "- Title Track"
    near = [one for one in ask("/search", track_name=plain) if one.get("syncedLyrics") and abs(one["duration"] - seconds) <= 10]
    return timed_lines(min(near, key=lambda one: abs(one["duration"] - seconds))["syncedLyrics"]) if near else []


def lyrics(_db, body):
    title, artist, long = body.get("title"), body.get("artist"), body.get("long")
    if not (isinstance(title, str) and isinstance(artist, str) and isinstance(long, int) and 0 < long < 3600000 and title and artist):
        raise ApiError(400, "Which song?")
    song = title[:200], artist.split(", ")[0][:200], round(long / 1000)
    with songs_lock:  # one question at a time
        until, lines = songs.get(song, (0, []))
        if time.time() > until:
            try:
                lines, wait = find_lyrics(*song), 86400
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                sys.stderr.write("lyrics: {}\n".format(type(e).__name__))
                after = e.headers.get("Retry-After") or "" if isinstance(e, urllib.error.HTTPError) else ""
                lines, wait = [], max(120, int(after) * 1.3 if after.isdigit() else 0)
            while len(songs) >= 40:
                del songs[next(iter(songs))]
            songs[song] = time.time() + wait, lines
    return {"lines": lines}


ROUTES = [("GET", r"/around", around), ("GET", r"/calendar/(\d{4}-\d\d-\d\d)/(\d{1,2})", month), ("POST", r"/lyrics", lyrics), ("POST", r"/place", set_place), ("GET", r"/music", music),
          ("GET", r"/music/cover", music_cover), ("POST", r"/music", music_press), ("POST", r"/music/connect", music_connect),
          ("GET", r"/music/connect", music_connecting), ("POST", r"/music/disconnect", music_disconnect)]
WITH_TICKET = {"/spotify/look": spotify_look, "/spotify/begin": spotify_begin, "/spotify/finish": spotify_finish}
