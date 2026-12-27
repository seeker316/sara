#!/usr/bin/env python3
"""SARA touch screen, phase one. Draws straight to the panel (no desktop).

Settings (environment variables):
  SARA_API_URL  where the inventory API runs
  SARA_TOKEN    shared secret, if the API uses one
  SARA_CAM_URL, SARA_CAM_TOKEN  the ESP32 camera and its access key
"""
import base64
import datetime
import http.client
import io
import json
import os
import queue
import re
import signal
import socket
import threading
import time
import urllib.error
import urllib.request

import pygame
import segno
import zbar

import panel

API = os.environ.get("SARA_API_URL", "http://localhost:8080").rstrip("/")
TOKEN = os.environ.get("SARA_TOKEN", "")
CAM = os.environ.get("SARA_CAM_URL", "").rstrip("/")
CAM_TOKEN = os.environ.get("SARA_CAM_TOKEN", "")
PHONE_URL = os.environ.get("SARA_PHONE_URL", "")
HOST = os.environ.get("SARA_HOST_SOCKET", "/run/sara/host.sock")
PHOTO = (874, 656)
SCAN_LIMIT = 120
LIVE_LIMIT = 300  # seconds; live view warms up the camera and the Pi
W, H = 1280, 800
NAV = 208
REFRESH_SECONDS = 10

BG, PANEL, RAISED = (17, 24, 22), (25, 35, 32), (40, 54, 49)
TEXT, MUTED = (240, 238, 228), (158, 172, 164)
ACCENT, ON_ACCENT, WARN = (240, 178, 62), (30, 22, 6), (240, 122, 98)

CATEGORIES = ["Vegetables", "Fruit", "Dairy", "Drinks", "Grains", "Spices", "Snacks", "Household", "Other"]
STEPS = {"pcs": 1, "kg": 0.5, "g": 100, "L": 0.5, "ml": 100}
SHELF = [("No expiry", None), ("3 days", 3), ("1 week", 7), ("1 month", 30), ("6 months", 180)]
KEYS = ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"]
SYMBOLS = ["1234567890", "@#$%&*-_+=", "!?.,:;/\\|~", "()[]{}<>^", "'\"`"]
ROWS_PER_PAGE = 6
BRAND = "Dynamic Labs"
SPLASH_SECONDS = 3


class ApiError(Exception):
    pass


def call(path, body=None, timeout=20):
    request = urllib.request.Request(
        API + path, None if body is None else json.dumps(body).encode(),
        {"Content-Type": "application/json", "X-Sara-Token": TOKEN})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read())["error"]
        except (ValueError, KeyError, TypeError):
            message = "Server error {}".format(e.code)
        raise ApiError(message)


def send_voice(audio):
    """Sends a recording through the inventory server to the Jetson backend."""
    request = urllib.request.Request(API + "/voice", audio,
                                     {"Content-Type": "audio/wav", "X-Sara-Token": TOKEN})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read())["error"]
        except (ValueError, KeyError, TypeError):
            message = "Server error {}".format(e.code)
        raise ApiError(message)
    except (OSError, ValueError):
        raise ApiError("Can't reach the inventory server.")


