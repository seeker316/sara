#!/usr/bin/env python3
"""SARA inventory API: SQLite behind a small JSON/HTTP interface.

Standard library only and Python 3.6 compatible, so it also runs directly on
the original Jetson Nano. Settings (environment variables):
  SARA_DB     database file            (default ./sara.db)
  SARA_HOST   address to listen on     (default 0.0.0.0)
  SARA_PORT   port                     (default 8080)
  SARA_TOKEN  shared secret; when set, every request must send it
  SARA_HTTPS_PORT     also serve HTTPS here; phones only allow the microphone over HTTPS
  SARA_PHONE_URL      the address phones use, put in the HTTPS certificate
  SARA_BACKEND_URL    the main backend on the Jetson, which understands speech
  SARA_BACKEND_TOKEN  its key
"""
import datetime
import hmac
import json
import math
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

try:
    import zbar  # only needed to read barcodes from phone photos
except ImportError:
    zbar = None

DB = os.environ.get("SARA_DB", "sara.db")
TOKEN = os.environ.get("SARA_TOKEN", "")
BACKEND = os.environ.get("SARA_BACKEND_URL", "").rstrip("/")
BACKEND_TOKEN = os.environ.get("SARA_BACKEND_TOKEN", "")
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


class ApiError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status


def connect():
    db = sqlite3.connect(DB, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def number(value, name, low=None, high=1000000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ApiError(400, name + " must be a number")
    if (low is not None and value < low) or abs(value) > high:
        raise ApiError(400, name + " is out of range")
    return round(value, 3)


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
    return [dict(r) for r in rows]


def clean_barcode(code):
    """EAN-8 or EAN-13 with a correct check digit; UPC-A becomes EAN-13."""
    if not isinstance(code, str) or not re.match(r"^([0-9]{8}|[0-9]{12,13})$", code):
        raise ApiError(400, "A barcode has 8, 12 or 13 digits")
    if len(code) == 12:
        code = "0" + code
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(code)))
    if total % 10:
        raise ApiError(400, "That number is not a valid barcode. Check the digits.")
    return code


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
            return look_up_barcode(db, None, symbol.data)
    return {"barcode": None}


def source(body):
    return "phone" if body.get("source") == "phone" else "touch"


def add_item(db, body):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
        raise ApiError(400, "Name must be 1 to 40 characters")
    name = " ".join(name.split())
    unit = body.get("unit")
    if unit not in UNITS:
        raise ApiError(400, "Unknown unit")
    category = str(body.get("category") or "Other")[:30]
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
    return [dict(r) for r in rows]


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


def relay_voice(_db, body):
    """Passes one recorded command (a WAV file) to the backend and returns what it understood."""
    if body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise ApiError(400, "Expected a WAV recording")
    if not BACKEND:
        raise ApiError(503, "The Jetson backend is not set up yet.")
    request = urllib.request.Request(BACKEND + "/voice", body, {
        "Content-Type": "audio/wav", "X-Sara-Token": BACKEND_TOKEN, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            answer = json.loads(response.read(100000).decode())
        return {"text": str(answer.get("text") or ""), "reply": str(answer.get("reply") or "")}
    except urllib.error.HTTPError as e:
        sys.stderr.write("backend voice: HTTP {}\n".format(e.code))
        raise ApiError(502, {401: "The Jetson backend refused SARA's key.",
                             403: "The Jetson backend refused SARA's key.",
                             404: "The Jetson backend can't understand speech yet.",
                             405: "The Jetson backend can't understand speech yet."}.get(
                                 e.code, "The Jetson backend could not process that. Try again."))
    except socket.timeout:
        raise ApiError(504, "The Jetson backend took too long. Try again.")
    except (OSError, ValueError, AttributeError) as e:
        sys.stderr.write("backend voice: {!r}\n".format(e))
        raise ApiError(502, "Can't reach the Jetson backend.")


def health(db, _body):
    return {"ok": True, "items": db.execute("SELECT COUNT(*) FROM products").fetchone()[0]}


ROUTES = [
    ("GET", r"/health", health),
    ("GET", r"/items", list_items),
    ("POST", r"/items", add_item),
    ("POST", r"/items/(\d+)/adjust", adjust_item),
    ("GET", r"/barcode/([0-9]{1,20})", look_up_barcode),
    ("POST", r"/scan/([0-9]{1,4})x([0-9]{1,4})", scan_picture),
    ("POST", r"/voice", relay_voice),
    ("GET", r"/shopping", list_shopping),
    ("POST", r"/shopping", add_shopping),
    ("POST", r"/shopping/(\d+)/done", finish_shopping),
]


RAW = (scan_picture, relay_voice)  # these take bytes, not JSON, and change nothing in the database


# The phone page holds no data or keys, so it needs no token.
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = {"/phone": ("phone.html", "text/html; charset=utf-8"),
         "/icon.png": ("icon.png", "image/png"),
         "/manifest.json": ("manifest.json", "application/manifest+json")}


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def do_GET(self):
        if self.path in PAGES:
            name, kind = PAGES[self.path]
            with open(os.path.join(HERE, name), "rb") as f:
                self.reply(200, kind, f.read())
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
        self.reply(status, "application/json", json.dumps(result).encode())

    def reply(self, status, kind, data):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; "
                         "style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self, method):
        if TOKEN and not hmac.compare_digest(
                self.headers.get("X-Sara-Token", "").encode(), TOKEN.encode()):
            raise ApiError(401, "Wrong or missing token")
        body = {}
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                raise ApiError(400, "Bad length")
            raw = self.path == "/voice" or self.path.startswith("/scan/")
            if not 0 <= length <= (4000000 if raw else 10000):
                raise ApiError(413, "Request too large")
            body = self.rfile.read(length)
            try:
                body = body if raw else json.loads(body.decode() or "{}")
            except ValueError:
                raise ApiError(400, "Invalid JSON")
            if not raw and not isinstance(body, dict):
                raise ApiError(400, "Expected a JSON object")
        for verb, pattern, func in ROUTES:
            match = re.match("^" + pattern + "$", self.path)
            if verb == method and match:
                db = connect()
                try:
                    db.execute("BEGIN IMMEDIATE" if method == "POST" and func not in RAW else "BEGIN")
                    result = func(db, body, *[g if func is look_up_barcode else int(g) for g in match.groups()])
                    db.execute("COMMIT")
                    return result
                finally:
                    db.close()  # rolls back if we did not commit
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
    print("SARA API on {}:{}, database {}".format(address[0], address[1], DB), flush=True)
    Server(address, Handler).serve_forever()


if __name__ == "__main__":
    main()
