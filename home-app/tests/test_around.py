"""Weather, calendar and Spotify against pretend services on this computer:
    python3 tests/test_around.py"""
import base64
import datetime
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log, state = [], {"player": 200, "press": 204, "refresh": "r2", "login": 200}
SONG = {"is_playing": True, "progress_ms": 61000, "device": {"name": "Kitchen"}, "item": {
    "name": "Kun Faya Kun", "duration_ms": 471000, "artists": [{"name": "A. R. Rahman"}, {"name": "Javed Ali"}],
    "album": {"images": [{"url": "http://127.0.0.1:18970/big", "width": 640}, {"url": "http://127.0.0.1:18970/cover", "width": 300}]}}}


class Net(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, code, value=b""):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        ask = dict(urllib.parse.parse_qsl(url.query))
        log.append((url.path, ask, self.headers.get("Authorization")))
        if url.path == "/towns":
            return self.answer(200, {} if ask["name"] == "Nowhere" else {"results": [
                {"name": "Pune", "latitude": 18.51957, "longitude": 73.85535, "admin1": "Maharashtra"}]})
        if url.path == "/weather":
            return self.answer(200, {"current": {"temperature_2m": 21.6, "weather_code": 61, "is_day": 0},
                                     "daily": {"sunrise": ["2026-12-31T07:06"], "sunset": ["2026-12-31T18:09"]}})
        if url.path == "/cover":
            return self.answer(200, b"JPEG")
        if url.path == "/calendar":
            return self.answer(200, ICS.encode())
        self.answer(state["player"], SONG if state["player"] == 200 else b"")

    def change(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        log.append((self.command + self.path, dict(urllib.parse.parse_qsl(body)), self.headers.get("Authorization")))
        if self.path == "/login":
            return self.answer(state["login"], {"access_token": "a%d" % len(log), "expires_in": 3600, "refresh_token": state["refresh"]})
        self.answer(state["press"], {"error": {"reason": "PREMIUM_REQUIRED"}} if state["press"] == 403 else b"")
    do_POST = do_PUT = change


NOW = datetime.datetime(2026, 12, 31, 10, 0)  # a Thursday
ICS = """BEGIN:VCALENDAR\r
BEGIN:VEVENT\r
UID:1\r
SUMMARY:Dentist\\, with a very\r
  long name\r
DTSTART;TZID=Nowhere/Known:20270102T173000\r
DTEND;TZID=Nowhere/Known:20270102T180000\r
BEGIN:VALARM\r
SUMMARY:not this\r
TRIGGER:-PT10M\r
END:VALARM\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:2\r
SUMMARY:Standup\r
DTSTART:20261102T093000\r
DTEND:20261102T094500\r
RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR\r
EXDATE:20270104T093000\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:2\r
RECURRENCE-ID:20270106T093000\r
SUMMARY:Standup, later\r
DTSTART:20270106T140000\r
DTEND:20270106T141500\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:3\r
SUMMARY:Birthday\r
DTSTART;VALUE=DATE:19990105\r
RRULE:FREQ=YEARLY\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:4\r
SUMMARY:Holiday\r
DTSTART;VALUE=DATE:20261230\r
DTEND;VALUE=DATE:20270101\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:5\r
SUMMARY:Over\r
DTSTART:20261231T080000\r
DTEND:20261231T090000\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:6\r
SUMMARY:Rent\r
DTSTART:20260131T100000\r
RRULE:FREQ=MONTHLY;BYDAY=1SU\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:7\r
SUMMARY:Course\r
DTSTART:20261229T200000\r
RRULE:FREQ=DAILY;COUNT=4\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:8\r
SUMMARY:Gone\r
STATUS:CANCELLED\r
DTSTART:20270101T200000\r
END:VEVENT\r
END:VCALENDAR\r
"""
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 18970), Net).serve_forever, daemon=True).start()
base, folder = "http://127.0.0.1:18970", tempfile.mkdtemp()
os.environ.update(SARA_DB=folder + "/sara.db", SARA_WEATHER_URL=base + "/weather", SARA_TOWNS_URL=base + "/towns",
                  SARA_CALENDAR_URL=base + "/calendar", SARA_SPOTIFY_URL=base, SARA_SPOTIFY_LOGIN_URL=base + "/login",
                  SARA_PHONE_URL="https://192.168.1.9:8443/phone", SARA_TOKEN="tok", SARA_BACKEND_URL="")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../server")