def host(action, wait=30, **values):
    """Asks the service on the Pi itself (host/sara_host.py) to do something."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(wait)
            s.connect(HOST)
            s.sendall(json.dumps(dict(values, action=action)).encode() + b"\n")
            with s.makefile("rb") as answer:
                reply = json.loads(answer.readline())
    except (FileNotFoundError, ConnectionRefusedError):
        raise ApiError("SARA's Pi service is not running. Run update.sh on the Pi.")
    except socket.timeout:
        raise ApiError("That took too long. Try again.")
    if "error" in reply:
        raise ApiError(reply["error"])
    return reply


def brand_mark(height):
    """The Dynamic Labs mark: a letter D with speed lines. Drawn large, then smoothed."""
    big = pygame.Surface((520, 400), pygame.SRCALPHA)
    pygame.draw.rect(big, ACCENT, (180, 0, 140, 400))
    pygame.draw.circle(big, ACCENT, (320, 200), 200, draw_top_right=True, draw_bottom_right=True)
    clear = (0, 0, 0, 0)
    pygame.draw.rect(big, clear, (260, 80, 60, 240))
    pygame.draw.circle(big, clear, (320, 200), 120, draw_top_right=True, draw_bottom_right=True)
    for y, left in ((0, 60), (160, 0), (320, 100)):
        pygame.draw.rect(big, ACCENT, (left, y, 180 - left, 80), border_top_left_radius=40,
                         border_bottom_left_radius=40)
    for y in (80, 240):
        pygame.draw.rect(big, clear, (180, y, 80, 80))
    return pygame.transform.smoothscale(big, (height * 520 // 400, height))


# The reader also accepts short UPC-E codes, which blurred bars often imitate. They come out in
# this pattern of zeros, so a camera reading like it is ignored. Typing such a number still works.
SHORT_CODE = re.compile(r"0[01](\d\d[012]0{4}\d{3}|\d{3}0{5}\d\d|\d{4}0{5}\d|\d{5}0{4}[5-9])\d")


def read_barcode(picture):
    """The first EAN or UPC number in a picture, or None."""
    scanner = zbar.ImageScanner()
    scanner.parse_config("disable")
    for kind in ("ean13", "ean8"):  # UPC-A arrives as EAN-13 with a leading 0
        scanner.parse_config(kind + ".enable")
    # The green channel is close enough to brightness, and quick to pick out.
    image = zbar.Image(*picture.get_size(), "Y800", pygame.image.tobytes(picture, "RGB")[1::3])
    scanner.scan(image)
    return next((s.data for s in image if not SHORT_CODE.fullmatch(s.data)), None)


def amount(value, unit):
    return "{:g} {}".format(round(value, 3), unit)


class App:
    def __init__(self, output=None):
        os.environ["SDL_VIDEODRIVER"] = "dummy"  # pygame only draws; panel.py shows the result
        pygame.display.init()
        pygame.font.init()
        self.screen = pygame.display.set_mode((W, H))
        self.output = output
        if output:
            masks = {16: (0xF800, 0x07E0, 0x001F, 0), 32: (0xFF0000, 0xFF00, 0xFF, 0)}[output.bits]
            self.frame = pygame.Surface((output.width, output.height), 0, output.bits, masks)
        self.fonts = {}
        self.mark, self.big_mark = brand_mark(22), brand_mark(150)
        self.splash_until = time.monotonic() + SPLASH_SECONDS
        self.wake = pygame.event.custom_type()
        self.jobs = queue.Queue()
        self.running = True
        self.page, self.offset, self.category = "Home", 0, "All"
        self.items, self.shopping = [], []
        self.online, self.problem = None, ""  # None until the first reply
        self.toast, self.toast_until = "", 0
        self.hits, self.dots = [], []
        self.photo, self.photo_time, self.photo_busy, self.light = None, "", False, False
        self.live = None  # the running live view or scan, or None
        self.code, self.looking, self.qr = "", False, None
        self.busy = ""  # what the Pi service is doing now
        self.wifi, self.network, self.password, self.keys = {}, None, "", "abc"
        self.devices, self.level = None, None
        self.turn = None  # the spoken command in progress; set its event to drop it
        self.talk = {"state": "idle"}
        self.reset_form()
        self.wake_word = {"on": False, "state": "", "message": ""}
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.wait_for_wake_word, daemon=True).start()

    # ---- talking to the API (background thread, so touch never freezes) ----
    def worker(self):
        while True:
            try:
                job = self.jobs.get(timeout=REFRESH_SECONDS)
            except queue.Empty:
                job = None
            result = {}
            try:
                if job:
                    path, body, message = job
                    result["toast"] = call(path, body).get("message") or message
                    result["done"] = path
            except ApiError as e:
                result["toast"] = str(e)
            except (OSError, ValueError):
                result["toast"] = "Not saved. Can't reach the inventory server."
            try:
                result["items"], result["shopping"] = call("/items"), call("/shopping")
                result["online"], result["problem"] = True, ""
            except ApiError as e:
                result["online"], result["problem"] = False, str(e)
            except (OSError, ValueError):
                result["online"], result["problem"] = False, "Can't reach the inventory server."
            try:
                pygame.event.post(pygame.event.Event(self.wake, result=result))
            except pygame.error:
                return  # the window has closed

    # ---- the Pi's own settings: Wi-Fi, Bluetooth and sound ----
    def ask_host(self, busy, action, wait=30, then="", **values):
        if self.busy:
            return
        self.busy = busy

        def work():
            try:
                result = {"host": host(action, wait, **values), "action": action, "toast": then}
            except ApiError as e:
                result = {"host": {}, "action": action, "toast": str(e), "failed": True}
            except (OSError, ValueError):
                result = {"host": {}, "action": action, "toast": "The Pi could not do that. Try again.",
                          "failed": True}
            self.post(result)
        threading.Thread(target=work, daemon=True).start()

    def receive_host(self, result):
        reply, action = result["host"], result["action"]
        self.busy = ""
        if result["toast"]:
            self.show_toast(result["toast"])
        if "network" in reply:
            self.wifi.update(reply)
        if "devices" in reply:
            self.devices = reply["devices"]
        if result.get("failed"):
            return
        if action == "wifi_join":
            self.password = ""
            if self.page == "Password":
                self.go("Wifi")
                self.show_toast(result["toast"])
        elif action == "sound_record":
            self.level = reply["level"]
            self.ask_host("Playing it back", "sound_replay")

    def open_wifi(self):
        self.go("Wifi")
        self.ask_host("Looking for networks", "wifi_list", 45)

    def open_sound(self):
        self.go("Sound")
        self.ask_host("Checking Bluetooth", "bluetooth_state")

    def choose_network(self, network):
        self.network, self.password, self.keys = network, "", "abc"
        self.go("Password")

    def join(self):
        self.ask_host("Joining " + self.network["name"], "wifi_join", 170,
                      "Connected to " + self.network["name"], name=self.network["name"],
                      password=self.password)

    def save_on_camera(self):
        body = "{}\n{}".format(self.network["name"], self.password).encode()
        self.busy = "Saving on the camera"

        def work():
            with self.camera("/wifi", body=body):
                return {"wifi_saved": True}
        self.in_background(work)

    # ---- the wake word: the service on the Pi listens for "Hey Sara" ----
    def wait_for_wake_word(self):
        known = None
        while True:
            try:
                now = host("wake_wait", 40, **{k: known[k] for k in ("calls", "state", "message")} if known else {})
                called = bool(known) and now["calls"] > known["calls"]
                known = now
            except (ApiError, OSError, ValueError, KeyError):
                known, now, called = None, {"on": False, "state": "", "message": ""}, False
            try:
                pygame.event.post(pygame.event.Event(self.wake, camera={"wake_word": now, "called": called}))
            except pygame.error:
                return  # the window has closed
            if not known:
                time.sleep(5)

    def switch_wake_word(self):
        self.ask_host("", "wake_set", on=not self.wake_word["on"])

    # ---- Talk ----
    def start_talk(self, called=False):
        """called: someone said "Hey Sara", so the microphone is already recording."""
        if self.turn or self.busy:
            return
        self.go("Talk")
        self.stop_live()
        turn = self.turn = threading.Event()
        self.talk = {"state": "listening" if called else "starting"}

        def work():
            try:
                if not called:
                    host("voice_start", 20)
                if turn.is_set():
                    host("voice_stop", 5)
                    return
                self.post({"turn": turn, "talk": {"state": "listening"}})
                audio = base64.b64decode(host("voice_finish", 40)["audio"])
                if turn.is_set():
                    return
                self.post({"turn": turn, "talk": {"state": "thinking"}})
                answer = send_voice(audio)
                if not answer["text"]:
                    raise ApiError("I didn't catch that. Try again.")
                answer.update(state="answer", asked_at=time.monotonic())
                if called and answer["pending"]:  # hands-free: the yes or no can be spoken straight away
                    answer = self.hear_decision(turn, answer)
                self.post({"turn": turn, "talk": answer})
            except ApiError as e:
                self.post({"turn": turn, "talk": {"state": "problem", "reply": str(e)}})
            except (OSError, ValueError, KeyError):
                self.post({"turn": turn, "talk": {"state": "problem", "reply": "That did not work. Try again."}})
        threading.Thread(target=work, daemon=True).start()

    def hear_decision(self, turn, question):
        """Listens once for yes or no. If nothing is said, the question stays, with its buttons."""
        self.post({"turn": turn, "talk": dict(question, hearing="Getting the microphone ready")})
        try:
            host("voice_start", 20)
            if turn.is_set():
                host("voice_stop", 5)
                return question
            self.post({"turn": turn, "talk": dict(question, hearing="Listening for yes or no")})
            audio = base64.b64decode(host("voice_finish", 40)["audio"])
        except (ApiError, OSError, ValueError, KeyError):
            return question
        if turn.is_set():
            return question
        self.post({"turn": turn, "talk": {"state": "thinking"}})
        answer = send_voice(audio)
        return dict(answer, state="answer", asked_at=time.monotonic()) if answer["text"] else question

    def decide_talk(self, decision):
        """Yes or No was tapped for the command SARA is waiting on."""
        command_id, said = self.talk.get("command_id"), self.talk.get("text", "")
        if not self.talk.get("pending"):
            return
        self.drop_talk()  # it may still be listening for a spoken answer
        turn = self.turn = threading.Event()
        self.talk = {"state": "answer", "text": said, "reply": "One moment"}

        def work():
            try:
                result = call("/voice/{}/{}".format(command_id, decision), {}, timeout=25)
                self.post({"turn": turn, "talk": {"state": "answer", "text": said, "reply": result["reply"]}})
            except ApiError as e:
                self.post({"turn": turn, "talk": {"state": "problem", "reply": str(e)}})
            except (OSError, ValueError, KeyError):
                self.post({"turn": turn, "talk": {"state": "problem", "reply": "That did not work. Try again."}})
        threading.Thread(target=work, daemon=True).start()

    def stop_recording(self):
        def work():
            try:
                host("voice_stop", 5)
            except (ApiError, OSError, ValueError):
                pass  # it stops by itself after a few seconds
        threading.Thread(target=work, daemon=True).start()

    def drop_talk(self):
        if self.turn:
            self.turn.set()
            self.turn = None
            if self.talk["state"] in ("starting", "listening") or self.talk.get("hearing"):
                self.stop_recording()
        self.talk = {"state": "idle"}

    def receive_talk(self, result):
        if result["turn"] is not self.turn:
            return  # cancelled
        self.talk = result["talk"]
        if self.talk["state"] in ("answer", "problem") and not self.talk.get("hearing"):
            self.turn = None
            self.jobs.put(None)  # show any change to the inventory now

    # ---- camera (each request has its own thread, so it never holds up the inventory) ----
    def camera(self, path, port="", body=None):
        request = urllib.request.Request(CAM + port + path, body, {"X-Sara-Token": CAM_TOKEN})
        return urllib.request.urlopen(request, timeout=10)

    @staticmethod
    def picture(data, expected):
        if len(data) != int(expected or -1):
            raise pygame.error("incomplete photo")
        photo = pygame.image.load(io.BytesIO(data), "photo.jpg")
        fit = photo.get_rect().fit(pygame.Rect((0, 0), PHOTO))  # keeps the shape: 5:4 live, 4:3 photos
        framed = pygame.Surface(PHOTO)
        framed.blit(pygame.transform.smoothscale(photo, fit.size), fit)
        return framed

    def in_background(self, work, *args):
        def run():
            try:
                self.post(work(*args))
            except ApiError as e:
                self.post({"error": str(e)}, args)
            except urllib.error.HTTPError as e:
                self.post({"error": {401: "The camera refused its key.",
                                     404: "The camera needs its new software for this."}.get(
                                         e.code, "The camera could not do that. Try again.")}, args)
            except pygame.error:
                self.post({"error": "The photo arrived damaged. Try again."}, args)
            except (OSError, ValueError, http.client.HTTPException):
                self.post({"error": "Can't reach the camera. Check its power and Wi-Fi."}, args)
        threading.Thread(target=run, daemon=True).start()

    def post(self, result, args=()):
        if "error" in result and args and isinstance(args[0], threading.Event):
            result["live"] = args[0]
        try:
            pygame.event.post(pygame.event.Event(self.wake, camera=result))
        except pygame.error:
            pass  # the window has closed

    def take_photo(self):
        self.stop_live()
        self.photo_busy = True

        def work():
            with self.camera("/capture") as response:
                return {"photo": self.picture(response.read(2000000),
                                              response.headers.get("Content-Length"))}
        self.in_background(work)

    def set_light(self, on):
        def work():
            with self.camera("/light?on={:d}".format(on), body=b""):
                return {"light": on}
        self.in_background(work)

    def start_live(self):
        self.live = threading.Event()  # set it to stop the stream
        self.in_background(self.watch, self.live)

    def stop_live(self):
        if self.live:
            self.live.set()
            self.live = None

    def frames(self, stop, path):
        """The JPEG frames of a live stream, one by one."""
        with self.camera(path, ":81") as response:
            while not stop.is_set():
                size, line = None, response.readline(200)
                while line.strip():  # part headers end with an empty line
                    if line.lower().startswith(b"content-length:"):
                        size = int(line.split(b":")[1])
                    line = response.readline(200)
                if not line:
                    raise OSError("stream ended")
                if size:
                    if not 0 < size < 1000000:
                        raise ValueError("bad frame size")
                    data = response.read(size)
                    if len(data) != size:
                        raise OSError("stream ended")
                    yield data

    def watch(self, stop):
        end = time.monotonic() + LIVE_LIMIT
        for data in self.frames(stop, "/stream?size=sxga"):
            if time.monotonic() > end:
                raise ApiError("Live view stopped after 5 minutes.")
            frame = self.picture(data, len(data))
            if not stop.is_set():
                self.post({"frame": frame, "live": stop})
        return {}

    # ---- barcodes ----
    def start_scan(self):
        self.go("Scan")
        self.photo = None
        self.live = threading.Event()
        self.in_background(self.scan, self.live)

    def scan(self, stop):
        """Shows steady video while a second thread looks for a barcode in the newest frame."""
        end, failures = time.monotonic() + SCAN_LIMIT, 0
        newest, found = queue.Queue(1), queue.Queue()
        done = threading.Event()

        def search():
            seen = {}
            while not (stop.is_set() or done.is_set()):
                try:
                    code = read_barcode(newest.get(timeout=1))
                except queue.Empty:
                    continue
                if code:
                    seen[code] = seen.get(code, 0) + 1
                    if seen[code] == 2:  # two frames must agree, so a misread never counts
                        found.put(code)
                        return
        threading.Thread(target=search, daemon=True).start()
        try:
            while not stop.is_set():
                try:
                    for data in self.frames(stop, "/stream?size=svga"):
                        if not found.empty():
                            break
                        if time.monotonic() > end:
                            raise ApiError("No barcode found. Try again, or type the number.")
                        picture = pygame.image.load(io.BytesIO(data), "frame.jpg")
                        failures = 0
                        if newest.empty():
                            newest.put(picture)
                        self.post({"frame": pygame.transform.scale(picture, PHOTO), "live": stop})
                except (OSError, ValueError, http.client.HTTPException, pygame.error) as e:
                    failures += 1  # the camera may just be restarting
                    if failures >= 5 or getattr(e, "code", None) == 401:
                        raise
                    stop.wait(2)
                    continue
                if not found.empty():
                    self.post({"looking": True, "live": stop})
                    return dict(self.look_up(found.get()), live=stop)
        finally:
            done.set()
        return {}

    @staticmethod
    def look_up(code):
        try:
            return {"scanned": call("/barcode/" + code, timeout=45)}
        except (OSError, ValueError):
            raise ApiError("Can't reach the inventory server.")

    def look_up_typed(self):
        self.looking = True
        self.in_background(self.look_up, self.code)

    def fill_form(self, found):
        self.reset_form()
        days = [d for _, d in SHELF]
        self.set(barcode=found["barcode"], name=found.get("name", ""))
        if found.get("category") in CATEGORIES:
            self.set(category=found["category"])
        if found["known"]:
            self.set(unit=found["unit"], quantity=STEPS.get(found["unit"], 1),
                     shelf=days.index(found["shelf_life_days"]) if found["shelf_life_days"] in days else 0)
        if found.get("pack_unit") in STEPS:  # one pack, such as 250 g
            self.set(unit=found["pack_unit"], quantity=found["pack"])
        self.go("Add")
        if found["known"]:
            self.show_toast("You have {} of {}.".format(amount(found["quantity"], found["unit"]),
                                                       found["name"]))
        elif found.get("name"):
            self.show_toast("Found online. Check the details, then save.")
        else:
            self.show_toast("New barcode. Type a name for it.")

    def receive_camera(self, result):
        if "wake_word" in result:
            self.wake_word = result["wake_word"]
            if result["called"]:
                self.start_talk(called=True)
            return
        if "talk" in result:
            self.receive_talk(result)
            return
        if "host" in result:
            self.receive_host(result)
            return
        if "wifi_saved" in result:
            self.busy = ""
            self.show_toast("The camera will also try this Wi-Fi from now on.")
            return
        if "live" in result and result["live"] is not self.live:
            return  # left over from a live view that was already stopped
        if "frame" in result:
            self.photo, self.photo_time = result["frame"], ""
        elif "looking" in result:
            self.looking = True
        elif "scanned" in result:
            self.looking = False
            if self.page in ("Scan", "Number"):
                self.stop_live()
                self.fill_form(result["scanned"])
        elif "photo" in result:
            self.photo_busy = False
            self.photo, self.photo_time = result["photo"], datetime.datetime.now().strftime("%H:%M:%S")
        elif "light" in result:
            self.light = result["light"]
        elif "error" in result:
            self.photo_busy = self.looking = False
            if self.busy == "Saving on the camera":
                self.busy = ""
            self.stop_live()
            self.show_toast(result["error"])

    def send(self, path, body, message):
        self.jobs.put((path, body, message))

    def receive(self, result):
        self.online, self.problem = result["online"], result["problem"]
        if self.online:
            self.items, self.shopping = result["items"], result["shopping"]
        if result.get("done") == "/items" and self.page == "Add":
            self.reset_form()
            self.go("Inventory")
        if result.get("toast"):
            self.show_toast(result["toast"])

    def show_toast(self, text):
        self.toast, self.toast_until = text, time.monotonic() + 3.5

    # ---- drawing helpers ----
    def text(self, s, x, y, size=26, color=TEXT, bold=False, anchor="topleft", width=None):
        key = (size, bold)
        if key not in self.fonts:
            name = "Lato-Bold.ttf" if bold else "Lato-Regular.ttf"
            self.fonts[key] = pygame.font.Font("/usr/share/fonts/truetype/lato/" + name, size)
        font = self.fonts[key]
        if width and font.size(s)[0] > width:
            while s and font.size(s + "…")[0] > width:
                s = s[:-1]
            s = s.rstrip() + "…"
        image = font.render(s, True, color)
        self.screen.blit(image, image.get_rect(**{anchor: (x, y)}))

    def button(self, rect, label, action, on=False, size=24, enabled=True):
        rect = pygame.Rect(rect)
        pygame.draw.rect(self.screen, ACCENT if on else RAISED, rect, border_radius=10)
        color = ON_ACCENT if on else (TEXT if enabled else MUTED)
        self.text(label, *rect.center, size=size, color=color, bold=on, anchor="center",
                  width=rect.w - 12)
        if enabled:
            self.hits.append((rect, action))

    def draw(self):
        self.hits = []
        self.screen.fill(BG)
        if time.monotonic() < self.splash_until:
            self.screen.blit(self.big_mark, self.big_mark.get_rect(center=(W // 2, 280)))
            self.text(BRAND, W // 2, 430, 72, TEXT, True, "center")
            self.text("SARA home assistant", W // 2, 500, 30, MUTED, anchor="center")
            self.show()
            return
        pygame.draw.rect(self.screen, PANEL, (0, 0, NAV, H))
        self.text("SARA", 28, 18, 40, TEXT, True)
        self.screen.blit(self.mark, (28, 73))
        self.text(BRAND, 64, 84, 20, ACCENT, True, "midleft")
        for i, name in enumerate(["Home", "Inventory", "Shopping", "Camera", "Status"]):
            active = name == self.page or (name == "Status" and self.page in ("Phone", "Wifi", "Password", "Sound")) or (name == "Inventory" and self.page in ("Add", "Scan", "Number"))
            self.button((16, 116 + i * 84, NAV - 32, 68), name, lambda n=name: self.go(n), active)
        pygame.draw.rect(self.screen, ACCENT, (16, 600, NAV - 32, 96), border_radius=10)
        self.text("Talk", NAV // 2, 648, 34, ON_ACCENT, True, "center")
        self.hits.append((pygame.Rect(16, 600, NAV - 32, 96), self.start_talk))
        if self.wake_word["state"] == "listening":
            self.text("Say \"Hey Sara\"", NAV // 2, 720, 20, ACCENT, anchor="center")
        label, color = {None: ("Connecting", MUTED), True: ("Connected", MUTED),
                        False: ("Offline", WARN)}[self.online]
        self.text(label, 32, H - 52, 22, color)
        getattr(self, "page_" + self.page.lower())(NAV + 40, W - NAV - 80)
        if self.toast and time.monotonic() < self.toast_until:
            box = pygame.Rect(NAV + 40, H - 92, W - NAV - 80, 64)
            pygame.draw.rect(self.screen, TEXT, box, border_radius=10)
            self.text(self.toast, box.x + 24, box.centery, 24, BG, True, "midleft", box.w - 48)
            # A tap on the message only dismisses it, never the button underneath.
            self.hits.append((box, lambda: self.show_toast("")))
        self.show()

    def show(self):
        if self.output:
            self.frame.blit(self.screen, (0, 0))
            self.output.show(self.frame.get_buffer().raw, self.frame.get_pitch())

    def go(self, page):
        if page != self.page:
            self.drop_talk()
            self.stop_live()
            self.looking = False
            if self.light and page not in ("Camera", "Scan"):
                self.set_light(False)
        self.page, self.offset, self.dots, self.toast = page, 0, [], ""

    def empty(self, x, y, text):
        if self.online is False and not self.items:
            text = "Can't reach the inventory server. Trying again."
        elif self.online is None:
            text = "Connecting to the inventory server."
        self.text(text, x, y, 26, MUTED)

    def expiring(self):
        limit = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()
        soon = [i for i in self.items if i["expires_on"] and i["expires_on"] <= limit]
        return sorted(soon, key=lambda i: i["expires_on"])

    @staticmethod
    def expiry(item):
        if not item["expires_on"]:
            return "", MUTED
        days = (datetime.date.fromisoformat(item["expires_on"]) - datetime.date.today()).days
        if days < 0:
            return "Expired", WARN
        if days < 2:
            return ("Expires today", "Expires tomorrow")[days], WARN
        return "{} days left".format(days), ACCENT if days <= 5 else MUTED

    def pager(self, x, w, total):
        pages = max(1, -(-total // ROWS_PER_PAGE))
        self.offset = min(self.offset, pages - 1)
        if pages > 1:
            def move(by):
                self.offset += by
            self.button((x, H - 88, 150, 60), "Previous", lambda: move(-1), enabled=self.offset > 0)
            self.text("{} of {}".format(self.offset + 1, pages), x + w // 2, H - 58, 24, MUTED,
                      anchor="center")
            self.button((x + w - 150, H - 88, 150, 60), "Next", lambda: move(1),
                        enabled=self.offset < pages - 1)
        start = self.offset * ROWS_PER_PAGE
        return slice(start, start + ROWS_PER_PAGE)

    def paragraph(self, s, x, y, width, size, color, lines=3, bold=False):
        """Wraps text; returns the y below it."""
        self.text("", x, y, size, color, bold)  # loads the font
        font, rows = self.fonts[(size, bold)], [""]
        for word in s.split():
            longer = (rows[-1] + " " + word).strip()
            if font.size(longer)[0] <= width or not rows[-1]:
                rows[-1] = longer
            else:
                rows.append(word)
        if len(rows) > lines:
            rows = rows[:lines - 1] + [" ".join(rows[lines - 1:])]
        for row in rows:
            self.text(row, x, y, size, color, bold, width=width)
            y += int(size * 1.35)
        return y

    # ---- pages ----
    def page_talk(self, x, w):
        state = self.talk["state"]
        self.text("Talk to SARA", x, 32, 40, TEXT, True)
        title, hint = {
            "idle": ("Say \"Hey Sara\", or tap Talk" if self.wake_word["state"] == "listening"
                     else "Tap Talk to start", "Try \"add two litres of milk\" or \"what expires soon?\""),
            "starting": ("Getting the microphone ready", "Wait a moment before you speak."),
            "listening": ("Listening. Speak now.", "SARA stops by itself when you finish."),
            "thinking": ("Working it out", "Sending what you said to the Jetson."),
            "answer": ("You said", ""), "problem": ("That didn't work", "")}[state]
        if state == "listening":
            pygame.draw.circle(self.screen, ACCENT, (x + 26, 226), 22)
        self.text(title, x + (68 if state == "listening" else 0), 196, 44,
                  WARN if state == "problem" else TEXT, True)
        self.text(hint, x, 270, 28, MUTED)
        if state == "answer":
            pending = self.talk.get("pending")
            y = self.paragraph(self.talk["text"], x, 262, w, 34, TEXT, 2 if pending else 3)
            english, said = self.talk.get("english", ""), self.talk["text"]
            if not self.talk["reply"] and english.lower().strip(" .") not in ("", said.lower().strip(" .")):
                y = self.paragraph("In English: " + english, x, y + 8, w, 26, MUTED)
            if self.talk["reply"]:
                self.text("SARA", x, y + 30, 26, ACCENT, True)
                self.paragraph(self.talk["reply"], x, y + 72, w, 34, TEXT, 3 if pending else 6)
            if pending:
                # The backend drops the question after 2 minutes.
                if time.monotonic() - self.talk["asked_at"] < 110:
                    if self.talk.get("hearing"):
                        self.text(self.talk["hearing"], x, 720, 24, ACCENT)
                    self.button((x, 600, 300, 96), "Yes, do it", lambda: self.decide_talk("confirm"), True, 30)
                    self.button((x + 320, 600, 240, 96), "No", lambda: self.decide_talk("cancel"), size=30)
                else:
                    self.text("Nothing was changed. To do it now, say it again.", x, 630, 26, MUTED)
        elif state == "problem":
            self.paragraph(self.talk["reply"], x, 266, w, 32, TEXT)
        if state == "listening":
            self.button((x, 600, 300, 96), "I'm done", self.stop_recording, True, 30)
        if state in ("starting", "listening", "thinking"):
            self.button((x + w - 240, 600, 240, 96), "Cancel", self.drop_talk, size=28)

    def page_home(self, x, w):
        now = datetime.datetime.now()
        self.text(now.strftime("%H:%M"), x, 24, 104, TEXT, True)
        self.text(now.strftime("%A, %-d %B"), x + 4, 152, 28, MUTED)
        out = sum(1 for i in self.items if i["quantity"] <= 0)
        for i, (value, label) in enumerate([(len(self.items) - out, "in stock"), (out, "run out"),
                                            (len(self.shopping), "to buy")]):
            cx = x + w - 450 + i * 150
            self.text(str(value) if self.items or self.online else "–", cx + 75, 86, 56, TEXT, True,
                      "center")
            self.text(label, cx + 75, 142, 24, MUTED, anchor="center")
        self.text("Use these first", x, 236, 32, TEXT, True)
        soon = self.expiring()
        if not soon:
            self.empty(x, 296, "Nothing expires in the next 5 days." if self.items
                       else "No items yet. Add your first one.")
        for i, item in enumerate(soon[:5]):
            y = 292 + i * 72
            pygame.draw.line(self.screen, RAISED, (x, y + 64), (x + w, y + 64))
            self.text(item["name"], x, y + 16, 28, width=440)
            self.text(amount(item["quantity"], item["unit"]), x + 480, y + 18, 26, MUTED)
            label, color = self.expiry(item)
            self.text(label, x + w, y + 18, 26, color, anchor="topright")
        self.button((x, H - 100, 240, 72), "Scan barcode", self.start_scan, bool(CAM), 26, bool(CAM))
        self.button((x + 256, H - 100, 240, 72), "Add an item", self.add_by_hand, size=26)

    def page_inventory(self, x, w):
        self.text("Inventory", x, 32, 40, TEXT, True)
        self.button((x + w - 416, 28, 200, 64), "Add an item", self.add_by_hand)
        self.button((x + w - 200, 28, 200, 64), "Scan barcode", self.start_scan, bool(CAM),
                    enabled=bool(CAM))
        names = ["All"] + [c for c in CATEGORIES if any(i["category"] == c for i in self.items)]
        if self.category not in names:
            self.category = "All"
        bw = min(140, (w - 8 * (len(names) - 1)) // len(names))

        def choose(name):
            self.category, self.offset = name, 0
        if len(names) > 1:
            for i, name in enumerate(names):
                self.button((x + i * (bw + 8), 112, bw, 56), name, lambda n=name: choose(n),
                            name == self.category, 17)
        rows = [i for i in self.items if self.category in ("All", i["category"])]
        if not rows:
            self.empty(x, 200, "No items yet. Add your first one.")
        for n, item in enumerate(rows[self.pager(x, w, len(rows))]):
            y, step = 186 + n * 84, STEPS.get(item["unit"], 1)
            path = "/items/{}/adjust".format(item["id"])
            pygame.draw.line(self.screen, RAISED, (x, y + 78), (x + w, y + 78))
            self.text(item["name"], x, y + 8, 28, width=350)
            label, color = self.expiry(item)
            self.text(label or item["category"], x, y + 44, 21, color)
            empty = item["quantity"] <= 0
            self.button((x + 380, y + 6, 72, 64), "−",
                        lambda p=path, s=step, i=item: self.send(p, {"delta": -s, "unit": i["unit"]}, i["name"] + " updated"),
                        size=36, enabled=not empty)
            self.text("Out" if empty else amount(item["quantity"], item["unit"]), x + 542, y + 38, 28,
                      WARN if empty else TEXT, True, "center", 164)
            self.button((x + 632, y + 6, 72, 64), "+",
                        lambda p=path, s=step, i=item: self.send(p, {"delta": s, "unit": i["unit"]}, i["name"] + " updated"),
                        size=36)
            self.button((x + w - 220, y + 6, 220, 64),
                        "On the list" if item["on_list"] else "Add to shopping",
                        lambda i=item: self.send("/shopping", {"product_id": i["id"]},
                                                 i["name"] + " added to shopping"),
                        enabled=not item["on_list"], size=22)

    def page_shopping(self, x, w):
        self.text("Shopping", x, 32, 40, TEXT, True)
        if not self.shopping:
            self.empty(x, 200, "Nothing to buy. Add items from Inventory.")
        for n, entry in enumerate(self.shopping[self.pager(x, w, len(self.shopping))]):
            y = 126 + n * 84
            pygame.draw.line(self.screen, RAISED, (x, y + 78), (x + w, y + 78))
            self.text(entry["name"], x, y + 8, 28, width=600)
            self.text(entry["category"], x, y + 44, 21, MUTED)
            self.button((x + w - 220, y + 6, 220, 64), "Remove",
                        lambda e=entry: self.send("/shopping/{}/done".format(e["id"]), {},
                                                  e["name"] + " removed"))

    def page_camera(self, x, w):
        self.text("Camera", x, 32, 40, TEXT, True)
        box = pygame.Rect((x, 112), PHOTO)
        pygame.draw.rect(self.screen, PANEL, box)
        if self.photo:
            self.screen.blit(self.photo, box)
            self.text("Live" if self.live else "Taken at " + self.photo_time if self.photo_time
                      else "Paused", x + 170, 46, 24, MUTED)
        else:
            self.text("Taking a photo" if self.photo_busy else "Starting live view" if self.live
                      else "No photo yet" if CAM
                      else "The camera is not set up", *box.center, 26, MUTED, anchor="center")

        ready = bool(CAM) and not self.photo_busy
        self.button((x + w - 552, 28, 164, 64), "Light on" if self.light else "Light off",
                    lambda: self.set_light(not self.light), self.light, enabled=ready)
        self.button((x + w - 376, 28, 164, 64), "Stop live" if self.live else "Live view",
                    self.stop_live if self.live else self.start_live, bool(self.live), enabled=ready)
        self.button((x + w - 200, 28, 200, 64), "Wait" if self.photo_busy else "Take photo",
                    self.take_photo, ready, enabled=ready)

    def page_scan(self, x, w):
        self.text("Scan barcode", x, 32, 40, TEXT, True)
        box = pygame.Rect((x, 112), PHOTO)
        pygame.draw.rect(self.screen, PANEL, box)
        if self.photo:
            self.screen.blit(self.photo, box)
        else:
            self.text("Starting the camera" if self.live else "Scanning stopped", *box.center, 26, MUTED,
                      anchor="center")
        hint = "Got it. Looking up the item." if self.looking else \
            "Hold the barcode flat and steady, filling about half the picture."
        strip = pygame.Rect(box.x, box.bottom - 52, box.w, 52)
        pygame.draw.rect(self.screen, BG, strip)
        self.text(hint, strip.x + 20, strip.centery, 24, ACCENT if self.looking else TEXT, anchor="midleft")
        self.button((x + w - 552, 28, 164, 64), "Light on" if self.light else "Light off",
                    lambda: self.set_light(not self.light), self.light)
        self.button((x + w - 376, 28, 164, 64), "Type number", self.type_number)
        if self.live:
            self.button((x + w - 200, 28, 200, 64), "Cancel", lambda: self.go("Inventory"))
        else:
            self.button((x + w - 200, 28, 200, 64), "Scan again", self.start_scan, True)

    def type_number(self):
        self.code = ""
        self.go("Number")

    def page_number(self, x, w):
        self.text("Type the barcode number", x, 32, 40, TEXT, True)
        self.button((x + w - 200, 28, 200, 64), "Cancel", lambda: self.go("Inventory"))
        field = pygame.Rect(x, 124, w, 80)
        pygame.draw.rect(self.screen, PANEL, field, border_radius=10)
        pygame.draw.rect(self.screen, ACCENT, field, 2, 10)
        self.text(self.code or "All the digits under the bars", field.x + 24, field.centery, 38,
                  TEXT if self.code else MUTED, anchor="midleft")

        def press(digit):
            self.code = (self.code + digit)[:13]

        def delete():
            self.code = self.code[:-1]
        for i, key in enumerate("123456789"):
            self.button((x + i % 3 * 216, 232 + i // 3 * 112, 200, 96), key, lambda k=key: press(k), size=40)
        self.button((x, 568, 200, 96), "Delete", delete, size=28)
        self.button((x + 216, 568, 200, 96), "0", lambda: press("0"), size=40)
        ready = len(self.code) in (8, 12, 13) and not self.looking
        self.button((x + 664, 568, w - 664, 96), "Looking" if self.looking else "Find item",
                    self.look_up_typed, ready, 30, ready)

    def page_status(self, x, w):
        self.text("Status", x, 32, 40, TEXT, True)
        state = {None: "Connecting", True: "Connected", False: "Can't connect"}[self.online]
        self.text("Inventory server", x, 108, 24, MUTED)
        self.text(self.problem or state, x + 240, 108, 24, width=w - 240)
        for i, (label, action, ready) in enumerate([
                ("Wi-Fi", self.open_wifi, True), ("Speaker and mic", self.open_sound, True),
                ("Connect a phone", lambda: self.go("Phone"), bool(PHONE_URL and TOKEN))]):
            self.button((x + i * 256, 156, 240, 72), label, action, enabled=ready)
        self.text("Touch test", x, 256, 32, TEXT, True)
        self.text("Touch inside the box. A dot should appear under your finger.", x, 298, 24, MUTED)
        box = pygame.Rect(x, 340, w, H - 380)
        pygame.draw.rect(self.screen, PANEL, box, border_radius=10)
        self.hits.append((box, lambda: self.dots.append(self.touch)))
        for dot in self.dots[-40:]:
            pygame.draw.circle(self.screen, ACCENT, dot, 14)

    def heading(self, x, w, title, back):
        self.text(title, x, 32, 40, TEXT, True)
        self.button((x + w - 160, 28, 160, 64), "Back", lambda: self.go(back))

    def page_wifi(self, x, w):
        self.heading(x, w, "Wi-Fi", "Status")
        self.button((x + w - 336, 28, 160, 64), "Search",
                    lambda: self.ask_host("Looking for networks", "wifi_list", 45), enabled=not self.busy)
        now = self.wifi.get("network")
        self.text(self.busy or ("Connected to {}  ({})".format(now, self.wifi.get("address")) if now
                                else "Not connected"), x, 108, 24, ACCENT if self.busy else MUTED, width=w)
        networks = self.wifi.get("networks", [])
        if not networks and not self.busy:
            self.text("No networks found. Tap Search.", x, 200, 26, MUTED)
        for n, network in enumerate(networks[self.pager(x, w, len(networks))]):
            y, used = 158 + n * 84, network["name"] == now
            pygame.draw.line(self.screen, RAISED, (x, y + 78), (x + w, y + 78))
            self.text(network["name"], x, y + 8, 28, width=560)
            self.text("{}% signal{}".format(network["signal"], "" if network["locked"] else ", no password"),
                      x, y + 44, 21, MUTED)
            if used:
                self.text("In use", x + w - 244, y + 38, 24, ACCENT, True, "midright")
            self.button((x + w - 220, y + 6, 220, 64), "New password" if used else "Choose",
                        lambda c=network: self.choose_network(c), enabled=not self.busy)

    def page_password(self, x, w):
        name = self.network["name"]
        self.heading(x, w, "Wi-Fi password", "Wifi")
        self.text(self.busy or "For " + name, x, 100, 24, ACCENT if self.busy else MUTED, width=w - 180)
        field = pygame.Rect(x, 140, w, 68)
        pygame.draw.rect(self.screen, PANEL, field, border_radius=10)
        pygame.draw.rect(self.screen, ACCENT, field, 2, 10)
        shown = self.password if len(self.password) < 46 else "…" + self.password[-45:]
        self.text(shown or ("Type the password" if self.network["locked"] else "No password needed"),
                  field.x + 20, field.centery, 30, TEXT if shown else MUTED, anchor="midleft")
        ready = not self.busy and (8 <= len(self.password) <= 63 or
                                   not (self.network["locked"] or self.password))
        self.button((x, 224, 300, 64), "Connect SARA", self.join, ready, enabled=ready)
        self.button((x + 316, 224, 300, 64), "Save on the camera", self.save_on_camera, enabled=ready and bool(CAM))
        self.text("Changing the router's password? First save", x + 636, 226, 18, MUTED)
        self.text("the new one on the camera, then change the", x + 636, 248, 18, MUTED)
        self.text("router, then connect SARA.", x + 636, 270, 18, MUTED)

        def press(key):
            self.password = (self.password + key)[:63]

        def delete():
            self.password = self.password[:-1]

        def layout(kind):
            self.keys = kind
        kw, kh = 91, 76
        for r, row in enumerate(SYMBOLS if self.keys == "#+=" else KEYS):
            row = row.upper() if self.keys == "ABC" else row
            left = x + (w - len(row) * (kw + 8)) // 2
            for c, key in enumerate(row):
                self.button((left + c * (kw + 8), 308 + r * (kh + 8), kw, kh), key, lambda k=key: press(k), size=30)
        for i, kind in enumerate(("abc", "ABC", "#+=")):
            self.button((x + i * 116, 644, 108, kh), kind, lambda k=kind: layout(k), kind == self.keys)
        self.button((x + 650, 644, 160, kh), "Space", lambda: press(" "))
        self.button((x + w - 166, 644, 166, kh), "Delete", delete)

    def page_sound(self, x, w):
        self.heading(x, w, "Speaker and mic", "Status")
        self.button((x + w - 400, 28, 224, 64), "Find speakers",
                    lambda: self.ask_host("Searching for 12 seconds. Put the speaker in pairing mode.",
                                          "bluetooth_find", 60), enabled=not self.busy)
        devices = self.devices or []
        on = next((d for d in devices if d["connected"]), None)
        self.text(self.busy or ("Connected to " + on["name"] if on else "No speaker connected"), x, 108, 24,
                  ACCENT if self.busy else MUTED, width=w)
        if not devices and not self.busy:
            self.text("Put your Bluetooth speaker in pairing mode, then tap Find speakers.", x, 180, 26, MUTED)
        for n, d in enumerate(devices[:4]):
            y = 150 + n * 80
            pygame.draw.line(self.screen, RAISED, (x, y + 74), (x + w, y + 74))
            self.text(d["name"], x, y + 6, 28, width=520)
            self.text(", ".join(["Connected" if d["connected"] else "Paired" if d["known"] else "New"] +
                                (["microphone"] if d["mic"] else [] if d["audio"] else ["not a speaker"])),
                      x, y + 42, 21, MUTED)
            if d["known"]:
                self.button((x + w - 356, y + 6, 140, 60), "Forget",
                            lambda m=d["mac"]: self.ask_host("Forgetting it", "bluetooth_forget", mac=m),
                            enabled=not self.busy)
            self.button((x + w - 200, y + 6, 200, 60), "Connected" if d["connected"] else "Connect",
                        lambda d=d: self.ask_host("Connecting to " + d["name"], "bluetooth_connect", 170,
                                                  "Connected to " + d["name"], mac=d["mac"]),
                        enabled=not self.busy and not d["connected"])
        self.text("Test", x, 490, 32, TEXT, True)
        ready = bool(on) and not self.busy
        word = self.wake_word
        self.button((x + 360, 474, 360, 56), "\"Hey Sara\" is " + ("on" if word["on"] else "off"),
                    self.switch_wake_word, word["on"], 22, bool(word["state"]) and not self.busy)
        self.text({"listening": "Listening for \"Hey Sara\" on the {} microphone.".format(word["message"]) +
                                (" A USB microphone hears better." if word["message"] == "Bluetooth" else ""),
                   "starting": "Getting ready to listen for \"Hey Sara\".",
                   "problem": word["message"]}.get(word["state"], "SARA only listens when you tap Talk."),
                  x, 728, 22, WARN if word["state"] == "problem" else MUTED, width=w)
        self.button((x + w - 240, 474, 240, 56), "Test 3.5 mm socket",
                    lambda: self.ask_host("Playing on the 3.5 mm socket", "sound_wired", 60,
                                          "Did you hear three notes?"), enabled=not self.busy, size=22)
        self.button((x, 540, 300, 80), "Play a sound",
                    lambda: self.ask_host("Playing a sound", "sound_tone", 60, "Did you hear three notes?"),
                    ready, 26, ready)
        self.button((x + 320, 540, 340, 80), "Record 5 seconds", self.record, ready, 26, ready)
        self.button((x + 680, 540, w - 680, 80), "Play it again",
                    lambda: self.ask_host("Playing it back", "sound_replay", 60), size=26,
                    enabled=ready and self.level is not None)
        self.text("Microphone level", x, 652, 24, MUTED)
        bar = pygame.Rect(x + 220, 654, w - 220, 26)
        pygame.draw.rect(self.screen, PANEL, bar, border_radius=8)
        if self.level is not None:
            if self.level:
                pygame.draw.rect(self.screen, ACCENT, (bar.x, bar.y, max(16, bar.w * self.level // 100), bar.h),
                                 border_radius=8)
            self.text("Too quiet. Speak closer to the speaker." if self.level < 4
                      else "The microphone hears you.", x + 220, 686, 22, WARN if self.level < 4 else TEXT)

    def record(self):
        self.level = None
        self.ask_host("Recording. Keep talking until it plays back.", "sound_record", 60)

    def page_phone(self, x, w):
        self.text("Connect a phone", x, 32, 40, TEXT, True)
        self.button((x + w - 200, 28, 200, 64), "Done", lambda: self.go("Status"), True)
        if not self.qr:
            code = segno.make(PHONE_URL + "#k=" + TOKEN, error="m", micro=False)
            rows = [list(row) for row in code.matrix_iter(border=4)]
            small = pygame.Surface((len(rows), len(rows)))
            for y, row in enumerate(rows):
                for c, dark in enumerate(row):
                    small.set_at((c, y), (0, 0, 0) if dark else (255, 255, 255))
            scale = 480 // len(rows)
            self.qr = pygame.transform.scale(small, (len(rows) * scale,) * 2)
        self.screen.blit(self.qr, (x, 136))
        for i, line in enumerate(["1. Join the same Wi-Fi as SARA.", "2. Point the phone's camera at this code.",
                                  "3. Open the link in Chrome.", "4. In the Chrome menu, choose",
                                  "    Add to Home screen."]):
            self.text(line, x + 524, 156 + i * 56, 26)
        self.text("This code gives full access to the inventory.", x + 524, 470, 22, MUTED)
        self.text("Only show it to people in your home.", x + 524, 502, 22, MUTED)

    # ---- add an item ----
    def reset_form(self):
        self.form = {"name": "", "quantity": 1, "unit": "pcs", "category": "Vegetables", "shelf": 0,
                     "barcode": None}

    def add_by_hand(self):
        self.reset_form()
        self.go("Add")

    def set(self, **values):
        self.form.update(values)

    def type(self, key):
        if len(self.form["name"]) < 40:
            name = self.form["name"]
            self.form["name"] = name + (key if name else key.strip().upper())

    def save(self):
        f = self.form
        name = f["name"].strip()
        if not name:
            self.show_toast("Type a name first.")
            return
        self.send("/items", {"name": name, "quantity": f["quantity"], "unit": f["unit"],
                             "category": f["category"], "shelf_life_days": SHELF[f["shelf"]][1],
                             "barcode": f["barcode"]},
                  name + " added")

    def page_add(self, x, w):
        f = self.form
        field = pygame.Rect(x, 24, w - 340, 68)
        pygame.draw.rect(self.screen, PANEL, field, border_radius=10)
        pygame.draw.rect(self.screen, ACCENT, field, 2, 10)
        self.text(f["name"] or "Item name", field.x + 20, field.centery, 30,
                  TEXT if f["name"] else MUTED, anchor="midleft", width=field.w - (200 if f["barcode"] else 40))
        if f["barcode"]:
            self.text(f["barcode"], field.right - 16, field.centery, 20, MUTED, anchor="midright")
        self.button((x + w - 324, 24, 154, 68), "Cancel", lambda: self.go("Inventory"))
        self.button((x + w - 154, 24, 154, 68), "Save", self.save, True)

        step = STEPS.get(f["unit"], 1)
        self.text("Amount", x, 128, 24, MUTED)
        self.button((x + 120, 110, 72, 60), "−",
                    lambda: self.set(quantity=max(step, f["quantity"] - step)), size=36)
        self.text("{:g}".format(f["quantity"]), x + 252, 140, 32, TEXT, True, "center")
        self.button((x + 312, 110, 72, 60), "+", lambda: self.set(quantity=f["quantity"] + step), size=36)
        for i, unit in enumerate(STEPS):
            self.button((x + 420 + i * 96, 110, 88, 60), unit,
                        lambda u=unit: self.set(unit=u, quantity=STEPS[u]), unit == f["unit"])
        self.text("Type", x, 200, 24, MUTED)
        for i, name in enumerate(CATEGORIES):
            self.button((x + 120 + i * 97, 184, 92, 56), name, lambda c=name: self.set(category=c),
                        name == f["category"], 16)
        self.text("Keeps for", x, 272, 24, MUTED)
        for i, (label, _) in enumerate(SHELF):
            self.button((x + 120 + i * 158, 256, 150, 56), label, lambda s=i: self.set(shelf=s),
                        i == f["shelf"], 21)

        kw, kh = 91, 76
        for r, row in enumerate(KEYS):
            left = x + (w - len(row) * (kw + 8)) // 2
            for c, key in enumerate(row):
                self.button((left + c * (kw + 8), 336 + r * (kh + 8), kw, kh), key,
                            lambda k=key: self.type(k), size=30)
        self.button((x + w - 142, 336 + 3 * (kh + 8), 142, kh), "Delete",
                    lambda: self.set(name=f["name"][:-1]))
        self.button((x + 220, 336 + 4 * (kh + 8), w - 440, kh), "Space", lambda: self.type(" "))

    # ---- main loop ----
    def tap(self, pos):
        self.touch = pos
        for rect, action in reversed(self.hits):
            if rect.collidepoint(pos):
                action()
                return

    def handle(self, event):
        if event.type == pygame.QUIT:
            self.running = False
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.tap(event.pos)
        elif event.type == self.wake:
            if hasattr(event, "camera"):
                self.receive_camera(event.camera)
            else:
                self.receive(event.result)

    def run(self):
        self.jobs.put(None)
        while self.running:
            self.draw()
            # Sleeping between events keeps the Pi cool; once a second is enough for the clock.
            for event in [pygame.event.wait(1000)] + pygame.event.get():
                self.handle(event)
        pygame.quit()


def main():
    output = panel.Framebuffer()
    print("Panel {}x{}, {} bit".format(output.width, output.height, output.bits), flush=True)
    try:
        app = App(output)
        signal.signal(signal.SIGTERM, lambda *_: setattr(app, "running", False))
        panel.watch_touch((output.width, output.height), lambda pos: pygame.event.post(
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos)))
        app.run()
    finally:
        output.close()


if __name__ == "__main__":
    main()
