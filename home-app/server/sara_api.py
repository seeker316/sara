#!/usr/bin/env python3
"""SARA inventory API: a small JSON/HTTP interface for the screen and phones.

With SARA_BACKEND_URL set, the inventory is the Jetson backend's (see jetson.py) and the
database here is not used. Without it, SQLite on this machine keeps the inventory.

Standard library only and Python 3.6 compatible, so it also runs directly on
the original Jetson Nano. Settings (environment variables):
  SARA_DB     database file            (default ./sara.db)
  SARA_HOST   address to listen on     (default 0.0.0.0)
  SARA_PORT   port                     (default 8080)
  SARA_TOKEN  shared secret; when set, every request must send it
  SARA_HTTPS_PORT     also serve HTTPS here; phones only allow the microphone over HTTPS
  SARA_PHONE_URL      the address phones use, put in the HTTPS certificate
  SARA_BACKEND_URL    the main backend on the Jetson: inventory, photos and bills, speech
  SARA_BACKEND_TOKEN  its key
  See around.py for the weather, the calendar and Spotify.
"""
import datetime
import hmac
import json
import os
import re
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

import around
import emojis
import jetson
from common import ApiError, clean_barcode, clean_name, number

try:
    import voice_music  # choosing music by voice; not everyone has this file
except ImportError:
    voice_music = None

try:
    import zbar  # only needed to read barcodes from phone photos
except ImportError:
    zbar = None

DB = os.environ.get("SARA_DB", "sara.db")
TOKEN = os.environ.get("SARA_TOKEN", "")
BACKEND, BACKEND_TOKEN = jetson.URL, jetson.TOKEN
if BACKEND:
    around.tell_jetson = jetson.set_home
    jetson.after_reset.append(around.share_place_again)
    if voice_music:
        jetson.can_play[0] = voice_music.is_on
UNITS = ("pcs", "kg", "g", "L", "ml", "pack")
FOOD_FACTS = os.environ.get("SARA_FOOD_FACTS", "https://world.openfoodfacts.org") + (
    "/api/v2/product/{}.json?fields=product_name,product_name_en,brands,quantity,categories_tags")