import around  # noqa: E402
from common import ApiError  # noqa: E402


def fails(status, work, *args):
    try:
        work(None, *args)
    except ApiError as e:
        assert e.status == status, (e.status, str(e))
        return str(e)
    raise SystemExit("it should have failed")


# weather: nothing is asked before a town is set, and only a rough position is sent
assert around.around(None, {})["weather"] is None and not [x for x in log if x[0] == "/weather"]
fails(404, around.set_place, {"name": "Nowhere"}), fails(400, around.set_place, {"name": " "})
assert around.set_place(None, {"name": "pune"}) == {"name": "Pune", "region": "Maharashtra"}
seen = around.around(None, {})
assert seen["weather"] == {"temperature": 22, "words": "Rain", "place": "Pune", "picture": "rain", "sun": [7.1, 18.15]} and seen["town"] is True and seen["music"] is False
assert around.daylight({}) is None and around.daylight({"sunrise": ["2026-06-21T00:00"], "sunset": ["2026-06-21T00:00"]}) is None
sent = [x[1] for x in log if x[0] == "/weather"]
assert len(sent) == 1 and (sent[0]["latitude"], sent[0]["longitude"]) == ("18.5", "73.9"), sent
around.around(None, {})
assert len([x for x in log if x[0] in ("/weather", "/calendar")]) == 2, "it must not ask each time"

# the Jetson gets the town too, once; when it can't, the next look at the weather tries again
told = []


def jetson_away(name):
    raise around.ApiError(502, "away")


around.tell_jetson = jetson_away
assert around.set_place(None, {"name": "pune"}) == {"name": "Pune", "region": "Maharashtra", "later": True}
assert around.around(None, {})["weather"]["place"] == "Pune", "SARA's own weather works without the Jetson"
around.tell_jetson = told.append
around.kept.pop("weather", None)
around.around(None, {})
around.kept.pop("weather", None)
around.around(None, {})
assert told == ["Pune"], told
assert "later" not in around.set_place(None, {"name": "pune"}) and told == ["Pune", "Pune"]
around.share_place_again()
assert told == ["Pune"] * 3 and around.read_file("place.json")["told"], "after a reset it is sent again"
around.tell_jetson = None

# calendar
got = [(e["title"], e["at"]) for e in around.read_calendar(ICS, NOW)]
assert got == [("Holiday", "2026-12-30T00:00"), ("Course", "2026-12-31T20:00"), ("Standup", "2027-01-01T09:30"), ("Course", "2027-01-01T20:00"),
               ("Dentist, with a very long name", "2027-01-02T17:30"), ("Rent", "2027-01-03T10:00"), ("Birthday", "2027-01-05T00:00"),
               ("Standup, later", "2027-01-06T14:00"), ("Standup", "2027-01-08T09:30"), ("Standup", "2027-01-11T09:30"),
               ("Standup", "2027-01-13T09:30")], got
assert around.read_calendar("<html>not a calendar", NOW) == []

# connecting Spotify from a phone, through the real web server
import http.client  # noqa: E402
import sara_api  # noqa: E402
server = sara_api.Server(("127.0.0.1", 0), sara_api.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


def web(method, path, body=None, token=None):
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    c.request(method, path, None if body is None else json.dumps(body), {"X-Sara-Token": token} if token else {})
    reply = c.getresponse()
    data = reply.read()
    return reply.status, json.loads(data) if reply.headers["Content-Type"] == "application/json" else data, reply.headers


ID = "0123456789abcdef0123456789ABCDEF"
BACK = "https://192.168.1.9:8443/spotify/back"
assert around.around(None, {})["music"] is False and "not connected" in fails(503, around.music, {})
assert web("POST", "/music/connect", {})[0] == 401 and web("GET", "/music/connect")[0] == 401, "only the screen makes a code"
assert web("POST", "/spotify/look", {"ticket": ""})[0] == 403 and web("POST", "/spotify/begin", {"id": ID})[0] == 403
url = web("POST", "/music/connect", {}, "tok")[1]["url"]
assert url.startswith("https://192.168.1.9:8443/spotify#") and web("POST", "/music/connect", {}, "tok")[1]["url"] == url, "the same code while it works"
ticket = url.split("#")[1]
assert "tok" != ticket and web("GET", "/items", token=ticket)[0] == 401, "a ticket opens nothing else"
assert web("GET", "/spotify")[0] == 200
assert web("GET", "/music/connect", token="tok")[1] == {"connected": False, "step": "new", "problem": ""}
assert web("POST", "/spotify/look", {"ticket": ticket})[1] == {"id": "", "addresses": [BACK, "http://127.0.0.1:8898/callback"]}
assert web("GET", "/music/connect", token="tok")[1]["step"] == "opened"
assert web("POST", "/spotify/begin", {"ticket": ticket, "id": "../x"})[0] == 400


def begin(**more):
    status, got, _ = web("POST", "/spotify/begin", dict({"ticket": ticket, "id": " " + ID + " "}, **more))
    assert status == 200 and got["url"].startswith("https://accounts.spotify.com/authorize?"), got
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(got["url"]).query))


def came_back(**query):
    status, _, headers = web("GET", "/spotify/back?" + urllib.parse.urlencode(query))
    assert status == 303 and headers["Referrer-Policy"] == "no-referrer"
    return urllib.parse.unquote(headers["Location"])


asked = begin()
assert (asked["client_id"], asked["redirect_uri"], asked["code_challenge_method"]) == (ID, BACK, "S256") and "client_secret" not in asked
assert "too old" in came_back(code="c", state="wrong") and not [x for x in log if x[0] == "POST/login"], "a strange answer is not used"
assert "too old" in came_back(code="c", state=asked["state"]), "and the sign-in it interrupted has to start again"
assert "not allowed" in came_back(error="access_denied", state=begin()["state"])
assert "not allowed" in web("GET", "/music/connect", token="tok")[1]["problem"]
state["login"] = 400
assert "refused" in came_back(code="c", state=begin()["state"]) and around.around(None, {})["music"] is False
state["login"] = 200
asked = begin(copy=True)  # the other way: the address is copied by hand
assert asked["redirect_uri"] == "http://127.0.0.1:8898/callback"
assert web("POST", "/spotify/finish", {"ticket": ticket, "address": "http://127.0.0.1:8898/callback"})[0] == 400
state["refresh"] = "r1"
assert web("POST", "/spotify/finish", {"ticket": ticket, "address": "http://127.0.0.1:8898/callback?code=c1&state=" + asked["state"]})[0] == 200
sent = [x for x in log if x[0] == "POST/login"][-1]
proof = base64.urlsafe_b64encode(hashlib.sha256(sent[1]["code_verifier"].encode()).digest()).decode().rstrip("=")
assert proof == asked["code_challenge"] and sent[1]["code"] == "c1" and sent[1]["redirect_uri"] == asked["redirect_uri"] and sent[2] is None
assert web("GET", "/music/connect", token="tok")[1]["connected"] and around.around(None, {})["music"] is True
assert web("POST", "/spotify/look", {"ticket": ticket})[0] == 403, "the code works once"
ticket = web("POST", "/music/connect", {}, "tok")[1]["url"].split("#")[1]
assert web("POST", "/spotify/look", {"ticket": ticket})[1]["id"] == ID, "the next time only the sign-in is left"
assert came_back(code="c2", state=begin()["state"]) == "/spotify#done"
log.clear()