# Open Food Facts tags for each of our categories; the first match wins.
TAGS = [
    ("Dairy", {"dairies", "milks", "cheeses", "yogurts", "butters"}),
    ("Drinks", {"beverages", "beverages-and-beverages-preparations", "coffees", "teas"}),
    ("Spices", {"spices", "condiments", "salts"}),
    ("Snacks", {"snacks", "sweet-snacks", "salty-snacks", "biscuits", "chocolates"}),
    ("Grains", {"cereals-and-their-products", "cereals-and-potatoes", "rices", "flours", "pastas",
                "legumes"}),
    ("Vegetables", {"vegetables", "vegetables-based-foods"}),
    ("Fruit", {"fruits", "fruits-based-foods"}),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    barcode TEXT UNIQUE,
    category TEXT NOT NULL DEFAULT 'Other',
    unit TEXT NOT NULL,
    shelf_life_days INTEGER
);
CREATE TABLE IF NOT EXISTS stock_lots (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity REAL NOT NULL CHECK (quantity >= 0),
    purchased_on TEXT NOT NULL,
    expires_on TEXT
);
CREATE INDEX IF NOT EXISTS lots_by_product ON stock_lots(product_id);
CREATE TABLE IF NOT EXISTS stock_events (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    change REAL NOT NULL,
    source TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS barcodes (
    code TEXT PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id)
);
CREATE TABLE IF NOT EXISTS shopping_list (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    done INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_entry
    ON shopping_list(product_id) WHERE done = 0;
"""


def connect():
    db = sqlite3.connect(DB, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def get_product(db, product_id):
    row = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None:
        raise ApiError(404, "No such item")
    return row


def add_lot(db, product, quantity, source):
    today = datetime.date.today()
    expires = None
    if product["shelf_life_days"] is not None:
        expires = (today + datetime.timedelta(days=product["shelf_life_days"])).isoformat()
    db.execute(
        "INSERT INTO stock_lots(product_id, quantity, purchased_on, expires_on) VALUES (?,?,?,?)",
        (product["id"], quantity, today.isoformat(), expires))
    log_event(db, product["id"], quantity, source)


def log_event(db, product_id, change, source):
    db.execute("INSERT INTO stock_events(product_id, change, source, at) VALUES (?,?,?,?)",
               (product_id, change, source, datetime.datetime.now().isoformat(timespec="seconds")))


def list_items(db, _body):
    rows = db.execute("""
        SELECT p.id, p.name, p.category, p.unit,
               ROUND(COALESCE(SUM(l.quantity), 0), 3) AS quantity,
               MIN(CASE WHEN l.quantity > 0 THEN l.expires_on END) AS expires_on,
               EXISTS(SELECT 1 FROM shopping_list s
                      WHERE s.product_id = p.id AND s.done = 0) AS on_list
        FROM products p LEFT JOIN stock_lots l ON l.product_id = p.id
        GROUP BY p.id ORDER BY p.name""").fetchall()
    return emojis.added([dict(r) for r in rows])


def food_facts(code):
    """Name and category from Open Food Facts, or None. Only the barcode is sent."""
    request = urllib.request.Request(FOOD_FACTS.format(code),
                                     headers={"User-Agent": "SARA-home-inventory/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            found = json.loads(response.read(500000).decode()).get("product") or {}
        name = str(found.get("product_name_en") or found.get("product_name") or "").strip()
        brand = str(found.get("brands") or "").split(",")[0].strip()
        if brand.lower() not in name.lower():
            name = brand + " " + name
        tags = {str(t).split(":")[-1] for t in found.get("categories_tags") or []}
    except (OSError, ValueError, AttributeError, TypeError):
        return None  # offline, unknown or malformed: the user types the name instead
    name = " ".join(name.split())[:40].strip()
    if not name:
        return None
    return {"name": name, "category": next((c for c, wanted in TAGS if wanted & tags), "Other"),
            "size": str(found.get("quantity") or "")[:20]}


def look_up_barcode(db, _body, code):
    code = clean_barcode(code)
    row = db.execute("""SELECT p.name, p.category, p.unit, p.shelf_life_days,
                               ROUND(COALESCE(SUM(l.quantity), 0), 3) AS quantity
                        FROM barcodes b JOIN products p ON p.id = b.product_id
                        LEFT JOIN stock_lots l ON l.product_id = p.id
                        WHERE b.code = ? GROUP BY p.id""", (code,)).fetchone()
    if row:
        return dict(row, barcode=code, known=True)
    return dict(food_facts(code) or {}, barcode=code, known=False)


# The reader also accepts short UPC-E codes, which blurred bars often imitate. They come out in
# this pattern of zeros, so a camera reading like it is ignored. Typing such a number still works.
SHORT_CODE = re.compile(r"0[01](\d\d[012]0{4}\d{3}|\d{3}0{5}\d\d|\d{4}0{5}\d|\d{5}0{4}[5-9])\d")


def scan_picture(db, body, width, height):
    """Finds a barcode in raw greyscale pixels sent by a phone."""
    if zbar is None:
        raise ApiError(501, "This server can't read barcodes")
    if not (width and height and width * height == len(body)):
        raise ApiError(400, "Wrong picture size")
    scanner = zbar.ImageScanner()
    scanner.parse_config("disable")
    for kind in ("ean13", "ean8"):
        scanner.parse_config(kind + ".enable")
    image = zbar.Image(width, height, "Y800", body)
    scanner.scan(image)
    for symbol in image:
        if not SHORT_CODE.fullmatch(symbol.data):
            return (jetson.look_up_barcode(None, symbol.data) if BACKEND
                    else look_up_barcode(db, None, symbol.data))
    return {"barcode": None}


def source(body):
    return "phone" if body.get("source") == "phone" else "touch"


def add_item(db, body):
    name = clean_name(body.get("name"))
    unit = body.get("unit")
    if unit not in UNITS:
        raise ApiError(400, "Unknown unit")
    category = str(body.get("category") or "Other")[:30]
    picture = emojis.check(body)
    quantity = number(body.get("quantity"), "Quantity", 0.001)
    days = body.get("shelf_life_days")
    if days is not None:
        days = int(number(days, "Shelf life", 0, 3650))
    barcode = body.get("barcode")
    if barcode is not None:
        barcode = clean_barcode(barcode)
    row = db.execute("SELECT * FROM products WHERE name = ?", (name,)).fetchone()
    if row is None:
        db.execute("INSERT INTO products(name, category, unit, shelf_life_days) VALUES (?,?,?,?)",
                   (name, category, unit, days))
    elif row["unit"] != unit:
        raise ApiError(409, "{} is already tracked in {}".format(row["name"], row["unit"]))
    else:
        db.execute("UPDATE products SET category = ?, shelf_life_days = ? WHERE id = ?",
                   (category, days, row["id"]))
    row = db.execute("SELECT * FROM products WHERE name = ?", (name,)).fetchone()
    if barcode:
        # Several barcodes can mean the same item, such as two brands of milk.
        db.execute("INSERT OR REPLACE INTO barcodes(code, product_id) VALUES (?,?)",
                   (barcode, row["id"]))
    add_lot(db, row, quantity, source(body))
    emojis.choose(row["id"], picture)
    return {"id": row["id"]}


def adjust_item(db, body, product_id):
    product = get_product(db, product_id)
    delta = number(body.get("delta"), "Change")
    if delta > 0:
        add_lot(db, product, delta, source(body))
    elif delta < 0:
        # Use up whatever expires first.
        left = -delta
        lots = db.execute("""SELECT id, quantity FROM stock_lots
                             WHERE product_id = ? AND quantity > 0
                             ORDER BY expires_on IS NULL, expires_on, id""", (product_id,)).fetchall()
        for lot in lots:
            used = min(left, lot["quantity"])
            db.execute("UPDATE stock_lots SET quantity = ROUND(quantity - ?, 3) WHERE id = ?",
                       (used, lot["id"]))
            left = round(left - used, 3)
            if left <= 0:
                break
        used_total = round(-delta - left, 3)
        if used_total:
            log_event(db, product_id, -used_total, source(body))
    return {"ok": True}


def list_shopping(db, _body):
    rows = db.execute("""SELECT s.id, p.id AS product_id, p.name, p.category
                         FROM shopping_list s JOIN products p ON p.id = s.product_id
                         WHERE s.done = 0 ORDER BY p.name""").fetchall()
    return emojis.added([dict(r) for r in rows], "product_id")


def add_shopping(db, body):
    product_id = body.get("product_id")
    if not isinstance(product_id, int):
        raise ApiError(400, "product_id is required")
    get_product(db, product_id)
    db.execute("INSERT OR IGNORE INTO shopping_list(product_id) VALUES (?)", (product_id,))
    return {"ok": True}


def finish_shopping(db, _body, entry_id):
    if not db.execute("UPDATE shopping_list SET done = 1 WHERE id = ?", (entry_id,)).rowcount:
        raise ApiError(404, "No such entry")
    return {"ok": True}


def relay_voice(_db, body, person=None, screen=False):
    """Passes one recorded command (a WAV file) to the backend and returns what it understood."""
    if body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise ApiError(400, "Expected a WAV recording")
    if not BACKEND:
        raise ApiError(503, "The Jetson backend is not set up yet.")
    jetson.low.clear()
    request = urllib.request.Request(BACKEND + jetson.voice_path("/voice", person), body, dict({
        "Content-Type": "audio/wav", "X-Sara-Token": BACKEND_TOKEN, "Accept": "application/json"}, **jetson.music_header(screen)))
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return jetson.heard(json.loads(response.read(100000).decode()))
    except urllib.error.HTTPError as e:
        sys.stderr.write("backend voice: HTTP {}\n".format(e.code))
        if e.code == 404 and person and b"No person" in e.read(2000):
            raise ApiError(404, "SARA doesn't know who uses this phone any more. Choose the name again.")
        raise ApiError(502, {401: "The Jetson backend refused SARA's key.",
                             403: "The Jetson backend refused SARA's key.",
                             404: "The Jetson backend can't understand speech yet.",
                             405: "The Jetson backend can't understand speech yet.",
                             413: "That recording was too long. Try a shorter one.",
                             422: "The recording could not be read. Check the microphone and try again."}.get(
                                 e.code, "The Jetson backend could not process that. Try again."))
    except socket.timeout:
        raise ApiError(504, "The Jetson backend took too long. Try again.")
    except (OSError, ValueError, AttributeError) as e:
        sys.stderr.write("backend voice: {!r}\n".format(e))
        raise ApiError(502, "Can't reach the Jetson backend.")


def relay_screen(db, body):
    """The same from SARA's own screen, which has a player: there, music may be asked for too."""
    return relay_voice(db, body, screen=True)


def health(db, _body):
    return {"ok": True, "items": db.execute("SELECT COUNT(*) FROM products").fetchone()[0]}


ROUTES = [
    ("GET", r"/health", health),
    ("GET", r"/items", list_items),
    ("POST", r"/items", add_item),
    ("POST", r"/items/(\d+)/adjust", adjust_item),
    ("GET", r"/barcode/([0-9]{1,20})", look_up_barcode),
    ("POST", r"/scan/([0-9]{1,4})x([0-9]{1,4})", scan_picture),
    ("POST", r"/voice(?:\?person=(\d{1,9}))?", relay_voice), ("POST", r"/voice/screen", relay_screen),
    ("GET", r"/shopping", list_shopping),
    ("POST", r"/shopping", add_shopping),
    ("POST", r"/shopping/(\d+)/done", finish_shopping),
]




def list_emojis(_db, _body):
    return emojis.TABLE


def choose_emoji(_db, body, product_id):
    return emojis.choose_for_item(body, product_id)


ROUTES += [("GET", r"/emojis", list_emojis), ("POST", r"/items/(\d+)/emoji", choose_emoji)] + around.ROUTES + (voice_music.ROUTES if voice_music else [])
RAW = (scan_picture, relay_voice, relay_screen, list_emojis, choose_emoji) + tuple(route[2] for route in around.ROUTES + (voice_music.ROUTES if voice_music else []))  # these don't use the inventory's database


def on_jetson(func):
    return lambda _db, *args: func(*args)


if BACKEND:
    ROUTES = [(verb, pattern, on_jetson(func)) for verb, pattern, func in jetson.ROUTES] + [
        route for route in ROUTES if route[2] in RAW]


# The phone page holds no data or keys, so it needs no token.
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = {"/phone": ("phone.html", "text/html; charset=utf-8"),
         "/spotify": ("spotify.html", "text/html; charset=utf-8"),
         "/icon.png": ("icon.png", "image/png"),
         "/manifest.json": ("manifest.json", "application/manifest+json")}


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def do_GET(self):
        if self.path in PAGES:
            name, kind = PAGES[self.path]
            with open(os.path.join(HERE, name), "rb") as f:
                self.reply(200, kind, f.read())
        elif self.path.split("?")[0] == "/spotify/back":  # the phone returns from Spotify's sign-in page
            try:
                around.spotify_back(urllib.parse.urlsplit(self.path).query)
                where = "done"
            except ApiError as e:
                where = "problem=" + urllib.parse.quote(str(e))
            self.reply(303, "text/plain", b"", "/spotify#" + where)  # so the code does not stay in the address
        else:
            self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def handle_request(self, method):
        try:
            status, result = 200, self.dispatch(method)
        except ApiError as e:
            status, result = e.status, {"error": str(e)}
        except Exception as e:  # keep serving; the details go to the log
            sys.stderr.write("error: {!r}\n".format(e))
            status, result = 500, {"error": "Server error"}
        if isinstance(result, bytes):  # SARA's voice
            self.reply(status, "audio/wav", result)
        else:
            self.reply(status, "application/json", json.dumps(result).encode())

    def reply(self, status, kind, data, where=None):
        self.send_response(status)
        if where:
            self.send_header("Location", where)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; "
                         "style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self, method):
        by_ticket = around.WITH_TICKET.get(self.path) if method == "POST" else None
        if TOKEN and not by_ticket and not hmac.compare_digest(
                self.headers.get("X-Sara-Token", "").encode(), TOKEN.encode()):
            raise ApiError(401, "Wrong or missing token")
        body = {}
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                raise ApiError(400, "Bad length")
            raw = self.path.split("?")[0] in ("/voice", "/voice/screen", "/drafts") or self.path.startswith("/scan/") or bool(
                re.match(r"^/(people/\d{1,9}/voice|drafts/\d{1,9}/bill)$", self.path))
            limit = 20000000 if re.match(r"^/drafts(/\d{1,9}/bill)?$", self.path) and BACKEND else 4000000 if raw else 10000
            if not 0 <= length <= limit:
                raise ApiError(413, "Request too large")
            body = self.rfile.read(length)
            try:
                body = body if raw else json.loads(body.decode() or "{}")
            except ValueError:
                raise ApiError(400, "Invalid JSON")
            if not raw and not isinstance(body, dict):
                raise ApiError(400, "Expected a JSON object")
        if by_ticket:
            return by_ticket(None, body)
        for verb, pattern, func in ROUTES:
            match = re.match("^" + pattern + "$", self.path)
            if verb == method and match:
                values = [int(g) if g.isdigit() and not pattern.startswith(("/barcode", "/speech", "/reset")) else g
                          for g in match.groups() if g is not None]
                if BACKEND:
                    return func(None, body, *values)
                db = connect()
                try:
                    db.execute("BEGIN IMMEDIATE" if method == "POST" and func not in RAW else "BEGIN")
                    result = func(db, body, *values)
                    db.execute("COMMIT")
                    return result
                finally:
                    db.close()  # rolls back if we did not commit
        if not BACKEND and re.match("^/(drafts|stores$|spending|voice/|voices|commands$|ai(/|$)|speech/|people|alerts|reminders|announcements|meals/|times$|undo$|reset|plan$|apps|tastes/|questions|items/[0-9]+/share)", self.path):
            raise ApiError(503, "This needs the Jetson backend.")
        raise ApiError(404, "Not found")

    def log_message(self, fmt, *args):
        pass


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if not isinstance(error, OSError):  # a phone that hangs up or distrusts the certificate
            sys.stderr.write("error: {!r}\n".format(error))


def serve_https(address, port):
    """The same service with a home-made certificate, kept next to the database."""
    base = os.path.join(os.path.dirname(os.path.abspath(DB)), "https")
    cert, key = base + "-cert.pem", base + "-key.pem"
    host = urllib.parse.urlsplit(os.environ.get("SARA_PHONE_URL", "")).hostname or "sara.local"
    named = base + "-host.txt"
    if not os.path.exists(cert) or not os.path.exists(named) or open(named).read() != host:
        kind = "IP" if re.match(r"^[\d.]+$", host) else "DNS"
        old = os.umask(0o077)
        subprocess.check_call(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                               "ec_paramgen_curve:prime256v1", "-nodes", "-days", "3650", "-subj", "/CN=SARA",
                               "-addext", "subjectAltName={}:{}".format(kind, host),
                               "-keyout", key, "-out", cert], stderr=subprocess.DEVNULL)
        with open(named, "w") as f:
            f.write(host)
        os.umask(old)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = Server((address, port), Handler)
    # The handshake waits for the request's own thread, so one slow phone can't block the others.
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("Also on HTTPS port {}".format(port), flush=True)


def main():
    if not BACKEND:
        db = connect()
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        db.close()
    address = (os.environ.get("SARA_HOST", "0.0.0.0"), int(os.environ.get("SARA_PORT", "8080")))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if os.environ.get("SARA_HTTPS_PORT"):
        try:
            serve_https(address[0], int(os.environ["SARA_HTTPS_PORT"]))
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            sys.stderr.write("HTTPS is off: {!r}\n".format(e))  # everything else still works
    print("SARA API on {}:{}, inventory in {}".format(address[0], address[1], BACKEND or DB), flush=True)
    Server(address, Handler).serve_forever()


if __name__ == "__main__":
    main()