# Spotify: uses its key for an hour, keeps a new one, plays and says what is wrong
now = around.music(None, {})
assert (now["title"], now["artist"], now["playing"], now["device"]) == ("Kun Faya Kun", "A. R. Rahman, Javed Ali", True, "Kitchen"), now
assert around.music_cover(None, {}) == b"JPEG"
assert around.music_press(None, {"press": "next"}) == {"ok": True} and log[-1][0] == "POST/me/player/next"
around.music_press(None, {"press": "pause"})
assert log[-1][0] == "PUT/me/player/pause" and not [x for x in log if x[0] == "POST/login"]
assert json.load(open(folder + "/spotify.json")) == {"id": ID, "refresh": "r1"} and os.stat(folder + "/spotify.json").st_mode & 0o077 == 0
state["refresh"] = "r2"
for _ in range(2):
    around.signed["until"] = 0
    around.music(None, {})
assert [(x[1]["refresh_token"], x[1]["client_id"]) for x in log if x[0] == "POST/login"] == [("r1", ID), ("r2", ID)]
fails(400, around.music_press, {"press": "../x"})
state["press"] = 403
assert "Premium" in fails(502, around.music_press, {"press": "play"})
state["press"] = 404
assert "Open Spotify" in fails(502, around.music_press, {"press": "play"})
state["player"] = 204  # nothing is playing anywhere
assert around.music(None, {})["title"] == ""
fails(404, around.music_cover, {})
state["login"], around.signed["until"] = 400, 0
assert "sign in again" in fails(503, around.music, {})
assert web("POST", "/music/disconnect", {}, "tok")[0] == 200 and "r2" not in open(folder + "/spotify.json").read()
assert around.around(None, {})["music"] is False and "not connected" in fails(503, around.music, {})

# lyrics: the exact song, else a version of nearly the same length; asked once, and never more than the song itself
asked_for, book = [], {}


def pretend(url, *_a, **_k):
    path, query = url.split("/api", 1)[1].split("?")
    asked_for.append((path, dict(urllib.parse.parse_qsl(query))))
    found = book[path]
    if isinstance(found, Exception):
        raise found
    return 200, json.dumps(found).encode()


def missing(code, **headers):
    return urllib.error.HTTPError("x", code, "x", headers, None)


real, around.fetch, around.LYRICS = around.fetch, pretend, "http://x/api"
SONG = {"title": 'Kitchen Song (From "Home")', "artist": "Asha, Ravi", "long": 200400}
book["/get"] = {"syncedLyrics": "[ar:Asha]\n[00:12.50] The  kettle hums\n[00:01.00][01:02.25]Tea is ready\n[00:20.00]\nno time"}
want = [[1000, "Tea is ready"], [12500, "The kettle hums"], [20000, ""], [62250, "Tea is ready"]]
assert around.lyrics(None, SONG) == {"lines": want} == around.lyrics(None, SONG)
assert asked_for == [("/get", {"track_name": SONG["title"], "artist_name": "Asha", "duration": "200"})], asked_for
book.update({"/get": missing(404), "/search": [{"duration": 207, "syncedLyrics": "[00:01.00]far"}, {"duration": 199.2, "syncedLyrics": "[00:01.00]near"},
                                              {"duration": 200, "syncedLyrics": None}, {"duration": 260, "syncedLyrics": "[00:01.00]other"}]})
assert around.lyrics(None, dict(SONG, artist="Mina"))["lines"] == [[1000, "near"]]
assert asked_for[-1] == ("/search", {"track_name": "Kitchen Song", "artist_name": "Mina"})
book["/search"] = book["/search"][3:]
assert around.lyrics(None, dict(SONG, artist="Tara"))["lines"] == []
book["/get"] = TimeoutError()
asked_for.clear()
assert around.lyrics(None, dict(SONG, artist="Leela"))["lines"] == [] and [path for path, _ in asked_for] == ["/get"] * 4, "a connection that hangs is tried again"
book["/get"] = missing(429, **{"Retry-After": "1000"})
assert around.lyrics(None, dict(SONG, artist="Uma"))["lines"] == [] and around.songs[(SONG["title"], "Uma", 200)][0] > time.time() + 1200, "it waits as long as asked"
for wrong in ({}, dict(SONG, title=""), dict(SONG, long="200"), dict(SONG, long=0)):
    fails(400, around.lyrics, wrong)
around.fetch = real
assert web("POST", "/lyrics", SONG)[0] == 401, "only the screen may ask"
print("Weather, calendar and Spotify: all checks passed")
