#!/usr/bin/env python3
"""SARA touch screen, phase one. Draws straight to the panel (no desktop).

Settings (environment variables):
  SARA_API_URL  where the inventory API runs
  SARA_TOKEN    shared secret, if the API uses one
  SARA_CAM_URL, SARA_CAM_TOKEN  the ESP32 camera and its access key
  SARA_DEV_PIN  the code for the Developer page
"""
import base64
import bisect
import datetime
import hmac
import http.client
import io
import json
import math
import os
import queue
import re
import signal
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pygame
import segno
import zbar

import emojis
import lofi
import look
import panel
from look import ACCENT, BG, MUTED, ON_ACCENT, PANEL, RAISED, TEXT, WARN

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
RAIL = 88  # the strip on the left of a page, with SARA, Talk and the way back to the sleep screen
PAGE_X = RAIL + 32  # where a page starts
MIDDLE = 640, 372  # where SARA is on her own screen
SARA_BOX = 250, 30, 780, 672  # everything there that moves
RING = 262  # how far from her the pages are
REVEAL = 0.32  # seconds for a page to open from where it was touched
SLEEP_AFTER, TYPING_SLEEP_AFTER = 180, 600  # seconds without a touch
REFRESH_SECONDS = 10
PIN = os.environ.get("SARA_DEV_PIN") or "1234"  # digits only
LOCK_AFTER = 600  # seconds without a touch
DEVELOPER = ("Developer", "Wifi", "Password", "Sound", "Voice", "Esp", "Logs", "Phone", "Touch", "Reset", "Approve", "Codes")
TYPING = ("Add", "Name", "Remove", "Taste", "Write", "Number", "Password", "Spotify")
LINKS = [("backend", "Jetson backend", "server"), ("server", "SARA server", "home"), ("internet", "Internet", "globe"),
         ("wifi", "Wi-Fi", "wifi"), ("speaker", "Bluetooth speaker", "bluetooth"), ("mic", "\"Hey Sara\"", "mic"),
         ("camera", "ESP32 camera", "camera"), ("pi", "Raspberry Pi", "chip")]
LOGS = [("all", "Everything"), ("voice", "Voice"), ("bluetooth", "Bluetooth"), ("wifi", "Wi-Fi"), ("screen", "Screen"),
        ("server", "Server"), ("system", "System"), ("camera", "Camera")]

CATEGORIES = ["Vegetables", "Fruit", "Dairy", "Drinks", "Grains", "Spices", "Snacks", "Household", "Other"]
STEPS = {"pcs": 1, "kg": 0.5, "g": 100, "L": 0.5, "ml": 100}
SHELF = [("No expiry", None), ("3 days", 3), ("1 week", 7), ("1 month", 30), ("6 months", 180)]
KEYS = ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"]
NUMBERS = ["123", "456", "789", ".0,"]
SYMBOLS = ["1234567890", "@#$%&*-_+=", "!?.,:;/\\|~", "()[]{}<>^", "'\"`"]
ROW = 84  # height of one row in a list
READING = "Reading it out"
BRAND = "Dynamic Labs"
SPLASH_SECONDS = 3
FEELINGS = [("Loved it", 2), ("Liked it", 1), ("Didn't like it", -1), ("Hated it", -2)]
DIETS = ["Vegetarian", "Vegan", "Eggless", "Jain"]
# What can be said about someone on the Taste page: the button, and what it sends with the typed name.
TASTES = [("Allergic to", {"strict": True}), ("Doesn't eat", {"strict": False}), ("Loves", {"liking": 2}),
          ("Likes", {"liking": 1}), ("Doesn't like", {"liking": -1}), ("Hates", {"liking": -2})]


class ApiError(Exception):
    pass


def call(path, body=None, timeout=20):
    return json.loads(fetch(path, None if body is None else json.dumps(body).encode(), timeout))


SCRIPTS = [("\u0900", "\u097f", "Deva", "NotoSerifDevanagari"), ("\u0a00", "\u0a7f", "Guru", "NotoSerifGurmukhi")]  # the song's words
VERSE_AT = 1240, 404, 740  # on the sleep screen: where the words end on the right, their middle line, and how wide they may be
HEARD_LATER = 600  # ms from the player to the speaker, so that a line shows when it is heard
CARDS, SWIPE = ((484, 36, 372, 218), (872, 36, 372, 218)), (530, 720, 220, 64)  # on the sleep screen
LOUDER, QUIETER = (0, 0, 470, 210), (0, 670, 430, 130)  # its top and bottom left corners
SOFT = 14  # room around the song's words for their shadow
ROUNDS = 8  # how often SARA listens again by herself in one talk
AWAKE = 6  # how many seconds the sleep screen's cards stay after a touch, before they fade away


def fetch(path, body=None, timeout=20, kind="application/json"):
    request = urllib.request.Request(API + path, body, {"Content-Type": kind, "X-Sara-Token": TOKEN})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read())["error"]
        except (ValueError, KeyError, TypeError):
            message = "Server error {}".format(e.code)
        raise ApiError(message)


def send_voice(audio):
    """Sends a recording through the inventory server to the Jetson backend."""
    try:
        return json.loads(fetch("/voice", audio, 60, "audio/wav"))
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


def spell(seconds):
    """How long something has been running."""
    minutes = int(seconds) // 60
    return "{} min".format(minutes) if minutes < 90 else "{} h".format(round(minutes / 60)) if minutes < 2880 else "{} days".format(minutes // 1440)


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


def called(person):
    """What SARA calls someone: "Raj", or the full name when two people are called that."""
    return person.get("short") or person["name"]


class Mixed:
    """Lato, with Noto Serif for the Hindi and Punjabi in between. Used like a font."""

    def __init__(self, app, size, bold):
        self.app, self.pixels, self.lato, self.room = app, size, app.font(size, bold), size * 2 // 5

    def parts(self, s):
        for font, part in self.app.verse_runs(s, self.pixels, False):
            yield self.lato if font is self.app.verse_font("NotoSerif", self.pixels) else font, part

    def size(self, s):
        return sum(font.size(part)[0] for font, part in self.parts(s)), self.lato.get_height()

    def render(self, s, smooth, color):
        wide, high = self.size(s)
        image, x = pygame.Surface((max(1, wide), high + 2 * self.room), pygame.SRCALPHA), 0
        for font, part in self.parts(s):
            image.blit(font.render(part, smooth, color), (x, self.room + self.lato.get_ascent() - font.get_ascent()))
            x += font.size(part)[0]
        return image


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
        self.fonts, self.words, self.pictures = {}, {}, {}
        self.pause = 1000  # how long the picture on the screen can stay as it is, in ms
        self.lit, self.held = None, False  # the key pressed last (label, place, until when); is it still down
        self.hop = None, 0  # the picture on the Add page, and since when
        self.mark = look.mark(54)
        plain = (0, 0, 0)  # SARA's face: its bars are drawn on top, because they move
        self.big_mark, self.chat_mark = look.mark(168, ink=ACCENT, bars=plain), look.mark(84, ink=ACCENT, bars=plain)
        self.labs = None
        self.scene, self.scenes = "auto", {}  # the wallpaper, and small pictures of all of them
        # The pages around SARA: 0 is closed, 1 is open; it moves to ring_to.
        self.ring, self.ring_to, self.ring_at = 0, 0, 0
        self.circles, self.glows = {}, {}
        # From the sleep screen to SARA's: 0 is asleep, 1 is SARA. It follows the finger, then goes on to lift_to.
        self.lift, self.lift_to, self.lift_stills, self.lift_at = 0, 0, None, 0
        self.poured = -9  # when the drink on the sleep screen was tapped
        self.nudged = -9  # when an empty place on the sleep screen was tapped
        self.touch = None  # where the last tap was
        self.reveal, self.calm = None, False  # a page that is opening; calm: no such movement
        self.room, self.room_key, self.sara_key, self.steps = None, None, None, {}  # the sleep screen's scene, and what is written on it
        self.around, self.music, self.cover, self.cover_url = {}, {}, None, ""  # weather, events; what Spotify plays
        self.discs, self.loud = {}, 0
        self.details = None, []  # the longer answer on the Talk page, and its lines
        self.joining, self.join_code = {}, None  # connecting Spotify
        self.lyrics, self.verse = {"song": None, "lines": []}, {"at": None, "since": 0}  # the song's words, and the line being sung
        self.volume, self.volume_sent, self.volume_at = None, True, -99  # chosen here, until the player says the same
        self.cards, self.awake_at, self.shine, self.shine_at = {}, -99, 0, 0  # the sleep screen's cards, when it was touched, how bright they are
        self.approval = {}  # restoring defaults: what was typed, and until when the codes work. Never kept longer than its pages
        self.voice_levels, self.voice_peak, self.listened = [], 0, 0  # what the microphone hears, and since when
        self.unlocked, self.touched, self.corner_taps = False, time.monotonic(), []  # the Developer page
        self.pin, self.pin_note, self.pin_wrong, self.pin_wait, self.shaken = "", "", 0, 0, 0
        self.links, self.checking, self.checked = {}, None, -99
        self.log, self.log_stop, self.log_source, self.log_line = None, None, "all", None
        self.log_paused, self.follow = False, True
        self.splash_until = time.monotonic() + SPLASH_SECONDS
        self.wake = pygame.event.custom_type()
        self.jobs = queue.Queue()
        self.running = True
        self.page, self.offset = "Sleep", 0  # offset: how far a list is scrolled, in pixels
        self.view, self.reach = None, 0  # where the list on this page is, and how far it can scroll
        self.finger, self.speed = None, 0  # the finger on the list; pixels a second after it lets go
        self.filters, self.choosing = {}, None  # what a list shows; the filter being chosen now
        self.items, self.shopping, self.low, self.people = [], [], [], []
        self.person, self.things = None, None  # the person whose page is open
        self.names, self.part = ["", ""], 0  # typing a first and a last name; which of them
        self.item, self.voices = None, None
        self.questions = []  # "How did you like the new ...?"
        self.loaded, self.loading = {}, {}  # what a page asked the server for, and what is still on its way
        self.chosen, self.sure = None, None  # the plan's item being looked at; the taste tapped once to remove
        self.taste, self.kind = "", None
        self.writing, self.written, self.missed = None, "", ""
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
        self.voice = None  # the finished command whose answer may still be read out
        self.talk = {"state": "idle"}
        self.reset_form()
        self.wake_word = {"on": False, "state": "", "message": ""}
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.wait_for_wake_word, daemon=True).start()
        threading.Thread(target=self.remember_scene, daemon=True).start()
        threading.Thread(target=self.watch_around, daemon=True).start()
        threading.Thread(target=self.watch_music, daemon=True).start()
        threading.Thread(target=self.watch_voice, daemon=True).start()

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
                    reply = call(path, body)
                    result["toast"], result["asked"] = reply.get("message") or message, reply.get("question")
                    result["done"], result["id"] = path, reply.get("id")
            except ApiError as e:
                result["toast"] = str(e)
            except (OSError, ValueError):
                result["toast"] = "Not saved. Can't reach the inventory server."
            try:
                result["items"], result["shopping"] = call("/items"), call("/shopping")
                result["online"], result["problem"] = True, ""
                for part, path in (("low", "/alerts"), ("people", "/people"), ("questions", "/questions")):
                    try:
                        result[part] = call(path)
                    except ApiError:
                        result[part] = []  # the Pi's own inventory and older backends can't tell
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
        if "speech_on" in reply:
            self.wake_word = dict(self.wake_word, speech_on=reply["speech_on"])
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
        if self.talk.get("hearing") == READING:
            self.drop_talk()  # no need to hear the rest of the question
        if called:
            # The microphone is already recording this command, so leave the last one without touching the
            # microphone. If SARA was still working out an answer, it is no longer wanted.
            self.stop_reading()
            if self.turn:
                self.turn.set()
            self.turn, self.talk = None, {"state": "idle"}
        elif self.turn or self.busy:
            return
        if called:
            self.touch = None  # SARA opens from the middle
        self.go("Talk")
        self.drop_talk()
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
                self.converse(turn, answer)
            except ApiError as e:
                self.post({"turn": turn, "talk": {"state": "problem", "reply": str(e)}})
            except (OSError, ValueError, KeyError):
                self.post({"turn": turn, "talk": {"state": "problem", "reply": "That did not work. Try again."}})
        threading.Thread(target=work, daemon=True).start()

    def converse(self, turn, answer):
        """Shows the answer. While SARA has a question, listens for the reply: a name, yes or no, a chat's answer."""
        for n in range(20):  # a chat has at most 8 questions, some with a yes or no
            if not (answer["pending"] or answer["asks"]) or n >= ROUNDS and not answer.get("chat"):
                break
            if self.reads_out(answer):  # all of it before listening, or SARA hears itself
                self.show_and_read(turn, answer, hearing=READING)
            if turn.is_set():
                return
            question, answer = answer, self.hear_decision(turn, answer)
            if answer is question:
                silent = self.missed.startswith("I didn't")  # small talk needs no answer, so nothing is wrong then
                self.post({"turn": turn, "talk": dict(answer, hearing=None),  # it has been read out
                           "toast": "" if silent and not answer["pending"] and not answer.get("chat") else self.missed})
                return
        self.show_and_read(turn, answer)

    def speak_in_chat(self):
        """The Speak button: the question stays on the screen while SARA listens."""
        if self.busy:
            return
        question = dict(self.talk, speech=None)
        self.drop_talk()
        turn = self.turn = threading.Event()
        self.talk = dict(question, hearing="Getting the microphone ready")

        def work():
            try:
                answer = self.hear_decision(turn, question)
                if answer is question:
                    self.post({"turn": turn, "talk": question, "toast": self.missed})
                else:
                    self.converse(turn, answer)
            except ApiError as e:
                self.post({"turn": turn, "talk": question, "toast": str(e)})
            except (OSError, ValueError, KeyError):
                self.post({"turn": turn, "talk": question, "toast": "That did not work. Try again."})
        threading.Thread(target=work, daemon=True).start()

    # ---- reading answers out: the text is always on the screen first ----
    def reads_out(self, answer):
        return bool(answer.get("speech")) and self.wake_word.get("speech_on", False)

    def show_and_read(self, turn, answer, **more):
        reads = self.reads_out(answer)
        if reads:
            self.voice = turn
        self.post({"turn": turn, "talk": dict(answer, **more)})
        if not reads:
            return
        try:
            sound = fetch("/speech/" + answer["speech"], timeout=25)
            if not turn.is_set():
                host("speech_play", 120, audio=base64.b64encode(sound).decode())
        except (ApiError, OSError, ValueError) as e:  # the text on the screen is enough
            print("Not read out:", e, flush=True)
        if self.voice is turn:
            self.voice = None

    def stop_reading(self):
        if not self.voice:
            return
        self.voice.set()
        self.voice = None

        def work():
            try:
                host("speech_stop", 12)
            except (ApiError, OSError, ValueError):
                pass
        threading.Thread(target=work, daemon=True).start()

    def hear_decision(self, turn, question):
        """Listens once for the answer. If nothing is said, returns the same question, and self.missed says why."""
        self.missed = "I didn't catch that. Try again."
        self.post({"turn": turn, "talk": dict(question, hearing="Getting the microphone ready")})
        try:
            host("voice_start", 20)
            if turn.is_set():
                host("voice_stop", 5)
                return question
            self.post({"turn": turn, "talk": dict(question, hearing="Listening for yes or no" if question["pending"]
                                                   else "Listening for your answer")})
            audio = base64.b64decode(host("voice_finish", 40)["audio"])
        except (ApiError, OSError, ValueError, KeyError) as e:
            print("No spoken answer:", repr(e), flush=True)
            self.missed = str(e) if isinstance(e, ApiError) else "The microphone did not work. Try again."
            return question
        if turn.is_set():
            return question
        self.post({"turn": turn, "talk": {"state": "thinking"}})
        answer = send_voice(audio)
        return dict(answer, state="answer", asked_at=time.monotonic()) if answer["text"] else question

    def decide_talk(self, decision):
        """A button was tapped for the command SARA is waiting on: confirm, cancel or drop."""
        command_id, said = self.talk.get("command_id"), self.talk.get("text", "")
        if self.talk.get("pending"):
            self.ask_backend(said, "/voice/{}/{}".format(command_id, decision), {}, self.talk.get("chat"))

    def tell_sara(self, text):
        """The same as saying it. SARA still asks before it changes anything."""
        self.go("Talk")
        self.ask_backend(text, "/voice/text", {"text": text})

    def ask_backend(self, said, path, body, chat=None):
        """chat: the chat this is part of, so its page stays on the screen."""
        self.drop_talk()  # it may still be listening for a spoken answer
        turn = self.turn = threading.Event()
        self.talk = {"state": "answer", "text": said, "reply": "One moment", "chat": chat}

        def work():
            try:
                result = call(path, body, timeout=60)
                if chat and not result.get("chat"):  # that was the last question
                    result["chat"] = dict(chat, open=False)
                self.show_and_read(turn, dict(result, state="answer", text=said, asked_at=time.monotonic()))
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
        self.stop_reading()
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
        if result.get("toast"):
            self.show_toast(result["toast"])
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
            self.set(category=found["category"], sorted=True)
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
        if "loaded" in result:
            self.receive_loaded(result)
            return
        if "host" in result:
            self.receive_host(result)
            return
        if "scene" in result:
            self.scene = result["scene"]
            return
        if "joining" in result:
            self.receive_joining(result["joining"], result["code"])
            return
        if "around" in result:
            self.around = result["around"]
            return
        if "music" in result:
            self.music = result["music"]
            if self.volume_sent and time.monotonic() - self.volume_at > 3:
                self.volume = None  # from here on the player's own word counts, also for changes on a phone
            return
        if "lyrics" in result:
            if result["song"] == self.lyrics["song"]:
                self.lyrics = {"song": result["song"], "lines": result["lyrics"]}
            return
        if "cover" in result:
            self.cover, self.cover_url = result["cover"], result["url"]
            return
        if "say" in result:
            self.show_toast(result["say"])
            return
        if "links" in result:
            self.links.update(result["links"])
            if self.checking is result["round"]:
                self.checking.discard(result["part"])
            return
        if "log" in result:
            if result["stop"] is self.log_stop and not self.log_paused:
                self.log = result["log"]
            return
        if "things" in result:
            if self.person and self.person["id"] == result["person"]:
                self.things = result["things"]
            return
        if "voices" in result:
            self.busy, self.voices = "", result["voices"]
            if result.get("toast"):
                self.show_toast(result["toast"])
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
            self.items, self.shopping, self.low = result["items"], result["shopping"], result["low"]
            self.people, self.questions = result["people"], result["questions"]
            if self.person:  # renamed or deleted, perhaps by someone else
                self.person = next((p for p in self.people if p["id"] == self.person["id"]), None)
                if not self.person and self.page in ("Person", "Name", "Remove", "Tastes", "Taste", "About"):
                    self.go("People")
        done = result.get("done") or ""
        if done == "/items" and self.page == "Add":
            self.reset_form()
            self.go("Inventory")
        elif self.page == "Name" and (done == "/people" or done.endswith("/rename")):
            new = next((p for p in self.people if p["id"] == result.get("id")), None) if done == "/people" else None
            if new:
                self.open_person(new)  # where "Get to know" is
            else:
                self.go("Person" if self.person else "People")
        if result.get("asked") and self.questions and self.page == "Inventory":
            self.go("Question")  # the first pack of something new was just finished
        if result.get("toast"):
            self.show_toast(result["toast"])

    def load(self, name, path, body=None, wait=20, then=None):
        """Asks the server for what a page shows: self.loaded[name] is None, then the answer or an ApiError."""
        mine = self.loading[name] = object()
        self.loaded[name] = None

        def work():
            try:
                value = call(path, body, wait)
            except ApiError as e:
                value = e
            except (OSError, ValueError):
                value = ApiError("Can't reach the inventory server.")
            self.post({"loaded": name, "mine": mine, "value": value, "then": then})
        threading.Thread(target=work, daemon=True).start()

    def receive_loaded(self, result):
        name, value = result["loaded"], result["value"]
        if self.loading.get(name) is not result["mine"]:
            return  # asked again since, or the page was left
        self.loaded[name] = value
        if result["then"]:
            result["then"](value)
            if isinstance(value, ApiError):  # last, because opening a page clears the message
                self.show_toast(str(value))

    def show_toast(self, text):
        self.toast, self.toast_until = text, time.monotonic() + 3.5

    # ---- drawing helpers ----
    def font(self, size, bold=False):
        """bold: True for names and buttons, "black" for titles."""
        key = (size, bold)
        if key not in self.fonts:
            name = {False: "Regular", True: "Bold", "black": "Black"}[bold]
            self.fonts[key] = pygame.font.Font("/usr/share/fonts/truetype/lato/Lato-{}.ttf".format(name), size)
        return self.fonts[key]

    def font_for(self, s, size, bold=False):
        """The font, or one that writes Hindi and Punjabi too when there is some in it."""
        return Mixed(self, size, bold) if any(first <= c <= last for c in s for first, last, *_ in SCRIPTS) else self.font(size, bold)

    def verse_runs(self, words, size, strict=True):
        """The line cut where the script changes, each part with its Noto Serif. None when SARA has no letters for it."""
        parts = []
        for c in words:
            name = next((name for first, last, _, name in SCRIPTS if first <= c <= last), "NotoSerif")
            if strict and name == "NotoSerif" and not (c < "\u0250" or "\u2000" <= c < "\u2070"):
                return None
            if parts and (name == parts[-1][0] or c in " \u200c\u200d"):  # a joiner belongs to the letters before it
                parts[-1][1] += c
            else:
                parts.append([name, c])
        return [(self.verse_font(name, size), part) for name, part in parts]

    def verse_font(self, name, size):
        key = name, size
        if key not in self.fonts:
            script = next((script for _, _, script, n in SCRIPTS if n == name), None)
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", name + "-Bold.ttf")
            self.fonts[key] = pygame.font.Font(path, round(size * 1.18) if script else size)  # Hindi looks smaller
            if script:
                self.fonts[key].set_script(script)
        return self.fonts[key]

    def text(self, s, x, y, size=26, color=TEXT, bold=False, anchor="topleft", width=None, shade=False):
        """shade: a soft edge, for words straight on the wallpaper."""
        font, image = self.font_for(s, size, bold), self.words.get((s, size, color, bold, width))
        if image is None:  # drawing letters is slow on the Pi, and a moving list needs the same ones again
            shown = s
            if width and font.size(shown)[0] > width:
                fits, over = 0, len(shown)  # the longest start that fits, by halving
                while over - fits > 1:
                    half = (fits + over) // 2
                    if font.size(shown[:half].rstrip() + "…")[0] <= width:
                        fits = half
                    else:
                        over = half
                shown = shown[:fits].rstrip() + "…"
            image = font.render(shown, True, color)
            if len(self.words) > 500:
                self.words.clear()
            self.words[(s, size, color, bold, width)] = image
        room = getattr(font, "room", 0)  # above and below, for signs that Lato does not have
        place = pygame.Rect(0, 0, image.get_width(), image.get_height() - 2 * room)
        setattr(place, anchor, (x, y))
        place = place.move(0, -room)
        if shade:
            dark = self.words.get((s, size, bold))
            if dark is None:
                dark = self.words[(s, size, bold)] = font.render(s, True, look.BG)
                dark.set_alpha(90)
            for dx, dy in ((0, 2), (2, 1), (-1, 2)):
                self.screen.blit(dark, place.move(dx, dy))
        self.screen.blit(image, place)

    def wrap(self, s, width, size, lines=3, bold=False):
        font, rows = self.font_for(s, size, bold), [""]
        for word in s.split():
            longer = (rows[-1] + " " + word).strip()
            if font.size(longer)[0] <= width or not rows[-1]:
                rows[-1] = longer
            else:
                rows.append(word)
        return rows if len(rows) <= lines else rows[:lines - 1] + [" ".join(rows[lines - 1:])]

    def paragraph(self, s, x, y, width, size, color, lines=3, bold=False):
        """Wraps text; returns the y below it."""
        for row in self.wrap(s, width, size, lines, bold):
            self.text(row, x, y, size, color, bold, width=width)
            y += int(size * 1.35)
        return y

    def icon(self, name, x, y, size, color=TEXT, t=0):
        image = look.icon(name, size, color, t)
        self.screen.blit(image, image.get_rect(center=(x, y)))

    def emoji(self, picture, x, y, size, angle=0):
        """Draws an item's picture around a point."""
        big = self.pictures.get(picture)
        if big is None:
            folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emoji")
            try:
                big = pygame.image.load("{}/{:x}.png".format(folder, ord(picture[0]))).convert_alpha()
            except (OSError, pygame.error):  # a newer server may know more pictures
                big = pygame.Surface((96, 96), pygame.SRCALPHA)
            self.pictures[picture] = big
        if angle or size > 60:  # it moves, so don't keep every step
            image = pygame.transform.rotozoom(big, angle, size / 96)
        else:
            image = self.pictures.get((picture, size))
            if image is None:
                image = self.pictures[(picture, size)] = pygame.transform.smoothscale(big, (size, size))
        self.screen.blit(image, image.get_rect(center=(x, y)))

    def lively(self, picture, x, y, size):
        """The same, but it hops when it is new, and again every 3 seconds."""
        now = time.monotonic()
        if self.hop[0] != picture:
            self.hop = picture, now
        t = (now - self.hop[1]) % 3
        if t > 0.9:
            self.emoji(picture, x, y, size)
            self.pause = min(self.pause, int((3 - t) * 1000) + 1)
            return
        left = 1 - t / 0.9
        self.emoji(picture, x, y - abs(math.sin(t * 10.5)) * 9 * left, int(size * (1 + 0.15 * left)),
                   math.sin(t * 21) * 16 * left or 0.01)
        self.pause = min(self.pause, 40)

    def face(self, person, x, y, size):
        """A person's initials in a circle of their own colour."""
        hues = list(look.HUES.values())[:6]
        color = hues[person["id"] % len(hues)]
        look.card(self.screen, color, (x - size // 2, y - size // 2, size, size), size // 2)
        letters = "".join(part[:1] for part in (person["name"].split()[:1] + person["name"].split()[1:][-1:])).upper()
        self.text(letters, x, y, int(size * (0.5 if len(letters) < 2 else 0.4)), look.BG, "black", "center")

    def pressable(self, rect, label, action, enabled=True):
        """Makes a place react to touch. True while it is pressed, and for a moment after."""
        rect = pygame.Rect(rect)
        place, lit = (label, tuple(rect)), False

        def press():
            self.lit = place + (time.monotonic() + 0.18,)
            if self.typing:
                self.toast = ""  # typing goes on: show the field again
            action()
        if self.lit and self.lit[:2] == place:
            rest = self.lit[2] - time.monotonic()
            lit = self.held or rest > 0
            if rest > 0:
                self.pause = min(self.pause, int(rest * 1000) + 1)
        if enabled:
            self.hits.append((rect, press))
        return lit

    def button(self, rect, label, action, on=False, size=24, enabled=True, wrap=False, key=False, icon=None, bare=False):
        """on: True for the one thing to do here, "chosen" for the option in use. bare: only the icon is seen."""
        rect = pygame.Rect(rect)
        lit = self.pressable(rect, label, action, enabled)
        if lit and key:
            on = True
        fill, color = {True: (ACCENT, ON_ACCENT), "chosen": (look.CHOSEN, look.ON_CHOSEN),
                       "danger": (WARN, ON_ACCENT)}.get(
            on, (RAISED, TEXT if enabled else MUTED))
        if lit and not key:
            fill = look.PRESSED if not on else look.mix(fill, TEXT, 0.45)
        elif not enabled and not on:
            fill = look.mix(PANEL, RAISED, 0.4)
        look.card(self.screen, fill, rect, min(16, rect.h // 3))
        bold = bool(on)
        if icon and bare:
            self.icon(icon, *rect.center, int(size * 1.35), color)
            return
        side = int(size * 1.3) if icon else 0
        room = rect.w - 20 - (side + 8 if icon else 0)
        rows = [label]
        if wrap:  # onto a second line, for a label made from an item's name
            wide, words = self.font(size, bold).size, label.split()
            fits = [n for n in range(1, len(words)) if wide(" ".join(words[:n]))[0] <= room]
            if wide(label)[0] > room and fits:
                rows = [" ".join(words[:fits[-1]]), " ".join(words[fits[-1]:])]
        middle = rect.centerx
        if icon:
            text = min(room, max(self.font(size, bold).size(row)[0] for row in rows))
            self.icon(icon, rect.centerx - (text + 8) // 2, rect.centery, side, color)
            middle += (side + 8) // 2
        for i, row in enumerate(rows):
            self.text(row, middle, rect.centery + int((i - (len(rows) - 1) / 2) * size * 1.25), size=size,
                      color=color, bold=bold, anchor="center", width=room)

    def switch(self, rect, label, on, action, enabled=True):
        """A row with a sliding switch at its end."""
        rect = pygame.Rect(rect)
        lit = self.pressable(rect, label, action, enabled)
        look.card(self.screen, look.PRESSED if lit else PANEL, rect, 16)
        self.text(label, rect.x + 20, rect.centery, 24, TEXT if enabled else MUTED, anchor="midleft", width=rect.w - 120)
        track = pygame.Rect(rect.right - 84, rect.centery - 18, 66, 36)
        look.card(self.screen, look.GOOD if on else RAISED, track, 18)
        look.card(self.screen, look.BG if on else MUTED, (track.right - 32 if on else track.x + 4, track.y + 4, 28, 28), 14)

    def tile(self, rect, label, note, icon, hue, action, enabled=True):
        """A large button: icon, name, and what it is for."""
        rect = pygame.Rect(rect)
        lit = self.pressable(rect, label, action, enabled)
        look.card(self.screen, look.PRESSED if lit else PANEL, rect, 20)
        look.card(self.screen, hue if enabled else RAISED, (rect.x + 18, rect.centery - 30, 60, 60), 16)
        self.icon(icon, rect.x + 48, rect.centery, 36, look.BG if enabled else MUTED)
        self.text(label, rect.x + 96, rect.centery - 17, 25, TEXT if enabled else MUTED, True, "midleft", rect.w - 108)
        self.text(note, rect.x + 96, rect.centery + 16, 19, MUTED, anchor="midleft", width=rect.w - 108)

    def heading(self, x, w, title, back=None, actions=()):
        """The top of a page. back: a page, or what to do. actions: (label, icon, action, on, enabled), the last two if needed."""
        left, right = x, x + w
        if back:
            self.button((x, 28, 64, 64), "Back", back if callable(back) else lambda: self.go(back), icon="back", bare=True)
            left += 84
        for label, icon, action, *more in reversed(actions):
            on, enabled = (more + [False, True][len(more):])[:2]
            wide = self.font(24, bool(on)).size(label)[0] + 44 + (39 if icon else 0)
            right -= wide
            self.button((right, 28, wide, 64), label, action, on, enabled=enabled, icon=icon)
            right -= 12
        self.text(title, left, 60, 42, TEXT, "black", "midleft", right - left - 8)

    def field(self, rect, value, hint, size=30, note=None):
        """Where typed letters appear."""
        rect = self.typing = pygame.Rect(rect)
        look.outline(self.screen, ACCENT, PANEL, rect, 16)
        self.text(value or hint, rect.x + 22, rect.centery, size, TEXT if value else MUTED, anchor="midleft",
                  width=rect.w - (220 if note else 44))
        if note:
            self.text(note, rect.right - 20, rect.centery, 20, MUTED, anchor="midright")

    def row(self, x, y, w, label="", action=None, reach=None):
        """One line of a list. action: for a tap on it, as far as `reach` from the left."""
        lit = action and self.pressable((x, y, reach or w, 76), label, action)
        look.card(self.screen, RAISED if lit else PANEL, (x, y, w, 76), 16)

    # ---- the whole screen ----
    PARTS = [("Home", "home"), ("Inventory", "jar"), ("Shopping", "bag"), ("People", "people"), ("Camera", "camera"),
             ("Music", "music"), ("Wallpaper", "picture")]

    def draw(self):
        now = time.monotonic()
        scene = lofi.scene_now(datetime.datetime.now(), self.sun()) if self.scene == "auto" else self.scene
        if now < self.splash_until:
            self.hits, self.pause = [], 1000
            self.draw_splash(scene, now)
            self.show()
            return
        self.fall_asleep(now)
        if self.reveal:
            return self.draw_reveal(scene, now)
        if self.page == "Sleep" and (self.lift or self.lift_to or self.finger and self.finger.get("lift") and self.finger["moved"]):
            return self.draw_lift(scene, now)
        places = self.draw_page(scene, now)
        self.show(places)
        if self.pause < 100:  # something moves: rest at least half as long as the work took, for the Pi's sake
            cost = (time.monotonic() - now) * 1000
            self.pause = max(self.pause, int(cost / 2))
            self.time_pictures(cost)

    def time_pictures(self, cost):
        """Writes once in the log how quick the moving pages are on this computer."""
        steps = self.steps.setdefault(self.page, [])
        if len(steps) < 60:
            steps.append(cost)
            if len(steps) == 60:
                print("{}: {:.0f} ms a picture, the slowest {:.0f} ms".format(self.page, sorted(steps)[30], max(steps)), flush=True)

    def draw_page(self, scene, now):
        """Returns the places that changed, or None for all of the screen."""
        self.hits, self.view, self.pause, self.typing = [], None, 1000, None
        if self.page == "Sleep":
            return self.page_sleep(scene, now)
        self.room_key = None  # the sleep screen is painted anew next time
        if self.with_sara():
            pressed = self.lit if self.lit and (self.held or self.lit[2] > now) else None
            key = (scene, self.talk["state"], pressed, self.toast if now < self.toast_until else "", self.online, self.busy,
                   self.wake_word["state"])
            same, self.sara_key = key == self.sara_key and not self.toast, key
            if same:  # only the middle moves
                self.screen.set_clip(SARA_BOX)
        else:
            same, self.sara_key = False, None
        self.screen.blit(look.wallpaper(scene, self.page != "Home"), (0, 0))
        getattr(self, "page_" + self.page.lower())(PAGE_X, W - PAGE_X - 32)
        if not self.with_sara():
            self.draw_strip(now)
        self.draw_toast(now)
        if same:
            self.screen.set_clip(None)
            return [pygame.Rect(SARA_BOX)]
        return None

    def draw_toast(self, now):
        if self.toast and now < self.toast_until:
            # Over the text field where there is one, so that it hides no key.
            box = self.typing or pygame.Rect(PAGE_X, H - 92, W - PAGE_X - 32, 64)
            look.card(self.screen, look.CHOSEN, box, 18)
            self.text(self.toast, box.x + 26, box.centery, 25, look.ON_CHOSEN, True, "midleft", box.w - 90)
            self.icon("close", box.right - 34, box.centery, 26, look.ON_CHOSEN)
            # A tap on the message only dismisses it, never the button underneath.
            self.hits.append((box, lambda: self.show_toast("")))

    def fall_asleep(self, now):
        """Back to the sleep screen when nobody has touched anything for a while."""
        if self.turn or self.voice or self.busy or self.looking or self.live or self.held:
            self.touched = max(self.touched, now - SLEEP_AFTER / 2)  # something is going on
        wait = LOCK_AFTER if self.page in DEVELOPER else TYPING_SLEEP_AFTER if self.page in TYPING or self.talk.get("chat") or self.talk.get("details") else SLEEP_AFTER
        if self.page != "Sleep" and now - self.touched > wait:
            self.touch = W // 2, H // 2
            self.go("Sleep")

    # ---- a page opens as a circle that grows from where it was touched ----
    def draw_reveal(self, scene, now):
        r = self.reveal
        if "new" not in r:
            r["old"], self.sara_key = self.screen.copy(), None
            self.draw_page(scene, now)
            r["new"], r["since"], r["size"] = self.screen.copy(), time.monotonic(), 0
            self.screen.blit(r["old"], (0, 0))
            r["wait"], self.pause = self.pause, 5
            return
        (x, y), t = r["at"], min(1, (now - r["since"]) / REVEAL)
        if t >= 1:
            self.screen.blit(r["new"], (0, 0))
            self.reveal, self.pause = None, 5
            self.room_key = self.sara_key = None
            self.show()
            return
        size = int(math.hypot(max(x, W - x), max(y, H - y)) * (1 - (1 - t) ** 2.4))
        for top in range(max(0, y - size), min(H, y + size), 4):
            half = int(math.sqrt(max(0, size * size - (top + 2 - y) ** 2)))
            self.screen.blit(r["new"], (x - half, top), (x - half, top, 2 * half, 4))
        self.show([pygame.Rect(x - size, y - size, 2 * size, 2 * size).clip((0, 0, W, H))])
        self.pause = 5

    # ---- the sleep screen lifts like a curtain, and SARA is behind it ----
    def draw_lift(self, scene, now):
        if not self.lift_stills:
            page, self.sara_key = self.page, None
            self.draw_page(scene, now)
            sleep = self.screen.copy()
            self.page, self.calm, calm = "Talk", True, self.calm
            self.draw_page(scene, now)
            self.lift_stills = sleep, self.screen.copy()
            self.page, self.calm = page, calm
            self.hits, self.lift_at = [], time.monotonic()
        held = self.finger and self.finger.get("lift")
        if not held:
            step = (now - self.lift_at) * 4.2 * (0.35 + abs(self.lift_to - self.lift))
            gap = self.lift_to - self.lift
            self.lift = self.lift_to if abs(gap) <= step + 0.004 else self.lift + math.copysign(step, gap)
        self.lift_at = now
        up = int(H * self.lift)
        sleep, sara = self.lift_stills
        self.screen.blit(sara, (0, int((H - up) * 0.3)))
        self.screen.blit(sleep, (0, -up))
        self.pause = 1000 if held else 5
        if not held and self.lift == self.lift_to:
            self.lift_stills = self.room_key = self.sara_key = None
            there, self.lift, self.lift_to = self.lift, 0, 0
            if there:
                self.screen.blit(sara, (0, 0))
                self.go("Talk", calm=True)
            self.pause = 5
        self.show()

    def draw_splash(self, scene, now):
        gone = SPLASH_SECONDS - (self.splash_until - now)
        self.screen.blit(look.wallpaper(scene, True), (0, 0))
        rise = [min(1, max(0, gone * 1.6 - n * 0.35)) for n in range(3)]
        bars = [tall * up * (1 + 0.25 * math.sin(gone * 7 + n) * (gone < 2.4)) for n, (tall, up) in enumerate(zip(look.REST, rise))]
        image = look.mark(230, bars=bars)
        self.screen.blit(image, image.get_rect(center=(W // 2, 280)))
        self.text("SARA", W // 2, 470, 104, TEXT, "black", "center")
        self.text("Your home, looked after", W // 2, 548, 30, MUTED, anchor="center")
        if not self.labs:
            self.labs = look.dynamic_labs(26, MUTED)
        wide = self.font(24, True).size(BRAND)[0] + self.labs.get_width() + 14
        self.screen.blit(self.labs, (W // 2 - wide // 2, 707))
        self.text(BRAND, W // 2 + wide // 2, 720, 24, MUTED, True, "midright")
        self.pause = 60

    # ---- the strip on the left of a page ----
    def draw_strip(self, now):
        """SARA's face goes back to her and the pages around her; Talk; and the moon goes to sleep."""
        def sara():
            self.touch = 44, 48
            self.go("Talk")
            self.drop_talk()
            self.ring_to = 1
        lit = self.pressable((4, 8, 80, 80), "SARA", sara)
        size = 60 if lit else 54
        self.screen.blit(self.mark if size == 54 else pygame.transform.smoothscale(self.mark, (size, size)), (44 - size // 2, 44 - size // 2))
        self.menu_talk(now)
        if self.online is False:
            self.icon("offline", 44, 556, 32, WARN)
        lit = self.pressable((8, 716, 72, 72), "Sleep", lambda: self.go("Sleep"))
        self.icon("moon", 44, 752, 38 if lit else 34, TEXT if lit else MUTED)

    def menu_talk(self, now):
        """The Talk button has SARA's voice in it: the bars move while she listens, thinks or speaks."""
        rect = pygame.Rect(12, 592, 64, 96)
        lit = self.pressable(rect, "Talk", self.start_talk)
        look.card(self.screen, look.mix(ACCENT, TEXT, 0.5) if lit else ACCENT, rect, 24)
        mood = self.mood()
        if mood:
            self.pause = min(self.pause, 90)
        for n, tall in enumerate(look.talking(now, mood, self.voice_levels)):
            high = int(14 + 40 * tall)
            look.card(self.screen, ON_ACCENT, (44 - 21 + n * 16, rect.centery - high // 2, 10, high), 5)
        word = {"listening": ("Hey Sara", ACCENT), "starting": ("Wait", MUTED), "problem": ("No mic", WARN),
                "music": ("Tap me", MUTED)}.get(self.wake_word["state"])
        if word:
            self.text(word[0], 44, 704, 18, word[1], True, "center")

    def mood(self):
        """What SARA is doing: listening, thinking, speaking or nothing."""
        hearing = self.talk.get("hearing") or ""
        if self.talk["state"] == "listening" or hearing.startswith("Listening"):
            return "listening"
        if self.talk["state"] in ("starting", "thinking"):
            return "thinking"
        return "speaking" if self.voice or hearing == READING else ""

    def show(self, places=None):
        """places: only these changed. Sending little is what makes smooth movement possible on the Pi."""
        if not self.output:
            return
        if places is not None and hasattr(self.output, "show_part"):
            for place in places:
                self.frame.blit(self.screen, place, place)
            self.output.show_part(self.frame, places)
            return
        self.frame.blit(self.screen, (0, 0))
        self.output.show(self.frame.get_buffer().raw, self.frame.get_pitch())

    def go(self, page, calm=False):
        if page in DEVELOPER and not self.unlocked:
            page, self.pin = "Pin", ""
        elif page not in DEVELOPER:
            self.unlocked = False  # leaving the Developer page locks it again
        if page not in ("Approve", "Codes") and self.approval:
            self.forget_approval()
        if page != self.page and not (calm or self.calm):
            self.reveal = {"at": self.touch or (W // 2, H // 2)}
        self.lift, self.lift_to, self.lift_stills = 0, 0, None
        if page != self.page:
            self.ring, self.ring_to = 0, 0
            self.drop_talk()
            self.stop_live()
            self.looking = False
            if self.light and page not in ("Camera", "Scan", "Esp"):
                self.set_light(False)
            if self.log_stop:
                self.log_stop.set()
        if page not in (self.page, "Item") and (self.page, page) != ("Item", "Inventory"):
            self.filters = {}  # a filter forgotten on the shared screen would hide things
        self.page, self.offset, self.dots, self.toast, self.choosing = page, 0, [], "", None
        self.finger, self.speed, self.touch = None, 0, None

    def empty(self, x, y, text, w=None, picture=None):
        """Says why a page has nothing on it."""
        if self.online is False and not self.items:
            text, picture = "Can't reach the inventory server. Trying again.", "offline"
        elif self.online is None:
            text, picture = "Connecting to the inventory server.", None
        if picture:
            look.card(self.screen, PANEL, (x, y - 8, 72, 72), 22)
            self.icon(picture, x + 36, y + 28, 40, MUTED)
            self.text(text, x + 92, y + 28, 26, MUTED, anchor="midleft", width=w and w - 92)
        else:
            self.text(text, x, y, 26, MUTED, width=w)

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

    def rows(self, x, w, top, items, high=ROW, bottom=H - 16):
        """A list that scrolls under a finger. Yields (y, item) for each row that can be seen."""
        self.view = view = pygame.Rect(x, top, w, bottom - top)
        self.reach = max(0, len(items) * high - view.h)
        self.offset = min(max(0, self.offset), self.reach)
        before, first = len(self.hits), int(self.offset) // high
        self.screen.set_clip(view)
        for n, item in enumerate(items[first:first + view.h // high + 2], first):
            y = top + n * high - int(self.offset)
            if y < view.bottom:
                yield y, item
        self.screen.set_clip(None)
        # Half a button at the edge only works where it can be seen.
        self.hits[before:] = [(rect.clip(view), action) for rect, action in self.hits[before:] if rect.colliderect(view)]
        if self.reach:
            size = max(48, view.h * view.h // (len(items) * high))
            look.card(self.screen, look.PRESSED, (x + w + 13, top + int((view.h - size) * self.offset / self.reach), 6, size), 3)

    # ---- the sleep screen ----
    def sun(self):
        """The hours of sunrise and sunset in SARA's town, or None."""
        return (self.around.get("weather") or {}).get("sun")

    def page_sleep(self, scene, now):
        if self.room is None or self.room.name != scene:
            self.room = lofi.Scene(scene, self.font(30, "black"))
        self.room.play(self.cover)
        clock = datetime.datetime.now()
        alerts, events = self.alerts(), self.upcoming(clock)
        weather = self.around.get("weather")
        key = scene, clock.strftime("%H:%M %x"), alerts, events, weather, self.music.get("title"), self.music.get("artist"), self.online
        whole = key != self.room_key
        if whole or self.room.poured > self.poured:  # another minute, or the glass was tapped
            self.poured = self.room.poured
            whole = self.room.set_time(clock, self.sun()) or whole
        if key != self.room_key:
            if self.room_key is None or set(alerts) - set(self.room_key[2]):
                self.awake_at = now  # just fallen asleep, or something new to see: the cards show themselves
            self.room_key = key
            self.room.front = self.room.ledge.copy()
            screen, self.screen = self.screen, self.room.front
            try:
                self.write_sleep(clock, weather)
                self.cards = {}
                for name, area, write in (("alerts", CARDS[0], lambda: self.write_card(CARDS[0], "Alerts", "bell", alerts, "All good at home")),
                                          ("events", CARDS[1], lambda: self.write_card(CARDS[1], "Coming up", "calendar", events, "Nothing planned")),
                                          ("swipe", SWIPE, self.write_swipe)):
                    self.screen = pygame.Surface((W, H), pygame.SRCALPHA)
                    write()
                    self.cards[name] = self.screen.subsurface(area).copy(), pygame.Rect(area).topleft, {}
            finally:
                self.screen = screen
        if self.shine > 0.5:  # while it is faded away, a touch only brings it back
            self.hits.append((pygame.Rect(CARDS[0]), lambda: self.go("Low" if self.low else "Home")))
        if self.around and not self.around.get("town", weather):
            self.hits.append((pygame.Rect(40, 212, 428, 66), self.open_town))
        for area, step in ((LOUDER, 5), (QUIETER, -5)):  # hidden: nothing shows until they are touched
            if self.music.get("here") and self.music.get("title"):
                self.hits.append((pygame.Rect(area), lambda step=step: self.set_volume(step)))
        x, y = lofi.DISC_AT
        self.hits.append((pygame.Rect(x - 124, y - 124, 248, 248), lambda: self.go("Music")))
        toast = self.toast and now < self.toast_until
        nudge = now - self.nudged
        rain = (weather or {}).get("picture") == "rain"
        places = self.room.draw(self.screen, now, rain, bool(self.music.get("playing")), whole or bool(toast) or nudge < 0.9,
                                self.over_sleep(now))
        hop = -abs(math.sin(nudge * 7)) * 14 * (1 - nudge / 0.9) if nudge < 0.9 else 0
        if whole or toast or nudge < 0.9:
            if nudge < 0.9:
                self.icon("up", W // 2, int(716 + hop), 34, TEXT)
            self.draw_toast(now)
            self.room.shown = dict(self.room.shown) if not toast and nudge >= 0.9 else {}  # painted anew after it
            places = None
        self.pause = 45 if self.music.get("playing") else 60  # about twelve pictures a second suit the scene, and more the record
        return places

    def over_sleep(self, now):
        """The cards, the song's words and the volume, as pieces for the scene."""
        pieces, passed = {}, min(0.2, now - self.shine_at)
        self.shine_at = now
        aim = 1 if self.held or now - self.awake_at < AWAKE else 0
        self.shine = min(1, self.shine + passed / 0.5) if aim else max(0, self.shine - passed / 2)  # up quickly, down slowly
        level = round(self.shine * 14)
        for name, (card, place, seen) in self.cards.items():
            if not level:
                break
            if level not in seen:
                seen[level] = card.copy()
                seen[level].set_alpha(255 * level // 14)
            pieces["card-" + name] = seen[level], place, True
        for n, words, far, bright in self.verses(now):
            right, middle, wide = VERSE_AT
            image = self.verse_picture(words, (38, 33, 28, 24), wide, bright, True)
            pieces["verse%d" % n] = image, (right + SOFT - image.get_width(), int(middle + far * 58) - image.get_height() // 2), True
        gone = now - self.volume_at
        if self.volume is not None and gone < 2:
            level = round(min(1, (2 - gone) / 0.5) * 8)
            image = self.volume_picture(self.volume, level)
            pieces["volume"] = image, (44, 366), True
        return pieces

    def volume_picture(self, loud, level):
        key = "volume", loud, level
        if key not in self.circles:
            if len(self.circles) > 150:
                self.circles.clear()
            screen, self.screen = self.screen, pygame.Surface((300, 104), pygame.SRCALPHA)
            try:
                self.glass((0, 0, 300, 104))
                self.icon("speaker", 40, 38, 30, ACCENT)
                self.text("{}%".format(loud), 276, 38, 38, TEXT, "black", "midright")
                self.text("Volume", 66, 38, 23, TEXT, True, "midleft")
                look.card(self.screen, RAISED, (24, 74, 252, 10), 5)
                if loud:
                    look.card(self.screen, ACCENT, (24, 74, max(10, 252 * loud // 100), 10), 5)
                image = self.screen
            finally:
                self.screen = screen
            image.set_alpha(int(255 * level / 8))
            self.circles[key] = image
        return self.circles[key]

    def glass(self, rect):
        """A see-through card."""
        rect = pygame.Rect(rect)
        key = "glass", rect.size
        if key not in self.circles:
            big = pygame.Surface((rect.w * 2, rect.h * 2), pygame.SRCALPHA)
            pygame.draw.rect(big, (255, 255, 255, 46), big.get_rect(), border_radius=48)
            pygame.draw.rect(big, (8, 18, 30, 150), big.get_rect().inflate(-4, -4), border_radius=46)
            self.circles[key] = pygame.transform.smoothscale(big, rect.size)
        self.screen.blit(self.circles[key], rect)

    def write_sleep(self, clock, weather):
        self.text(clock.strftime("%H:%M"), 44, 18, 136, TEXT, "black", shade=True)
        self.text(clock.strftime("%A, %-d %B"), 50, 178, 30, TEXT, True, shade=True)
        if weather:
            degrees = "{}°".format(weather["temperature"])
            self.icon(weather["picture"], 70, 249, 40, ACCENT if weather["picture"] == "sun" else TEXT)
            self.text(degrees, 100, 248, 46, TEXT, "black", "midleft", shade=True)
            left = 113 + self.font(46, "black").size(degrees)[0]
            self.text(weather["words"], left, 238, 22, TEXT, True, "midleft", 468 - left, shade=True)
            self.text(weather["place"], left, 262, 19, TEXT, anchor="midleft", width=468 - left, shade=True)
        elif self.around.get("town"):
            self.text("The weather can't be reached right now", 50, 246, 22, TEXT, anchor="midleft", width=418, shade=True)
        elif self.around:
            self.glass((44, 222, 330, 48))
            self.icon("sun", 72, 246, 28, ACCENT)
            self.text("Set your town for the weather", 94, 246, 20, TEXT, True, "midleft", 270)
        if self.music.get("title"):
            self.text(self.music["title"], 984, 700, 24, TEXT, True, "midright", 220)
            self.text(self.music["artist"], 984, 730, 20, MUTED, anchor="midright", width=220)

    def write_card(self, area, title, picture, rows, nothing):
        left, top, wide, high = area
        self.glass(area)
        self.icon(picture, left + 36, 68, 28, ACCENT)
        self.text(title, left + 60, 68, 24, TEXT, True, "midleft")
        if len(rows) > 3:
            self.text("{} more".format(len(rows) - 3), left + wide - 22, 69, 19, MUTED, anchor="midright")
        if not rows:
            self.text(nothing, left + 24, 126, 23, MUTED, anchor="midleft")
        for n, (words, note, urgent) in enumerate(rows[:3]):
            y = 116 + n * 48
            look.card(self.screen, WARN if urgent else ACCENT if title == "Alerts" else look.HUES["Camera"], (left + 24, y - 15, 5, 30), 2)
            room = self.font(19, True).size(note)[0] + 14 if note else 0
            self.text(words, left + 42, y, 23, TEXT, anchor="midleft", width=wide - 64 - room)
            self.text(note, left + wide - 22, y, 19, WARN if urgent else MUTED, True, "midright")

    def write_swipe(self):
        self.icon("up", W // 2, 738, 26, TEXT)
        self.text("Swipe up for SARA", W // 2, 768, 21, TEXT, True, "center")

    def alerts(self):
        """What needs someone now: (words, note, is it urgent)."""
        rows = [("Can't reach the inventory", "", True)] if self.online is False else []
        for item in self.expiring():
            words, color = self.expiry(item)
            if color == WARN and item["quantity"] > 0:
                rows.append((item["name"], {"Expires today": "Today", "Expires tomorrow": "Tomorrow"}.get(words, words), words != "Expires tomorrow"))
        rows += [(a["message"], "", a["out"]) for a in sorted(self.low, key=lambda a: not a["out"])]
        if self.wake_word["state"] == "problem":
            rows.append(("SARA has no microphone", "", False))
        return rows + [(q["text"], "", False) for q in self.questions]

    def upcoming(self, clock):
        """The calendar's events, and food to use within a week."""
        today, found = clock.date(), []
        for e in self.around.get("events") or []:
            at = datetime.datetime.fromisoformat(e["at"])
            day = max(at.date(), today)
            found.append((day, "" if e["whole"] or at.date() < today else at.strftime("%H:%M"), e["title"]))
        for item in self.items:
            if item["expires_on"] and item["quantity"] > 0:
                day = datetime.date.fromisoformat(item["expires_on"])
                if 2 <= (day - today).days <= 7:
                    found.append((day, "", "Use up " + item["name"]))

        def named(day, at):
            gone = (day - today).days
            word = "Today" if gone == 0 else "Tomorrow" if gone == 1 else day.strftime("%A")[:3] if gone < 7 else day.strftime("%-d %b")
            return (at if gone == 0 else word + " " + at) if at else word
        return [(title, named(day, at), False) for day, at, title in sorted(found)]

    def ask_around(self):
        def work():
            try:
                self.post({"around": call("/around", timeout=30)})
            except (ApiError, OSError, ValueError):
                pass  # an older server, or none: the clock is enough
        threading.Thread(target=work, daemon=True).start()

    def watch_around(self):
        while self.running:
            self.ask_around()
            time.sleep(60 if self.around else 15)

    # ---- Spotify ----
    def ask_music(self):
        """What plays on SARA's own speaker (host/player.py), or else on the Spotify account that was connected."""
        try:
            here = dict({"step": "missing"}, **host("music_state", 10))
        except (ApiError, OSError, ValueError):
            here = {"step": "missing"}  # an older service, or none
        own = here["step"] == "ready" and (here["active"] or not self.around.get("music"))
        if not own and not self.around.get("music"):
            self.post({"music": {"step": here["step"]}})
            return
        try:
            now = dict(here, here=True, device="SARA" if here["title"] else "") if own else call("/music")
            if now["cover"] != self.cover_url:
                picture = None
                if now["cover"]:
                    picture = pygame.image.load(io.BytesIO(base64.b64decode(host("music_cover")["picture"]) if own else fetch("/music/cover")))
                    if picture.get_width() > 1000 or picture.get_height() > 1000:
                        picture = None
                self.post({"cover": picture, "url": now["cover"]})
            self.post({"music": dict(now, asked=time.monotonic())})
            self.find_lyrics(now)
        except ApiError as e:
            if own:  # only the cover is missing
                self.post({"cover": None, "url": now["cover"]})
                self.post({"music": dict(now, asked=time.monotonic())})
            else:
                self.post({"music": {"problem": str(e)}})
        except (OSError, ValueError, KeyError, pygame.error):
            pass  # the record goes on turning; the next try is soon

    def watch_music(self):
        while self.running:
            if self.page in ("Sleep", "Music"):
                self.ask_music()
            quick = 1 if self.around.get("music") and not self.music.get("here") else 2  # the Pi itself may be asked more often
            time.sleep(4 if quick == 1 else 2)

    def find_lyrics(self, now):
        song = now["title"], now["artist"], now["long"]
        if song == self.lyrics["song"]:
            return
        self.lyrics = {"song": song, "lines": []}
        if not (now["title"] and now["artist"] and now["long"]):
            return

        def work():
            try:
                lines = call("/lyrics", dict(zip(("title", "artist", "long"), song)), timeout=60)["lines"]
                lines = [(at, words.strip("♪♫ ") or "• • •") for at, words in lines]
                if all(self.verse_runs(words, 30) for _, words in lines):  # a script SARA can't write: better none than boxes
                    self.post({"lyrics": lines, "song": song})
            except (ApiError, OSError, ValueError, KeyError, TypeError):
                pass  # an older server, or nothing found: the song plays without words
        threading.Thread(target=work, daemon=True).start()

    def song_at(self, now):
        """Where the song is, in ms."""
        music = self.music
        gone = int((now - music["asked"]) * 1000) if music.get("playing") else 0
        return min(music.get("long") or 0, (music.get("at") or 0) + gone)

    def verses(self, now):
        """The line being sung and those around it: (number, words, place from the middle, brightness 0 to 1)."""
        lines = self.lyrics["lines"]
        if not lines or not self.music.get("title"):
            return []
        at = self.song_at(now) - (HEARD_LATER if self.music.get("here") else 0)
        line = bisect.bisect_right(lines, at, key=lambda one: one[0]) - 1
        if line != self.verse["at"]:
            near = self.verse["at"] is not None and abs(line - self.verse["at"]) == 1
            self.verse = {"at": line, "since": now if near else -99, "from": self.verse["at"]}
        part = min(1, (now - self.verse["since"]) / 0.55)
        part = part * part * (3 - 2 * part)
        middle = line if part == 1 else self.verse["from"] + (line - self.verse["from"]) * part
        found = []
        for n in range(max(0, line - 2), min(len(lines), line + 3)):
            far = abs(n - middle)
            bright = 1 - far / 2
            if bright > 0.02:
                found.append((n, lines[n][1], n - middle, bright))
        return found

    def verse_picture(self, words, sizes, width, bright, shade):
        """One line of the song, small enough to fit, in twelve steps of brightness. shade: with a soft shadow."""
        level = max(1, round(bright * 12))
        key = "verse", words, sizes, width, shade
        if key not in self.words:
            def long(size):
                return sum(font.size(part)[0] for font, part in self.verse_runs(words, size))
            size = next((s for s in sizes if long(s) <= width), sizes[-1])
            while long(size) > width:
                words = words[:-2].rstrip("… ") + "…"
            base = SOFT + int(size * 1.35)  # all scripts stand on one line, and the letters' middle is the picture's
            image = pygame.Surface((long(size) + 2 * SOFT, int(size * 2.1) + 2 * SOFT), pygame.SRCALPHA)

            def write(on, color, down=0):
                x = SOFT
                for font, part in self.verse_runs(words, size):
                    on.blit(font.render(part, True, color), (x, base - font.get_ascent() + down))
                    x += font.size(part)[0]
            if shade:
                dark = pygame.Surface(image.get_size(), pygame.SRCALPHA)
                write(dark, (4, 10, 18), 2)
                small = pygame.transform.smoothscale(dark, (max(1, image.get_width() // 5), max(1, image.get_height() // 5)))
                soft = pygame.transform.smoothscale(small, image.get_size())
                image.blit(soft, (0, 1))
                image.blit(soft, (0, 1))
                dark.set_alpha(120)
                image.blit(dark, (1, 0))
            write(image, TEXT)
            if len(self.words) > 500:
                self.words.clear()
            self.words[key] = {12: image}
        seen = self.words[key]
        if level not in seen:
            seen[level] = seen[12].copy()
            seen[level].set_alpha(255 * level // 12)
        return seen[level]

    def set_volume(self, step):
        """Shows the new volume at once, and sends only the last one when someone taps quickly."""
        loud = self.volume if self.volume is not None else self.music.get("volume")
        if not self.music.get("here") or not isinstance(loud, int):
            return False
        near = loud // 5 * 5 + (5 if step > 0 and loud % 5 else 0)  # 42 goes to 45 or 40, then by fives
        self.volume, self.volume_at = max(0, min(100, near if loud % 5 else loud + step)), time.monotonic()
        idle, self.volume_sent = self.volume_sent, False
        if idle:
            threading.Thread(target=self.send_volume, daemon=True).start()
        return True

    def send_volume(self):
        sent = None
        while sent != self.volume:
            sent = self.volume
            try:
                host("music_press", 10, press="volume", volume=sent)
            except (ApiError, OSError, ValueError) as e:
                self.post({"say": str(e) if isinstance(e, ApiError) else "The volume did not change."})
                break
        self.volume_sent = True

    def press_music(self, press, **values):
        here = self.music.get("here")
        self.music = dict(self.music, **({"playing": press == "play"} if press in ("play", "pause") else values))

        def work():
            try:
                if here:
                    host("music_press", 10, press=press, **values)
                else:
                    call("/music", {"press": press})
                time.sleep(0.6)  # Spotify needs a moment before it tells the new song
            except ApiError as e:
                self.post({"say": str(e)})
            except (OSError, ValueError):
                self.post({"say": "Can't reach Spotify."})
            self.ask_music()
        threading.Thread(target=work, daemon=True).start()

    def page_music(self, x, w):
        now, music = time.monotonic(), self.music
        self.heading(x, w, "Music", actions=[("Disconnect", "close", self.leave_spotify)]
                     if self.around.get("music") and not music.get("here") else [])
        playing, size = bool(music.get("playing")), 440
        if self.discs.get("cover", 0) is not self.cover:
            self.discs = {"cover": self.cover, "platter": lofi.platter(size), "label": lofi.label(self.cover, size),
                          "sheen": lofi.sheen(size), "spin": lofi.Spin()}
        d = self.discs
        cx, cy = x + 260, 420
        self.put(self.glow(560, look.HUES["Music"], 0.2), cx, cy)
        self.put(d["platter"], cx, cy)
        self.put(lofi.turned(d["label"], d["spin"].on(now, playing)), cx, cy)
        self.put(d["sheen"], cx, cy)
        self.pause = 60
        left, wide = x + 560, w - 560
        if not self.around.get("music") and not music.get("here"):
            self.invite_music(left, wide, music.get("step"))
            return
        if music.get("problem") and not music.get("here"):
            self.text("Spotify", left, 250, 40, TEXT, "black")
            self.paragraph(music["problem"], left, 316, wide, 26, WARN, 4)
            return
        title = music.get("title")
        verses = self.verses(now)
        end = self.paragraph(title or "Nothing is playing", left, 132 if verses else 216, wide, 40, TEXT, 2, "black")
        self.text(music.get("artist") if title else "In the Spotify app, play a song and pick SARA." if music.get("here")
                  else "Play something in the Spotify app.", left, end + 6, 27, MUTED, width=wide)
        if music.get("here") and self.music.get("problem"):
            self.paragraph(music["problem"], left, end + 48, wide, 21, WARN, 2)
        elif music.get("device"):
            self.text("On " + music["device"], left, end + 48, 21, look.HUES["Music"], width=wide)
        for _, words, far, bright in verses:
            image = self.verse_picture(words, (27, 23, 20), wide, bright, True)
            self.screen.blit(image, image.get_rect(midleft=(left - SOFT, int(372 + far * 42))))
        if verses and now - self.verse["since"] < 0.6:
            self.pause = 40
        if music.get("long"):
            at = self.song_at(now)
            look.card(self.screen, RAISED, (left, 452, wide, 8), 4)
            look.card(self.screen, look.HUES["Music"], (left, 452, max(8, int(wide * at / music["long"])), 8), 4)
            for place, ms, anchor in ((left, at, "topleft"), (left + wide, music["long"], "topright")):
                self.text("{}:{:02}".format(ms // 60000, ms // 1000 % 60), place, 472, 20, MUTED, anchor=anchor)
        middle = left + wide // 2
        self.button((middle - 184, 536, 104, 96), "Previous", lambda: self.press_music("previous"), size=30, icon="previous", bare=True)
        self.button((middle - 64, 520, 128, 128), "Pause" if playing else "Play", lambda: self.press_music("pause" if playing else "play"),
                    True, 40, icon="pause" if playing else "play", bare=True)
        self.button((middle + 80, 536, 104, 96), "Next", lambda: self.press_music("next"), size=30, icon="following", bare=True)
        loud = self.volume if self.volume is not None else music.get("volume")
        if music.get("here") and title and isinstance(loud, int):
            self.button((left, 548, 72, 72), "Quieter", lambda: self.set_volume(-5), size=26, icon="minus", bare=True)
            self.button((left + wide - 72, 548, 72, 72), "Louder", lambda: self.set_volume(5), size=26, icon="plus", bare=True)
            self.text("Volume {}%".format(loud), middle, 664, 20, MUTED, anchor="midtop")

    def invite_music(self, left, wide, step):
        """How to get music on SARA's own speaker, depending on how far the Pi is."""
        self.text("Your music, here", left, 190, 44, TEXT, "black")
        if step == "waiting":
            for i, (line, note) in enumerate([("Open Spotify on your phone", "On the same Wi-Fi as SARA."),
                                              ("Play a song", "Then tap the small devices icon under it."),
                                              ("Pick SARA", "The music moves here.")]):
                y = 280 + i * 108
                look.card(self.screen, RAISED, (left, y, 48, 48), 24)
                self.text(str(i + 1), left + 24, y + 24, 24, TEXT, True, "center")
                self.text(line, left + 66, y + 24, 28, TEXT, True, "midleft", wide - 66)
                self.paragraph(note, left + 66, y + 48, wide - 66, 21, MUTED, 2)
            return
        words = {None: "Looking for Spotify on this Pi.", "starting": "Spotify is starting. This takes a few seconds.",
                 "key": "SARA can be a speaker in your Spotify app. One step is left: save your Spotify key on the Pi with "
                        "sudo ./spotify-key.sh",
                 "expired": "Spotify's player on this Pi is too old. Run update.sh on the Pi to get the new one."}.get(
            step, "SARA can be a speaker in your Spotify app. Run update.sh on the Pi to add it.")
        end = self.paragraph(words, left, 264, wide, 26, WARN if step == "expired" else MUTED, 5)
        if step in ("missing", "key"):
            self.paragraph("Or only show and control what plays on your other speakers:", left, max(end + 30, 440), wide, 22, MUTED, 2)
            self.button((left, max(end + 100, 510), 340, 80), "Connect Spotify", self.open_spotify, size=26, icon="phone")

    # ---- connecting Spotify: a phone scans the code, and this page follows how far it is ----
    def open_spotify(self):
        self.go("Spotify")
        self.joining, self.join_code = {}, None

        def ready(found):
            if isinstance(found, ApiError):
                return
            self.join_code = self.code_picture(found["url"], 460)
            threading.Thread(target=self.follow_spotify, args=(self.join_code,), daemon=True).start()
        self.load("spotify", "/music/connect", {}, then=ready)

    def follow_spotify(self, code):
        while self.running and self.page == "Spotify" and self.join_code is code:
            try:
                self.post({"joining": call("/music/connect"), "code": code})
            except (ApiError, OSError, ValueError):
                pass
            time.sleep(1.5)

    def receive_joining(self, found, code):
        if self.page != "Spotify" or self.join_code is not code:
            return
        if found["connected"]:
            self.around = dict(self.around, music=True)
            self.go("Music")
            self.show_toast("Spotify is connected")
        elif not found["step"]:
            self.open_spotify()  # the code is too old: another one
        else:
            self.joining = found

    def page_spotify(self, x, w):
        now = time.monotonic()
        self.heading(x, w, "Connect Spotify", "Music")
        box = pygame.Rect(x, 136, 492, 492)
        look.card(self.screen, (255, 255, 255), box, 32)
        problem = self.loaded.get("spotify")
        if self.join_code:
            self.screen.blit(self.join_code, self.join_code.get_rect(center=box.center))
        elif isinstance(problem, ApiError):
            self.paragraph(str(problem), x + 30, 340, 432, 25, look.BG, 4)
        left, wide = x + 548, w - 548
        for i, (line, note) in enumerate([
                ("Scan this with your phone", "On the same Wi-Fi as SARA. If the browser warns you, choose Advanced, then continue."),
                ("Follow the steps there", "The first time takes about five minutes. Spotify Premium is needed."),
                ("Sign in on Spotify's own page", "SARA never sees your password. It may only see what plays, and press play, pause and skip.")]):
            y = 144 + i * 124
            look.card(self.screen, RAISED, (left, y, 48, 48), 24)
            self.text(str(i + 1), left + 24, y + 24, 24, TEXT, True, "center")
            self.text(line, left + 66, y + 24, 28, TEXT, True, "midleft", wide - 66)
            self.paragraph(note, left + 66, y + 48, wide - 66, 21, MUTED, 3)
        step, problem = self.joining.get("step"), self.joining.get("problem")
        rect = pygame.Rect(left, 540, wide, 88)
        look.card(self.screen, PANEL, rect, 24)
        for n in range(3):  # the dots walk while SARA waits
            size = 5 + int(4 * max(0, math.sin(now * 4 - n * 0.8)))
            self.put(self.disc(size * 2, WARN if problem else look.HUES["Music"]), left + 34 + n * 22, rect.centery)
        self.paragraph(problem or {"opened": "Your phone is here. Follow the steps on it.", "signing": "Waiting for you to sign in at Spotify."}.get(
            step, "Waiting for your phone"), left + 104, rect.centery - (28 if problem else 14), wide - 124, 22, WARN if problem else TEXT, 2, True)
        self.pause = min(self.pause, 80)

    def leave_spotify(self):
        self.go("Unlink")

    def page_unlink(self, x, w):
        self.heading(x, w, "Disconnect Spotify?", "Music")
        self.paragraph("The record stops showing your music, and SARA forgets the key. What is playing goes on. "
                       "You can connect again at any time.", x, 124, w, 27, MUTED)

        def gone(found):
            if not isinstance(found, ApiError):
                self.around, self.music = dict(self.around, music=False), {}
                self.cover, self.cover_url = None, ""
                self.go("Music")
                self.show_toast("Spotify is disconnected")
        self.button((x, 260, 320, 88), "Keep it", lambda: self.go("Music"), size=27)
        self.button((x + 336, 260, 320, 88), "Disconnect", lambda: self.load("unlink", "/music/disconnect", {}, then=gone), "danger", 27, icon="close")

    # ---- pages ----
    def page_home(self, x, w):
        now = datetime.datetime.now()
        self.text(now.strftime("%H:%M"), x - 4, 14, 128, TEXT, "black", shade=True)
        self.text(now.strftime("%A, %-d %B"), x, 164, 30, TEXT, True, shade=True)
        if self.questions:
            words = self.questions[0]["text"]
            wide = min(860, self.font(23, True).size(words)[0] + 88)
            self.button((x, 212, wide, 52), words, lambda: self.go("Question"), True, 23, icon="sparkle")
        out = sum(1 for i in self.items if i["quantity"] <= 0)

        def stock(show=None):
            self.go("Inventory")
            self.filters = {"Show": show} if show else {}
        known = self.items or self.online
        for i, (value, label, color, action) in enumerate([
                (len(self.items) - out, "in stock", look.HUES["Inventory"], stock),
                (out, "run out", WARN if out else MUTED, lambda: stock("Run out" if out else None)),
                (len(self.shopping), "to buy", look.HUES["Shopping"], lambda: self.go("Shopping"))]):
            box = pygame.Rect(x + i * 196, 288, 184, 96)
            lit = self.pressable(box, label, action)
            look.card(self.screen, look.PRESSED if lit else PANEL, box, 20)
            number = str(value) if known else "–"
            self.text(number, box.x + 22, box.centery, 52, color, "black", "midleft")
            self.text(label, box.x + 34 + self.font(52, "black").size(number)[0], box.centery + 4, 23, TEXT, anchor="midleft")
        self.button((x + 588, 288, 264, 96), "Scan barcode", self.start_scan, bool(CAM), 26, bool(CAM), icon="barcode")
        self.button((x + 864, 288, w - 864, 96), "Add an item", self.add_by_hand, size=26, icon="plus")
        soon, half = self.expiring(), (w - 16) // 2
        wide = half if self.low else w
        look.card(self.screen, PANEL, (x, 400, wide, 376), 24)
        self.text("Use these first", x + 24, 434, 28, TEXT, True, "midleft")
        if not soon:
            self.empty(x + 24, 488, "Nothing expires in the next 5 days." if self.items else "No items yet. Add your first one.", wide - 48)
        for i, item in enumerate(soon[:4 if self.low else 8]):
            left, y = x + 24 + i // 4 * (half + 8), 470 + i % 4 * 75
            self.emoji(self.picture_of(item), left + 26, y + 32, 48)
            self.text(item["name"], left + 66, y + 4, 26, width=half - 260)
            self.text(amount(item["quantity"], item["unit"]), left + 66, y + 38, 20, MUTED)
            label, color = self.expiry(item)
            self.text(label, left + half - 48, y + 32, 23, color, True, "midright")
        if soon:
            self.hits.append((pygame.Rect(x, 400, wide, 376), lambda: stock("Use soon")))
        if not self.low:
            return
        left = x + half + 16
        lit = self.pressable((left, 400, half, 376), "Running low", lambda: self.go("Low"))
        look.card(self.screen, RAISED if lit else PANEL, (left, 400, half, 376), 24)
        self.text("Running low", left + 24, 434, 28, TEXT, True, "midleft")
        more = len(self.low) - 4
        self.text("{} more".format(more) if more > 0 else "See all", left + half - 52, 434, 22, MUTED, anchor="midright")
        self.icon("forward", left + half - 34, 435, 22, MUTED)
        for i, alert in enumerate(self.low[:4]):
            y = 502 + i * 75
            look.card(self.screen, WARN if alert["out"] else ACCENT, (left + 24, y - 24, 6, 48), 3)
            self.text(alert["message"], left + 46, y, 24, TEXT, anchor="midleft", width=half - (208 if alert["on_list"] else 70))
            if alert["on_list"]:
                self.text("On the list", left + half - 24, y, 20, MUTED, anchor="midright")

    def page_low(self, x, w):
        self.heading(x, w, "Running low", "Home")
        if not self.low:
            self.empty(x, 150, "Nothing is running low.", picture="check")
        for y, alert in self.rows(x, w, 116, self.low):
            self.row(x, y, w)
            better = alert.get("suggestion") or alert.get("where") or ""
            self.text(alert["message"], x + 22, y + (8 if better else 22), 26, WARN if alert["out"] else TEXT, width=w - 290)
            self.text(better, x + 22, y + 44, 21, ACCENT if alert.get("suggestion") else MUTED, width=w - 290)
            self.button((x + w - 242, y + 8, 234, 60), "On the list" if alert["on_list"] else "Add to shopping",
                        lambda a=alert: self.send("/shopping", {"product_id": a["product_id"], "owner_id": a.get("owner_id")},
                                                  "Added to shopping"), enabled=not alert["on_list"], size=21,
                        icon="check" if alert["on_list"] else "bag")

    # ---- "How did you like it?" ----
    def page_question(self, x, w):
        self.heading(x, w, "How was it?", "Home")
        if not self.questions:
            self.empty(x, 150, "No more questions. Thank you!", picture="heart")
            return
        question = self.questions[0]
        y = self.paragraph(question["text"], x, 170, w, 44, TEXT, 3, True)
        self.text("For {}. ".format(question["person"] or "everyone at home") + "SARA uses this when it picks what to buy.",
                  x, y + 12, 24, MUTED, width=w)

        def reply(**body):
            self.questions = [q for q in self.questions if q["id"] != question["id"]]
            self.send("/questions/{}".format(question["id"]), body, "Skipped" if "skip" in body else "Thank you")
            if not self.questions:
                self.go("Home")
        for i, (label, liking) in enumerate(FEELINGS):
            self.button((x + i * 285, 400, 273, 130), label, lambda n=liking: reply(liking=n), size=29)
        self.button((x, 562, 273, 76), "Skip", lambda: reply(skip=True))

    # ---- the wallpaper ----
    def page_wallpaper(self, x, w):
        self.heading(x, w, "Wallpaper")
        self.text("The time of day on the sleep screen, and softly behind every page.", x, 112, 25, MUTED)
        names = {"auto": "Follow the day", "dawn": "Early morning", "day": "Daytime", "dusk": "Evening", "night": "Night"}
        for i, (scene, label) in enumerate(names.items()):
            box = pygame.Rect(x + i % 3 * 380, 166 + i // 3 * 310, 368, 294)
            used = scene == self.scene
            lit = self.pressable(box, label, lambda s=scene: self.choose_scene(s))
            look.card(self.screen, look.CHOSEN if used else look.PRESSED if lit else PANEL, box, 22)
            self.screen.blit(self.small_scene(scene), (box.x + 12, box.y + 12))
            self.text(label, box.x + 20, box.bottom - 30, 25, look.ON_CHOSEN if used else TEXT, True, "midleft")
            if used:
                self.icon("check", box.right - 36, box.bottom - 30, 30, look.ON_CHOSEN)

    def small_scene(self, scene):
        """The sleep screen, small. For "auto", a slice of each time of day."""
        if scene not in self.scenes:
            names = look.SCENES if scene == "auto" else [scene]
            picture, part = pygame.Surface((344, 222)), 344 // len(names)
            for n, name in enumerate(names):
                room = lofi.backdrop(name, datetime.datetime(2026, 1, 1, 12))
                room.blit(look.wallpaper(name + "-ledge", alpha=True), (0, 0))
                small = pygame.transform.smoothscale(room, (344, 222))
                picture.blit(small, (n * part, 0), (n * part, 0, part, 222))
            self.scenes[scene] = picture
        return self.scenes[scene]

    def choose_scene(self, scene):
        self.scene = scene

        def work():
            try:
                host("look_set", 10, scene=scene)
            except (ApiError, OSError, ValueError):
                self.post({"say": "SARA will forget this wallpaper when it restarts. Run update.sh on the Pi."})
        threading.Thread(target=work, daemon=True).start()

    def remember_scene(self):
        for _ in range(5):  # the Pi's service may start later than the screen
            try:
                scene = host("look_get", 10).get("scene")
                if scene:
                    self.post({"scene": scene})
                return
            except (ApiError, OSError, ValueError):
                time.sleep(4)

    # ---- getting to know someone: a few questions, on the Talk page ----
    def open_chat(self, person):
        self.go("Talk")
        self.ask_backend("", "/people/{}/chat".format(person["id"]), {},
                         {"person": person["id"], "name": person["name"], "open": True, "asked": 0, "of": 0, "noted": []})

    def tell_chat(self, chat, said):
        self.go("Talk")
        self.ask_backend(said, "/people/{}/chat/answer".format(chat["person"]), {"text": said}, chat)

    def type_in_chat(self):
        talk, path = self.talk, "/people/{}/chat".format(self.talk["chat"]["person"])

        def back():
            self.go("Talk")
            self.ask_backend("", path, None, talk["chat"])
        self.open_write(talk["reply"], "Your answer", lambda said: self.tell_chat(talk["chat"], said), back)

    def show_about(self, chat):
        person = next((p for p in self.people if p["id"] == chat["person"]), None)
        if person:
            self.open_about(person)
        else:
            self.go("People")

    def sara(self, x, y, size):
        """SARA's face: the logo, with bars that move with what she does."""
        mood = self.mood()
        if mood:
            self.pause = min(self.pause, 90)
        self.screen.blit(self.big_mark if size == 168 else self.chat_mark, (x, y))
        u = size / 100
        for n, tall in enumerate(look.talking(time.monotonic(), mood)):
            high = int((9 + 33 * tall) * u)
            look.card(self.screen, ON_ACCENT, (x + int((29 + n * 16.5) * u), y + int(52 * u) - high // 2, int(9 * u), high), int(4.5 * u))

    def bubble(self, s, x, y, w, size, lines, mine=False):
        """Something said. mine: by a person, on the right. Returns the y below it."""
        rows = self.wrap(s, w - 56, size, lines)
        wide = min(w, max(self.font_for(row, size).size(row)[0] for row in rows) + 56)
        box = pygame.Rect(x + w - wide if mine else x, y, wide, int(len(rows) * size * 1.35) + 34)
        look.card(self.screen, RAISED if mine else PANEL, box, 26)
        corner = pygame.Rect(0, 0, 26, 26)  # the corner towards the speaker is square
        if mine:
            corner.bottomright = box.bottomright
        else:
            corner.topleft = box.topleft
        self.screen.fill(RAISED if mine else PANEL, corner)
        self.paragraph(s, box.x + 28, box.y + 15, w - 56, size, TEXT, lines)
        return box.bottom

    def page_chat(self, x, w):
        talk, chat = self.talk, self.talk["chat"]
        about = chat.get("about") if chat["open"] else ""  # SARA asks about the name itself
        self.heading(x, w - 190, "A quick question" if about else "Getting to know " + chat["name"])
        if chat["open"] and chat["asked"] and not about:
            self.text("Question {} of {}".format(chat["asked"], chat["of"]), x + w, 46, 22, MUTED, anchor="midright")
            for n in range(chat["of"]):
                look.card(self.screen, ACCENT if n < chat["asked"] else RAISED, (x + w - (chat["of"] - n) * 20 + 4, 66, 16, 8), 4)
        y = 112
        if talk["text"]:
            self.text("You said: " + talk["text"], x + w, y + 8, 23, MUTED, anchor="topright", width=w - 120)
            y += 48
        self.sara(x, y, 84)
        long = len(talk["reply"]) > 150
        self.bubble(talk["reply"], x + 104, y, w - 104, 27 if long else 35, 7 if long else 4)
        if chat["open"] and chat["noted"]:
            self.text("Noted so far", x + 104, 460, 22, ACCENT, True)
            self.paragraph("; ".join(chat["noted"]), x + 104, 492, w - 104, 24, TEXT, 2)
        if "asked_at" not in talk:
            return  # still on its way
        if not chat["open"]:
            self.button((x, 600, 380, 96), "What SARA knows", lambda: self.show_about(chat), True, 28, icon="sparkle")
            self.button((x + 396, 600, 220, 96), "Close", lambda: self.go("People"), size=28)
            return
        self.text(talk.get("hearing") or "", x, 562, 24, ACCENT)
        if talk.get("pending"):
            self.button((x, 600, 300, 96), "Yes", lambda: self.decide_talk("confirm"), True, 30, icon="check")
            self.button((x + 316, 600, 240, 96), "No", lambda: self.decide_talk("cancel"), size=30, icon="close")
        elif about == "back":
            self.button((x, 600, 300, 96), "Yes, that's me", lambda: self.tell_chat(chat, "yes"), True, 28, icon="check")
            self.button((x + 316, 600, 300, 96), "No, I'm new here", lambda: self.tell_chat(chat, "no"), size=28)
            if not talk.get("hearing"):
                self.button((x + 632, 600, 220, 96), "Speak", self.speak_in_chat, size=28, icon="mic")
        elif about == "last":
            if not talk.get("hearing"):
                self.button((x, 600, 300, 96), "Speak", self.speak_in_chat, True, 30, icon="mic")
            self.button((x + 316, 600, 300, 96), "Type my last name", self.type_in_chat, size=26, icon="pencil")
        else:
            if not talk.get("hearing"):
                self.button((x, 600, 300, 96), "Speak", self.speak_in_chat, True, 30, icon="mic")
            self.button((x + 316, 600, 220, 96), "Type", self.type_in_chat, size=28, icon="pencil")
            self.button((x + 552, 600, 220, 96), "Skip", lambda: self.tell_chat(chat, "skip"), size=28)
        if about:
            self.button((x + w - 240, 600, 240, 96), "Not now", lambda: self.tell_chat(chat, "skip"), size=28)
            return
        self.button((x + w - 240, 600, 240, 96), "Stop here", lambda: self.ask_backend(
            "", "/people/{}/chat/stop".format(chat["person"]), {}, chat), size=28)
        self.text("Spoken answers are kept on the Jetson, to learn the voice. You can delete them under About.",
                  x, 724, 21, MUTED, width=w)

    def with_sara(self):
        """SARA's own screen, with her in the middle. An answer or a chat has a page like the others."""
        return self.page == "Talk" and self.talk["state"] != "answer"

    def page_talk(self, x, w):
        if self.talk["state"] == "answer":
            self.ring = self.ring_to = 0
            if self.talk.get("chat"):
                return self.page_chat(x, w)
            self.heading(x, w, "Talk to SARA")
            self.show_answer(x, w)
            if self.talk.get("changed") and not self.talk.get("pending"):
                self.undo_button((x, 600, 380, 96))
            return
        now, state = time.monotonic(), self.talk["state"]
        if state != "idle":
            self.ring_to = 0
        self.move_ring(now)
        self.draw_sara(now, state)
        title, hint = {
            "idle": ("Say \"Hey Sara\"" if self.wake_word["state"] == "listening" else "Music is playing"
                     if self.wake_word["state"] == "music" else "Hello", "Tap me to open the pages"
                     if self.wake_word["state"] != "problem" else "I have no microphone right now. Tap me to open the pages"),
            "starting": ("Getting the microphone ready", "Wait a moment before you speak."),
            "listening": ("Listening. Speak now.", "I can barely hear you. Come closer or speak up."
                          if self.voice_levels and self.voice_peak < 0.3 and now - self.listened > 3 else "I stop by myself when you finish."),
            "thinking": ("Working it out", "Sending what you said to the Jetson."),
            "problem": ("That didn't work", self.talk.get("reply", ""))}[state]
        if self.ring < 0.3:
            drop = int(30 * self.ring)
            self.text(title, W // 2, 626 + drop, 44, WARN if state == "problem" else TEXT, "black", "center", 760)
            self.text(hint, W // 2, 676 + drop, 26, TEXT if state == "problem" else MUTED, anchor="center", width=760)
        if state == "idle":
            lit = self.pressable((8, 716, 72, 72), "Sleep", lambda: self.go("Sleep"))
            self.icon("moon", 44, 752, 38 if lit else 34, TEXT if lit else MUTED)
            self.undo_button((96, 716, 290, 64))
        if state in ("idle", "problem"):
            self.button((W - 208, 700, 176, 80), "Talk", self.start_talk, True, 28, not self.busy, icon="mic")
        if state == "listening":
            self.button((W - 208, 700, 176, 80), "I'm done", self.stop_recording, True, 26, icon="check")
        if state in ("starting", "listening", "thinking"):
            self.button((32, 700, 176, 80), "Cancel", self.drop_talk, size=26)
        if self.online is False:
            self.icon("offline", W - 52, 48, 32, WARN)

    def undo_button(self, rect):
        self.button(rect, "Undo the last command", lambda: self.ask_backend("Undo", "/undo", {}), size=20 if rect[2] < 300 else 26, icon="undo")

    # ---- SARA in the middle, and the pages around her ----
    def move_ring(self, now):
        step, self.ring_at = min(0.05, now - self.ring_at) / 0.55, now
        gap = self.ring_to - self.ring
        self.ring = self.ring_to if abs(gap) <= step or self.calm else self.ring + math.copysign(step * (1 if gap > 0 else 1.6), gap)

    def glow(self, size, color, strength):
        key = size, color, strength
        if key not in self.glows:
            self.glows[key] = lofi.glow(size, color, strength)
        return self.glows[key]

    def disc(self, size, color, edge=None):
        """A smooth circle, with a thin edge of another colour."""
        key = size, color, edge
        if key not in self.circles:
            if len(self.circles) > 150:
                self.circles.clear()
            big = pygame.Surface((size * 4, size * 4), pygame.SRCALPHA)
            pygame.draw.circle(big, edge or color, (size * 2, size * 2), size * 2)
            if edge:
                pygame.draw.circle(big, color, (size * 2, size * 2), size * 2 - 12)
            self.circles[key] = pygame.transform.smoothscale(big, (size, size))
        return self.circles[key]

    def put(self, image, x, y):
        self.screen.blit(image, image.get_rect(center=(int(x), int(y))))

    def draw_sara(self, now, state):
        cx, cy = MIDDLE
        mood = self.mood() if state != "problem" else ""
        hue = WARN if state == "problem" else ACCENT
        heard = max(self.voice_levels[-2:], default=0) if mood == "listening" else 0
        self.put(self.glow(560, hue, 0.24 + 0.08 * round(4 * heard)), cx, cy)
        # how strongly her rings move: with the voice while she listens
        want = {"listening": heard, "thinking": 0.3, "speaking": 0.5 + 0.3 * math.sin(now * 6)}.get(mood, 0.12)
        self.loud += (want - self.loud) * (0.6 if want > self.loud and mood == "listening" else 0.25)
        fade = 1 - self.ring * 0.75
        for color, ring in self.waves(now, mood, hue, fade):
            pygame.draw.aalines(self.screen, color, True, ring)
            pygame.draw.lines(self.screen, color, True, ring, 3)
        if mood == "speaking":  # her voice spreads out
            for n in range(3):
                t = (now * 0.6 + n / 3) % 1
                pygame.draw.circle(self.screen, look.mix(ACCENT, BG, 0.35 + 0.65 * t), (cx, cy), int(150 + 130 * t), 2)
        breath = int(2 * math.sin(now * 1.6)) + (int(6 * self.loud) if mood == "listening" else 0)
        self.pages_around(now, state)
        lit = self.pressable((cx - 125, cy - 125, 250, 250), "SARA", self.tap_sara, state in ("idle", "problem"))
        self.put(self.disc(248 + 2 * breath + (10 if lit else 0), PANEL, look.mix(PANEL, hue, 0.55)), cx, cy)
        self.sara(cx - 84, cy - 86, 168)
        self.pause = min(self.pause, 45)

    def waves(self, now, mood, hue, fade):
        """The lines around SARA. While she listens they rise as high as the voice is loud, and in silence lie still
        around her; behind them, fainter, runs the wave of a moment ago."""
        (cx, cy), found = MIDDLE, []
        lines = [(look.HUES["People"], 3, 1.1, self.loud, 0.85), (look.HUES["Shopping"], 4, -0.9, self.loud, 0.85), (hue, 5, 1.6, self.loud, 0.85)]
        if mood == "listening":
            before = [sum(part) / len(part) if part else 0 for part in (self.voice_levels[-14:-8], self.voice_levels[-8:-3])]
            lines = [(look.HUES["Camera"], 6, 0.7, before[0], 0.3), (hue, 4, -1.2, before[1], 0.45)] + lines
        for n, (color, turns, speed, loud, strong) in enumerate(lines):
            calm = 3 * math.sin(now * 1.4 + n)
            if mood == "listening":
                base, swing = 146 + n * 3 + calm + 32 * loud, 5 + 40 * loud  # outwards, so that they never go behind her
            else:
                base, swing = 150 + n * 7 + calm, (7 + 42 * self.loud) * fade
            if mood == "thinking":
                speed *= 3
            ring = []
            for k in range(120):
                a = k * math.tau / 120
                far = base + swing * 0.5 * (math.sin(a * turns + now * speed * 2) + math.sin(a * (turns - 1) - now * speed * 1.3 + n))
                ring.append((cx + far * math.cos(a), cy + far * math.sin(a)))
            found.append((look.mix(BG, color, strong * (0.35 + 0.65 * fade)), ring))
        return found

    def tap_sara(self):
        if self.talk["state"] == "problem":
            self.drop_talk()
        self.ring_to = 0 if self.ring_to else 1

    def pages_around(self, now, state):
        """Closed: small coloured moons that circle her. Open: the pages."""
        cx, cy = MIDDLE
        for n, (name, picture) in enumerate(self.PARTS):
            t = min(1, max(0, self.ring * 1.5 - n * 0.07))
            out = 1 + 2.2 * (t - 1) ** 3 + 1.2 * (t - 1) ** 2 if t else 0  # it goes a little too far, and comes back
            slot = math.tau * n / len(self.PARTS)
            speed = 1.5 if state == "thinking" else 0.35
            a = (slot + now * speed) % math.tau
            home = slot - math.pi / 2
            a += ((home - a + math.pi) % math.tau - math.pi) * min(1, t * 1.25)
            far = 206 + (RING - 206) * out
            size = int(14 + 128 * out)
            x, y = cx + far * math.cos(a), cy + far * math.sin(a) + (3 * math.sin(now * 1.3 + n * 1.7) if t == 1 else 0)
            hue = look.HUES[name]
            if out < 0.35:
                if state == "listening":  # the waves need the room
                    continue
                self.put(self.disc(max(12, size), hue), x, y)
                continue
            lit = False
            if self.ring > 0.8 and self.ring_to:
                def open_part(name=name, x=x, y=y):
                    self.touch = int(x), int(y)
                    self.go(name)
                lit = self.pressable((int(cx + RING * math.cos(home)) - 72, int(cy + RING * math.sin(home)) - 72, 144, 144), name, open_part)
            if t == 1:
                self.put(self.disc(142, hue if lit else PANEL, hue), x, y)
            else:  # still growing: the quick way to draw it
                pygame.draw.circle(self.screen, hue, (int(x), int(y)), size // 2)
                pygame.draw.circle(self.screen, PANEL, (int(x), int(y)), size // 2 - 3)
            if out > 0.75:
                self.icon(picture, int(x), int(y) - 14, 46, BG if lit else hue, 0)
                self.text(name, int(x), int(y) + 32, 19, BG if lit else TEXT, True, "center")

    def watch_voice(self):
        """How loud the microphone hears the voice while SARA listens. Only what is really heard moves the picture."""
        while self.running:
            if self.mood() != "listening":
                self.voice_levels, self.voice_peak, self.listened = [], 0, time.monotonic()
                time.sleep(0.1)
                continue
            try:
                heard = host("voice_level", 2)
                self.voice_levels, self.voice_peak = heard.get("levels") or [], heard.get("peak", 0)
                time.sleep(0.05)
            except (ApiError, OSError, ValueError):
                self.voice_levels = []
                time.sleep(1)

    def show_answer(self, x, w):
        talk = self.talk
        pending, asks, y, said = talk.get("pending"), talk.get("asks"), 112, talk["text"]
        details = talk.get("details")
        if details:  # the page is for reading: what was asked takes one line
            self.text("You said: " + said if said else "", x + w, y - 4, 22, MUTED, anchor="topright", width=w - 120)
            self.sara(x, y + 36, 84)
            y = self.bubble(talk["reply"], x + 104, y + 34, w - 104, 27, 3)
            self.show_details(details, x, max(y + 14, 246), w, 588 if pending or asks or talk.get("changed") else H - 24)
        elif said:
            self.text("You said", x + w - 6, y, 20, MUTED, True, "topright")
            y = self.bubble(said, x + 220, y + 30, w - 220, 30, 2 if pending or asks else 3, True) + 10
        english = talk.get("english", "")
        if not details and not talk["reply"] and english.lower().strip(" .") not in ("", said.lower().strip(" .")):
            self.paragraph("In English: " + english, x + 220, y + 8, w - 220, 26, MUTED)
        if talk["reply"] and not details:
            self.sara(x, y + 24, 84)
            self.text("SARA", x + 110, y, 20, ACCENT, True)
            long = len(talk["reply"]) > 150
            self.bubble(talk["reply"], x + 104, y + 28, w - 104, 27 if long else 34,
                        (5 if long else 3) if pending or asks else 7 if long else 6)
        hearing = talk.get("hearing")
        if asks:
            self.text(hearing or "Tap Talk and answer.", x + (396 if talk.get("changed") else 0), 634, 26, ACCENT if hearing else MUTED, bool(hearing))
        if not pending:
            return
        if time.monotonic() - talk["asked_at"] >= 110:  # the backend drops the question after 2 minutes
            self.text("Nothing was changed. To do it now, say it again.", x, 630, 26, MUTED)
            return
        self.text(hearing or "Or tap Talk and say yes or no.", x, 720, 24, ACCENT if hearing else MUTED, bool(hearing))
        either = talk.get("no_means")  # "Should it be just yours?": no is an answer too
        if either:
            yes = talk.get("yes_means") or "Yes"
            self.button((x, 600, 440, 96), yes[:1].upper() + yes[1:], lambda: self.decide_talk("confirm"), True, 24, wrap=True)
            self.button((x + 456, 600, 440, 96), either[:1].upper() + either[1:], lambda: self.decide_talk("cancel"), size=24, wrap=True)
            self.button((x + 912, 600, w - 912, 96), "Cancel", lambda: self.decide_talk("drop"), size=26)
        else:
            self.button((x, 600, 320, 96), "Yes, do it", lambda: self.decide_talk("confirm"), True, 30, icon="check")
            self.button((x + 336, 600, 240, 96), "No", lambda: self.decide_talk("cancel"), size=30, icon="close")

    def show_details(self, details, x, top, w, bottom):
        """The longer answer, in a card that scrolls."""
        if self.details[0] != details:
            lines = [self.wrap(line, w - 84, 25, 99) for line in details.splitlines()]
            self.details, self.offset = (details, [row for rows in lines for row in rows]), 0
        look.card(self.screen, PANEL, (x, top, w, bottom - top), 26)
        for y, row in self.rows(x + 30, w - 60, top + 16, self.details[1], 36, bottom - 16):
            self.text(row, x + 30, y, 25)

    @staticmethod
    def picture_of(row):
        return row.get("emoji") or emojis.guess(row["name"], row.get("category"))

    # ---- filters, for the inventory and the shopping list ----
    def filter_row(self, x, w, rows, kind, states=()):
        """Draws the filters and returns the rows that match, or None while a filter is being chosen."""
        def whose(row):
            if row.get("owner_id"):
                return row["owner_id"]
            return "nobody" if row.get("personal") else "shared"
        kinds, owners = {kind(row) for row in rows}, {whose(row) for row in rows}
        choices = {
            "Whose": [("shared", "Shared")] + [(p["id"], called(p)) for p in self.people] +
                     ([("nobody", "Nobody's yet")] if "nobody" in owners else []) if self.people else [],
            "Type": [(c, c) for c in CATEGORIES if c in kinds],
            "Show": [(name, name) for name, _ in states]}
        tests = {"Whose": lambda row, v: whose(row) == v, "Type": lambda row, v: kind(row) == v,
                 "Show": lambda row, v: dict(states)[v](row)}
        # Someone may have been deleted, or the last item of a type used up.
        self.filters = {f: v for f, v in self.filters.items() if v in dict(choices[f])}
        found = [row for row in rows if all(tests[f](row, v) for f, v in self.filters.items())]

        def choose(name):
            self.choosing = None if self.choosing == name else name
        shown = [name for name in choices if choices[name]]
        for i, name in enumerate(shown):
            value = self.filters.get(name)
            self.button((x + i * 256, 108, 246, 56), "{}: {}".format(name, dict(choices[name]).get(value, "All")),
                        lambda n=name: choose(n), "chosen" if value is not None or self.choosing == name else False, 22)
        if self.filters:
            self.text("{} of {}".format(len(found), len(rows)), x + w - 150, 136, 22, MUTED, anchor="midright")
            self.button((x + w - 134, 108, 134, 56), "Clear", self.clear_filters, size=22, icon="close")
        if self.choosing not in shown:
            self.choosing = None
            return found

        def pick(value):
            if value is None:
                self.filters.pop(self.choosing, None)
            else:
                self.filters[self.choosing] = value
            self.choosing, self.offset = None, 0
        for i, (value, label) in enumerate(([(None, "All")] + choices[self.choosing])[:24]):
            self.button((x + i % 4 * 285, 196 + i // 4 * 88, 273, 76), label, lambda v=value: pick(v),
                        "chosen" if value == self.filters.get(self.choosing) else False)
        return None

    def clear_filters(self):
        self.filters, self.choosing, self.offset = {}, None, 0

    def page_inventory(self, x, w):
        self.heading(x, w, "Inventory", actions=[("Add an item", "plus", self.add_by_hand),
                                                 ("Scan barcode", "barcode", self.start_scan, bool(CAM), bool(CAM))])
        low = {(a["product_id"], a.get("owner_id")) for a in self.low if not a["out"]}
        soon = [id(i) for i in self.expiring()]
        rows = self.filter_row(x, w, self.items, lambda i: i["category"], [
            ("In stock", lambda i: i["quantity"] > 0), ("Running low", lambda i: (i["id"], i.get("owner_id")) in low),
            ("Run out", lambda i: i["quantity"] <= 0), ("Use soon", lambda i: id(i) in soon)])
        if rows is None:
            return
        if not rows:
            self.empty(x, 210, "Nothing matches these filters." if self.items else "No items yet. Add your first one.", picture="jar")
        for y, item in self.rows(x, w, 180, rows):
            step = STEPS.get(item["unit"], 1)
            path = "/items/{}/adjust".format(item["id"])

            def change(delta, i=item, p=path):
                whose = {"owner_id": i["owner_id"]} if i.get("personal") else {}  # only that person's stock
                self.send(p, dict(whose, delta=delta, unit=i["unit"]), i["name"] + " updated")
            # For the Pi's own inventory there is nothing else to change.
            self.row(x, y, w, "item {} {}".format(item["id"], item.get("owner_id")),
                     (lambda i=item: self.open_item(i)) if self.people else None, 500)
            self.emoji(self.picture_of(item), x + 42, y + 38, 50)
            self.text(item["name"], x + 82, y + 8, 28, TEXT, True, width=410)
            label, color = self.expiry(item)
            self.text(label or item["category"], x + 82, y + 44, 21, color)
            empty = item["quantity"] <= 0
            self.button((x + 510, y + 8, 72, 60), "−", lambda c=change, s=step: c(-s), size=36, enabled=not empty)
            self.text("Out" if empty else amount(item["quantity"], item["unit"]), x + 672, y + 38, 28,
                      WARN if empty else TEXT, True, "center", 164)
            self.button((x + 762, y + 8, 72, 60), "+", lambda c=change, s=step: c(s), size=36)
            self.button((x + w - 254, y + 8, 246, 60),
                        "On the list" if item["on_list"] else "Add to shopping",
                        lambda i=item: self.send("/shopping", {"product_id": i["id"], "owner_id": i.get("owner_id")},
                                                 i["name"] + " added to shopping"),
                        enabled=not item["on_list"], size=22, icon="check" if item["on_list"] else "bag")

    def page_shopping(self, x, w):
        rows = self.shopping
        self.heading(x, w, "Shopping", actions=[("Cheapest way to buy", "coin", self.open_plan, True)] if rows else ())
        if rows:
            rows = self.filter_row(x, w, rows, lambda e: e.get("type") or e["category"])
            if rows is None:
                return
        if not rows:
            self.empty(x, 210, "Nothing matches these filters." if self.shopping
                       else "Nothing to buy. Add items from Inventory.", picture="bag")
        for y, entry in self.rows(x, w, 180, rows):
            self.row(x, y, w)
            self.emoji(self.picture_of(entry), x + 42, y + 38, 50)
            self.text(entry["name"], x + 82, y + 8, 28, TEXT, True, width=w - 290)
            self.text(entry["category"], x + 82, y + 44, 21, MUTED)
            self.button((x + w - 178, y + 8, 170, 60), "Remove",
                        lambda e=entry: self.send("/shopping/{}/done".format(e["id"]), {},
                                                  e["name"] + " removed"), size=22, icon="close")

    # ---- the cheapest way to buy the list. SARA only advises: nothing here orders anything ----
    def open_plan(self, refresh=False):
        self.go("Plan")
        self.load("plan", "/plan", {"refresh": refresh}, 170)

    def waiting(self, name, x, y, text):
        """Says that something is on its way, or why it didn't come. Returns the answer once it's there."""
        value = self.loaded.get(name)
        if value is None or isinstance(value, ApiError):
            self.paragraph(text if value is None else str(value), x, y, 1100, 26, MUTED if value is None else WARN)
            return None
        return value

    @staticmethod
    def rupees(value, about=False):
        return ("about " if about else "") + "₹{:,.10g}".format(round(value, 2))

    def page_plan(self, x, w):
        plan_in = self.loaded.get("plan") is not None
        self.heading(x, w, "Buying plan", "Shopping", [("New prices", "refresh", lambda: self.open_plan(True), False, plan_in),
                                                       ("Shops", "bag", self.open_apps)])
        plan = self.waiting("plan", x, 150, "Comparing today's prices. This can take a minute or two.")
        if not plan:
            return
        y = self.paragraph(plan["summary"], x, 108, w, 24, TEXT, 3)
        note = "  ".join(plan["problems"]) or "SARA doesn't order anything. You buy it yourself."
        self.text(note, x, y + 4, 21, WARN if plan["problems"] else MUTED, width=w)
        rows = [row for g in plan["groups"] for row in [("place", g)] + [("item", i) for i in g["items"]]]
        rows += [("missing", m) for m in plan["missing"]]
        if not rows:
            self.text("Nothing on the shopping list has a price yet.", x, y + 60, 26, MUTED)
        for y, (kind, row) in self.rows(x, w, y + 44, rows):
            if kind == "place":
                fees = ["{} {}".format(f["name"].lower(), self.rupees(f["amount"]) if f["amount"] else "free" + (
                    " (was {})".format(self.rupees(f["was"])) if f["was"] else "")) for f in row["fees"]]
                self.text(row["place"], x + 4, y + 6, 32, look.HUES["Shopping"], "black", width=600)
                self.text(", ".join(["Items " + self.rupees(row["items_total"])] + fees), x + 4, y + 47, 21, MUTED, width=820)
                self.text(self.rupees(row["total"], row["estimate"]), x + w - 22, y + 38, 34, look.HUES["Shopping"], "black", "midright")
                continue
            self.row(x, y, w)
            if kind == "item":
                careful = next((n for n in row["why"] if n.startswith("check the label")), None)  # an allergy: say it here
                about = "Instead of " + row["label"] if row["substitute"] else (row["why"] or [row["pack"]])[0]
                name = ("{} × ".format(row["packs"]) if row["packs"] > 1 else "") + row["name"]
                self.text(name + (", " + row["pack"] if row["pack"] else ""), x + 22, y + 8, 26, TEXT, True, width=700)
                self.text((careful or about)[:1].upper() + (careful or about)[1:], x + 22, y + 44, 21,
                          WARN if careful else ACCENT if row["substitute"] else MUTED, width=700)
                self.text(self.rupees(row["cost"], row["estimate"]), x + w - 160, y + 38, 27, TEXT, True, "midright")
            else:
                self.text(row["label"], x + 22, y + 8, 26, TEXT, True, width=700)
                self.text("No price found", x + 22, y + 44, 21, WARN)
            self.button((x + w - 136, y + 8, 128, 60), "Why?", lambda i=row: self.open_why(i), size=22)

    def open_why(self, item):
        self.chosen = item
        self.go("Why")

    def page_why(self, x, w):
        item = self.chosen
        self.heading(x, w, item.get("name") or item["label"], "Plan",
                     [("Not this one", "refresh", self.open_pick)] if item.get("key") and item.get("product_id") else ())
        rows = [("On your list", item["label"], TEXT)] + [("Why", n[:1].upper() + n[1:], WARN if n.startswith("check the label")
                                                              else TEXT) for n in item.get("why", [])]
        if item.get("rating"):
            rows.append(("Rating", "{:g} of 5 stars".format(item["rating"]) + (
                " from {:,} people".format(item["rating_count"]) if item.get("rating_count") else ""), TEXT))
        rows += [("Could also be", "{}, {} on {}".format(o["name"], self.rupees(o["cost"]), o["place"]), TEXT) for o in item["others"]]
        rows += [("Left out", "{} on {}: {}".format(o["name"], o["place"], o["why"]), MUTED) for o in item["left_out"]]
        for y, (title, text, color) in self.rows(x, w, 116, rows):
            self.row(x, y, w)
            self.text(title, x + 22, y + 38, 22, MUTED, anchor="midleft")
            two = len(self.wrap(text, w - 240, 24)) > 1
            self.paragraph(text, x + 210, y + 6 if two else y + 23, w - 240, 24, color, 2)

    def open_pick(self):
        self.go("Pick")
        self.load("offers", "/apps/{}/search".format(self.chosen["app_id"]), {"q": self.chosen["label"].split(" (")[0][:40]}, 70)

    def page_pick(self, x, w):
        self.heading(x, w, "Choose another", "Why")
        self.text("SARA will use it for {} from now on.".format(self.chosen["label"].split(" (")[0]), x, 108, 24, MUTED, width=w)
        offers = self.waiting("offers", x, 170, "Looking in the shop.")
        if offers == []:
            self.text("Nothing found.", x, 170, 26, MUTED)

        def use(offer):
            self.load("choice", "/apps/{}/choice".format(self.chosen["app_id"]), {
                "product_id": self.chosen["product_id"], "key": offer["key"]}, 70,
                lambda value: None if isinstance(value, ApiError) or self.page != "Pick" else self.open_plan())
        busy = "choice" in self.loaded and self.loaded["choice"] is None
        for y, offer in self.rows(x, w, 156, offers or []):
            self.row(x, y, w)
            self.text(offer["name"], x + 22, y + 8, 26, TEXT, True, width=680)
            self.text(offer["pack"] + (", {:g} stars".format(offer["rating"]) if offer["rating"] else ""), x + 22, y + 44, 21, MUTED, width=680)
            self.text(self.rupees(offer["price"]), x + w - 226, y + 38, 27, TEXT, True, "midright")
            now = offer["key"] == self.chosen["key"]
            self.button((x + w - 204, y + 8, 196, 60), "Picked now" if now else "Use this", lambda o=offer: use(o),
                        "chosen" if now else False, enabled=not now and not busy, size=22)

    def open_apps(self):
        self.go("Apps")
        self.load("apps", "/apps")

    def page_apps(self, x, w):
        self.heading(x, w, "Shops to compare", "Plan")
        self.text("SARA compares prices on the ones that are on. It never orders.", x, 108, 24, MUTED, width=w)

        def switch(shop):
            self.load("switch", "/apps/" + shop["id"], {"on": not shop["on"]}, 20, lambda _: self.load("apps", "/apps"))
        for y, shop in self.rows(x, w, 156, self.waiting("apps", x, 170, "Looking") or []):
            self.row(x, y, w)
            self.text(shop["name"], x + 22, y + (8 if not shop["ready"] else 21), 28, TEXT, True, width=600)
            if not shop["ready"]:
                self.text("Needs setting up on the Jetson first", x + 22, y + 44, 21, MUTED)
            self.button((x + w - 168, y + 8, 160, 60), "On" if shop["on"] else "Off", lambda a=shop: switch(a),
                        "chosen" if shop["on"] else False, enabled=shop["ready"] or shop["on"], icon="check" if shop["on"] else None)

    # ---- the camera: the picture on the left, what to do with it on the right ----
    def frame_of(self, x, text, picture="camera"):
        box = pygame.Rect((x, 116), PHOTO)
        if self.photo:
            self.screen.blit(self.photo, box)
        else:
            look.card(self.screen, PANEL, box, 24)
            self.icon(picture, box.centerx, box.centery - 40, 88, RAISED)
            self.text(text, box.centerx, box.centery + 44, 26, MUTED, anchor="center")
        return box

    def page_camera(self, x, w):
        self.heading(x, w, "Camera")
        self.frame_of(x, "Taking a photo" if self.photo_busy else "Starting live view" if self.live else "No photo yet" if CAM
                      else "The camera is not set up")
        if self.photo:
            live = "Live" if self.live else "Taken at " + self.photo_time if self.photo_time else "Paused"
            if self.live:
                look.card(self.screen, WARN, (x + 176, 52, 16, 16), 8)
            self.text(live, x + (204 if self.live else 176), 60, 24, MUTED, anchor="midleft")
        ready, left, wide = bool(CAM) and not self.photo_busy, x + PHOTO[0] + 16, w - PHOTO[0] - 16
        self.button((left, 116, wide, 120), "Wait" if self.photo_busy else "Take photo", self.take_photo, ready, 26, ready, icon="camera")
        self.button((left, 252, wide, 96), "Stop live" if self.live else "Live view", self.stop_live if self.live else self.start_live,
                    "chosen" if self.live else False, enabled=ready, icon="stop" if self.live else "play")
        self.button((left, 364, wide, 96), "Light on" if self.light else "Light off",
                    lambda: self.set_light(not self.light), "chosen" if self.light else False, enabled=ready, icon="bulb")

    def page_scan(self, x, w):
        self.heading(x, w, "Scan barcode", lambda: self.go("Inventory"))
        box = self.frame_of(x, "Starting the camera" if self.live else "Scanning stopped", "barcode")
        hint = "Got it. Looking up the item." if self.looking else \
            "Hold the barcode flat and steady, filling about half the picture."
        strip = pygame.Rect(box.x + 16, box.bottom - 72, box.w - 32, 56)
        look.card(self.screen, BG, strip, 18)
        self.text(hint, *strip.center, 24, ACCENT if self.looking else TEXT, anchor="center", width=strip.w - 32)
        left, wide = box.right + 16, w - box.w - 16
        if not self.live:
            self.button((left, 116, wide, 120), "Scan again", self.start_scan, True, 26, icon="barcode")
        self.button((left, 252, wide, 96), "Type number", self.type_number, icon="pencil", size=23)
        self.button((left, 364, wide, 96), "Light on" if self.light else "Light off",
                    lambda: self.set_light(not self.light), "chosen" if self.light else False, icon="bulb")
        self.button((left, box.bottom - 96, wide, 96), "Cancel", lambda: self.go("Inventory"))

    def type_number(self):
        self.code = ""
        self.go("Number")

    def keypad(self, x, y, press, delete, wide=200, high=96):
        for i, key in enumerate("123456789"):
            self.button((x + i % 3 * (wide + 14), y + i // 3 * (high + 14), wide, high), key, lambda k=key: press(k), size=40, key=True)
        y += 3 * (high + 14)
        self.button((x, y, wide, high), "Delete", delete, size=26, key=True)
        self.button((x + wide + 14, y, wide, high), "0", lambda: press("0"), size=40, key=True)

    def page_number(self, x, w):
        self.heading(x, w, "Type the barcode number", lambda: self.go("Inventory"))
        self.field((x, 124, w, 88), self.code, "All the digits under the bars", 38)

        def press(digit):
            self.code = (self.code + digit)[:13]

        def delete():
            self.code = self.code[:-1]
        self.keypad(x, 240, press, delete)
        ready = len(self.code) in (8, 12, 13) and not self.looking
        self.button((x + 700, 240, w - 700, 120), "Looking" if self.looking else "Find item",
                    self.look_up_typed, ready, 30, ready, icon="search")

    # ---- the Developer page. Hidden: seven taps in the top right corner of the sleep screen, then the code ----
    def corner(self, pos):
        """Counts taps in the corner. They only count where there is no button."""
        if not (pos[0] >= W - 120 and pos[1] <= 120) or self.action_at(pos) or self.page in DEVELOPER:
            self.corner_taps = []
            return
        now = time.monotonic()
        self.corner_taps = [t for t in self.corner_taps if now - t < 5] + [now]
        if len(self.corner_taps) >= 7:
            self.corner_taps = []
            self.go("Developer")

    def pin_is_right(self, typed):
        """The one place that decides who may open the Developer page. Later this will ask the backend."""
        return hmac.compare_digest(typed.encode(), PIN.encode())

    def press_pin(self, digit):
        now = time.monotonic()
        if now < self.pin_wait or len(self.pin) >= len(PIN):
            return
        self.pin, self.pin_note = self.pin + digit, ""
        if len(self.pin) < len(PIN):
            return
        if self.pin_is_right(self.pin):
            self.pin_wrong, self.unlocked = 0, True
            self.go("Developer")
            return
        self.pin, self.pin_wrong, self.shaken = "", self.pin_wrong + 1, now
        self.pin_note = "Wrong code. Try again."
        if self.pin_wrong % 5 == 0:
            self.pin_wait, self.pin_note = now + 30, ""

    def page_pin(self, x, w):
        now, middle = time.monotonic(), x + w // 2
        self.heading(x, w, "", "Sleep")
        look.card(self.screen, PANEL, (middle - 44, 40, 88, 88), 28)
        self.icon("lock", middle, 84, 48, ACCENT)
        self.text("Developer", middle, 164, 40, TEXT, "black", "center")
        wait = self.pin_wait - now
        note = "Too many tries. Wait {} seconds.".format(int(wait) + 1) if wait > 0 else self.pin_note or "Type the code"
        self.text(note, middle, 206, 24, WARN if wait > 0 or self.pin_note else MUTED, anchor="center")
        shake = 0
        if now - self.shaken < 0.4:  # the dots shake their head
            shake, self.pause = int(math.sin((now - self.shaken) * 50) * 14), 30
        for n in range(len(PIN)):
            color = ACCENT if n < len(self.pin) else RAISED
            look.card(self.screen, color, (middle - len(PIN) * 20 + n * 40 + 8 + shake, 244, 24, 24), 12)
        self.keypad(middle - 249, 300, self.press_pin, lambda: setattr(self, "pin", self.pin[:-1]), 156, 100)

    def page_developer(self, x, w):
        self.heading(x, w, "Developer", actions=[("Check again", "refresh", self.check_links, False, not self.checking),
                                                 ("Lock", "lock", lambda: self.go("Sleep"))])
        if time.monotonic() - self.checked > 15 and not self.checking:
            self.check_links()
        left = 600
        for n, (label, note, icon, hue, action, ready) in enumerate([
                ("Wi-Fi", "Change the network", "wifi", "Camera", self.open_wifi, True),
                ("Bluetooth", "Speaker and mic", "bluetooth", "Shopping", self.open_sound, True),
                ("Camera board", "ESP32 settings", "chip", "Inventory", self.open_esp, bool(CAM)),
                ("Live log", "What is happening", "log", "Home", self.open_logs, True),
                ("SARA's voice", "How answers sound", "speaker", "People", self.open_voice, True),
                ("Connect a phone", "Show the code", "phone", "Wallpaper", lambda: self.go("Phone"), bool(PHONE_URL and TOKEN)),
                ("Touch test", "Check the screen", "touch", "Developer", lambda: self.go("Touch"), True),
                ("Weather", (self.around.get("weather") or {}).get("place") or "Choose the town", "sun", "Home", self.open_town, True)]):
            wide = (left - 12) // 2
            self.tile((x + n % 2 * (wide + 12), 116 + n // 2 * 134, wide, 122), label, note, icon, look.HUES[hue], action, ready)
        self.tile((x, 652, left, 124), "Restore defaults", "Clears people, stock and lists. Two must agree.", "refresh", WARN, self.open_reset)
        # what SARA is connected to
        box = pygame.Rect(x + left + 16, 116, w - left - 16, 660)
        look.card(self.screen, PANEL, box, 24)
        self.text("Connections", box.x + 24, box.y + 36, 26, TEXT, True, "midleft")
        if self.checking:
            self.text("Checking", box.right - 24, box.y + 36, 21, MUTED, anchor="midright")
        for n, (name, label, icon) in enumerate(LINKS):
            state, detail = self.links.get(name, ("", "Not checked yet"))[:2]
            if name == "mic":
                state, detail = self.mic_link()
            y = box.y + 66 + n * 73
            color = {"good": look.GOOD, "warn": ACCENT, "bad": WARN}.get(state, MUTED)
            pygame.draw.line(self.screen, RAISED, (box.x + 24, y), (box.right - 24, y))
            self.icon(icon, box.x + 44, y + 37, 30, color)
            self.text(label, box.x + 78, y + 11, 23, TEXT, True)
            self.text(detail, box.x + 78, y + 40, 19, MUTED if state in ("good", "", "off") else color, width=box.w - 190)
            word = {"good": "Good", "warn": "Check", "bad": "Down", "off": "Off"}.get(state, "")
            self.text(word, box.right - 46, y + 37, 20, color, True, "midright")
            look.card(self.screen, color, (box.right - 36, y + 31, 12, 12), 6)

    # ---- restore defaults: what goes, two emails, then the code each of them got ----
    def forget_approval(self):
        self.approval = {}
        self.words.clear()  # also the pictures of what was typed

    def open_reset(self):
        self.go("Reset")
        self.load("reset", "/reset")

    def page_reset(self, x, w):
        self.heading(x, w, "Restore defaults", "Developer")
        info = self.loaded.get("reset")
        if not isinstance(info, dict):
            self.paragraph(str(info) if info else "Asking the Jetson", x, 124, w, 27, WARN if info else MUTED)
            return
        half = (w - 16) // 2
        for n, (title, icon, color, rows) in enumerate([("This is cleared", "close", WARN, info["clears"]), ("This stays", "check", look.GOOD, info["keeps"])]):
            box = pygame.Rect(x + n * (half + 16), 116, half, 440)
            look.card(self.screen, PANEL, box, 24)
            self.text(title, box.x + 28, box.y + 40, 28, TEXT, True, "midleft")
            y = box.y + 84
            for words in rows[:6]:
                self.icon(icon, box.x + 40, y + 13, 24, color)
                y = self.paragraph(words[:1].upper() + words[1:], box.x + 68, y, half - 96, 21, TEXT, 3) + 16
        if not info["ready"]:
            self.paragraph("Not set up on the Jetson yet. It needs the emails of the two people who may approve this, and an "
                           "account to send them from.", x, 592, w, 26, ACCENT, 3)
            return
        self.paragraph("Two people each get a code by email, and both codes are needed. Wi-Fi, the speaker, Spotify and the "
                       "wallpaper stay as they are. The Jetson keeps a copy of what is cleared for a while.", x, 580, w, 23, MUTED, 3)
        self.button((x, 688, 280, 88), "Keep everything", lambda: self.go("Developer"), size=26)
        self.button((x + 296, 688, 280, 88), "Continue", self.open_approve, "danger", 26, icon="forward")

    def open_approve(self):
        self.go("Approve")
        self.approval, self.keys = {"typed": ["", ""], "at": 0, "note": "", "busy": False}, "abc"

    def two_fields(self, x, y, wide, high, labels, size):
        a = self.approval
        for n, label in enumerate(labels):
            rect = pygame.Rect(x + n * (wide + 16), y, wide, high)
            look.outline(self.screen, ACCENT if n == a["at"] else RAISED, PANEL, rect, 16)
            words = a["typed"][n]
            font = self.font(size)
            while words and font.size(words)[0] > wide - 44:
                words = words[1:]  # the end is what is being typed
            self.text(words or label, rect.x + 22, rect.centery, size, TEXT if a["typed"][n] else MUTED, anchor="midleft", width=wide - 44)
            self.hits.append((rect, lambda n=n: a.update(at=n)))

    def page_approve(self, x, w):
        a = self.approval
        self.heading(x, w, "Who approves this?", lambda: self.go("Reset"))
        self.two_fields(x, 108, (w - 16) // 2, 72, ("First email", "Second email"), 25)
        ready = all(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e) for e in a["typed"]) and a["typed"][0] != a["typed"][1]

        def press(keys):
            a["note"] = ""
            a["typed"][a["at"]] = (a["typed"][a["at"]] + keys.strip().lower())[:254]

        def delete():
            a["typed"][a["at"]] = a["typed"][a["at"]][:-1]
        for left, wide, keys in ((0, 84, "@"), (92, 84, "."), (184, 84, "_"), (276, 84, "-"), (368, 180, "@gmail.com")):
            self.button((x + left, 196, wide, 76), keys, lambda k=keys: press(k), size=26, key=True)
        self.paragraph(a["note"], x + 566, 200, w - 566 - 236, 20, WARN, 3)
        self.button((x + w - 220, 196, 220, 76), "Sending" if a["busy"] else "Send codes", self.send_codes, True, 25, ready and not a["busy"])
        self.keyboard(x, w, 300, press, delete)

    def ask_reset(self, path, body, then):
        """then(answer) only if the page is still open. A problem is shown there."""
        a = self.approval
        a.update(busy=True, note="")

        def back(found):
            if self.approval is not a:
                return
            a["busy"] = False
            if isinstance(found, ApiError):
                a["note"] = str(found)
            else:
                then(found)
        self.load("approval", path, body, 150, back)

    def send_codes(self):
        minutes, began = self.loaded["reset"]["minutes"], time.monotonic()  # from now: the codes are made before they are mailed

        def sent(found):
            self.forget_approval()
            self.approval = {"typed": ["", ""], "at": 0, "note": "", "busy": False, "id": found["id"], "until": began + minutes * 60}
            self.go("Codes")
        self.ask_reset("/reset/start", {"emails": list(self.approval["typed"])}, sent)

    def page_codes(self, x, w):
        a, now = self.approval, time.monotonic()
        self.heading(x, w, "Type both codes", lambda: self.go("Reset"))
        left, over = max(0, int(a["until"] - now)), now >= a["until"] or a.get("over")
        self.two_fields(x, 116, 313, 88, ("First code", "Second code"), 38)

        def press(digit):
            a["note"] = ""
            if len(a["typed"][a["at"]]) == 6 and not a["typed"][1 - a["at"]]:
                a["at"] = 1 - a["at"]
            if len(a["typed"][a["at"]]) < 6:
                a["typed"][a["at"]] += digit
            if len(a["typed"][a["at"]]) == 6 and not a["typed"][1 - a["at"]]:
                a["at"] = 1 - a["at"]

        def delete():
            if not a["typed"][a["at"]] and a["at"]:
                a["at"] = 0
            a["typed"][a["at"]] = a["typed"][a["at"]][:-1]
        self.keypad(x, 228, press, delete)
        right, wide = x + 700, w - 700
        self.paragraph("Each of the two people got an email from SARA with 6 digits. The order does not matter.", right, 116, wide, 24, MUTED, 4)
        self.text("0:00" if over else "{}:{:02}".format(left // 60, left % 60), right, 248, 76, WARN if over or left < 60 else TEXT, "black")
        self.text("These codes no longer work" if over else "left to type them", right, 346, 22, MUTED, width=wide)
        if a["note"]:
            self.paragraph(a["note"], right, 392, wide, 24, WARN, 4)
        if over:
            self.button((right, 562, wide, 96), "Send new codes", self.open_approve, True, 27)
        else:
            self.button((right, 562, wide, 96), "Clearing" if a["busy"] else "Restore defaults", self.confirm_reset, "danger", 27,
                        all(len(code) == 6 for code in a["typed"]) and not a["busy"])
        self.pause = min(self.pause, 250)

    def confirm_reset(self):
        a = self.approval

        def answered(found):
            if found.get("wrong") or found.get("over"):
                a.update(typed=["", ""], at=0, note=found.get("wrong") or found["over"], over=bool(found.get("over")))
                self.words.clear()
                return
            self.start_afresh()
            self.go("Cleared")
            self.loaded["cleared"] = found["cleared"] or {}
        self.ask_reset("/reset/{}/confirm".format(a["id"]), {"codes": list(a["typed"])}, answered)

    def start_afresh(self):
        """Forgets on the screen what the Jetson has cleared."""
        self.drop_talk()
        self.items, self.shopping, self.low, self.people, self.questions = [], [], [], [], []
        self.person, self.things, self.item, self.chosen, self.sure, self.taste, self.writing = None, None, None, None, None, "", None
        self.loaded, self.loading, self.filters, self.names, self.written = {}, {}, {}, ["", ""], ""
        self.room_key = None
        self.reset_form()
        self.jobs.put(None)

    def page_cleared(self, x, w):
        self.heading(x, w, "SARA starts afresh")
        gone = self.loaded.get("cleared") or {}
        rows = [(gone.get(key) or 0, one if gone.get(key) == 1 else many) for key, one, many in (
            ("people", "person", "people"), ("facts", "thing she knew", "things she knew"), ("preferences", "preference", "preferences"),
            ("voice_recordings", "voice recording", "voice recordings"), ("routines", "routine", "routines"),
            ("stock_lots", "item in stock", "items in stock"), ("list_entries", "item on the list", "items on the list"))]
        rows = [row for row in rows if row[0]]
        self.paragraph("The home is empty again. This is what was cleared:" if rows else "The home is empty again.", x, 124, w, 27, MUTED)
        wide = (w - 36) // 4
        for n, (count, words) in enumerate(rows):
            box = pygame.Rect(x + n % 4 * (wide + 12), 196 + n // 4 * 172, wide, 160)
            look.card(self.screen, PANEL, box, 24)
            self.text(str(count), box.centerx, box.y + 62, 56, TEXT, "black", "center")
            self.text(words, box.centerx, box.y + 120, 21, MUTED, anchor="center", width=wide - 20)
        self.button((x, 580, 360, 96), "Add the first person", lambda: self.open_name(None), True, 27, icon="plus")
        self.button((x + 376, 580, 240, 96), "Done", lambda: self.go("Talk"), size=27)

    def open_town(self):
        back = "Sleep" if self.page == "Sleep" else "Developer"

        def save(name):
            self.load("town", "/place", {"name": name}, then=chosen)

        def chosen(found):
            if not isinstance(found, ApiError):
                self.go(back)
                self.show_toast("Weather for {}, {}".format(found["name"], found["region"]).rstrip(", ") +
                                (". The Jetson will get it later." if found.get("later") else ""))
                self.ask_around()
        self.open_write("Which town is SARA in? Only its rough position is sent to the weather service, open-meteo.com.",
                        "Town", save, lambda: self.go(back))
        self.unlocked = back == "Developer"  # then typing the town is part of that page

    def mic_link(self):
        word = self.wake_word
        return {"listening": ("good", "Listening on " + (word["message"] or "the microphone")), "starting": ("warn", "Getting ready"),
                "problem": ("bad", word["message"]), "music": ("off", "Waits while music plays")}.get(word["state"], ("off", "Only listens when you tap Talk"))

    def check_links(self):
        """Asks everything SARA depends on how it is, each in its own thread, so one that hangs holds up nothing."""
        if self.checking:
            return
        round_ = self.checking = {name for name in ("server", "wifi", "speaker", "pi", "camera")}
        self.checked = time.monotonic()

        def server():
            start = time.monotonic()
            try:
                reply = call("/health", timeout=9)
            except ApiError as e:
                return {"server": ("good", "Running on the Pi"), "backend": ("bad", str(e))}
            except (OSError, ValueError):
                return {"server": ("bad", "Not answering"), "backend": ("", "Can't tell without the server")}
            took = "Answers in {:.0f} ms".format((time.monotonic() - start) * 1000)
            if reply.get("inventory") != "jetson":
                return {"server": ("good", took), "backend": ("off", "Not set up. The Pi keeps the inventory")}
            return {"server": ("good", "Running on the Pi"), "backend": ("good", took)}

        def wifi():
            now = host("wifi_state", 20)
            return {"wifi": ("good", "{}, {}".format(now["network"], now["address"])) if now.get("network") else ("bad", "Not connected")}

        def speaker():
            devices = host("bluetooth_state", 25)["devices"]
            on = next((d["name"] for d in devices if d["connected"]), None)
            return {"speaker": ("good", on) if on else ("warn", "No speaker connected")}

        def pi():
            now = host("device_health", 20)
            detail = "{:.0f} °C, {} MB free, on for {}".format(now["temperature"], now["memory"], spell(now["uptime"]))
            weak = "Low power. Use a 5.1 V, 2.5 A supply" if now["low_power"] else "Too hot, {:.0f} °C".format(
                now["temperature"]) if now["temperature"] >= 80 else ""
            return {"pi": ("warn", weak) if weak else ("good", detail),
                    "internet": ("good", "Connected") if now["internet"] else ("bad", "None. The AI needs it")}

        def camera():
            if not CAM:
                return {"camera": ("off", "Not set up")}
            try:
                with self.camera("/status") as response:
                    now = json.loads(response.read(2000))
            except (OSError, ValueError, http.client.HTTPException):
                return {"camera": ("bad", "Not answering", None)}
            weak = now["signal_dbm"] < -75
            return {"camera": ("warn" if weak else "good", "{} signal, on for {}".format(
                "Weak" if weak else "Good", spell(now["uptime_s"])), now)}

        def ask(name, work):
            try:
                found = work()
            except (ApiError, OSError, ValueError, KeyError, TypeError) as e:
                found = {name: ("warn", str(e) if isinstance(e, ApiError) else "The Pi's service can't tell. Run update.sh")}
            self.post({"links": found, "part": name, "round": round_})
        for work in (server, wifi, speaker, pi, camera):
            threading.Thread(target=ask, args=(work.__name__, work), daemon=True).start()

    # ---- the ESP32 camera's settings ----
    def open_esp(self):
        self.go("Esp")
        self.check_links()

    def page_esp(self, x, w):
        self.heading(x, w, "Camera board", "Developer", [("Check again", "refresh", self.check_links, False, not self.checking)])
        link = self.links.get("camera", ("", "Checking"))
        now = link[2] if len(link) > 2 else None
        address = urllib.parse.urlsplit(CAM).hostname or ""
        rows = [("Address", address), ("State", link[1])]
        if now:
            rows += [("Wi-Fi signal", "{} dBm".format(now["signal_dbm"])), ("Running for", spell(now["uptime_s"])),
                     ("Software", str(now["version"])), ("Second Wi-Fi", "Saved" if now.get("saved_wifi") else "None saved")]
        wide = 620
        look.card(self.screen, PANEL, (x, 116, wide, 62 * len(rows) + 24), 24)
        for n, (label, value) in enumerate(rows):
            y = 116 + 43 + n * 62
            if n:
                pygame.draw.line(self.screen, RAISED, (x + 24, y - 31), (x + wide - 24, y - 31))
            self.text(label, x + 28, y, 23, MUTED, anchor="midleft")
            self.text(value, x + 230, y, 25, WARN if label == "State" and link[0] == "bad" else TEXT, True, "midleft", wide - 254)
        left, half = x + wide + 16, w - wide - 16
        self.button((left, 116, half, 88), "Light on" if self.light else "Light off", lambda: self.set_light(not self.light),
                    "chosen" if self.light else False, 25, bool(now), icon="bulb")
        self.button((left, 216, half, 88), "Change its Wi-Fi", self.open_wifi, size=25, icon="wifi")
        self.button((left, 316, half, 88), "Camera log", lambda: self.open_logs("camera"), size=25, icon="log")
        self.button((left, 416, half, 88), "See the picture", lambda: self.go("Camera"), size=25, icon="camera")
        self.paragraph("To change its Wi-Fi, choose the network, type the password, and tap Save on the camera. The camera keeps "
                       "both networks and uses the one it can reach.", x, 540, w, 23, MUTED, 3)

    # ---- the live log ----
    def open_logs(self, source="all"):
        if self.log_stop:
            self.log_stop.set()
        self.go("Logs")
        stop = self.log_stop = threading.Event()
        self.log, self.log_source, self.log_paused, self.log_line, self.follow = None, source, False, None, True

        def work():
            place, lines = 0, []
            while not stop.is_set():
                try:
                    if source == "camera":
                        with self.camera("/log?from={}".format(place)) as response:
                            place = int(response.headers.get("X-Log-Next") or 0)
                            text = response.read(100000).decode("utf-8", "replace")
                        lines = (lines + [{"time": "", "who": "camera", "text": t, "level": "bad" if re.search(
                            r"fail|error|can't|lost", t, re.I) else ""} for t in text.splitlines() if t.strip()])[-200:]
                    else:
                        lines = host("logs", 25, source=source)["lines"]
                    found = list(lines)
                except ApiError as e:
                    found = str(e)
                except (OSError, ValueError, KeyError, http.client.HTTPException):
                    found = "Can't reach the camera. Check its power and Wi-Fi." if source == "camera" else "The Pi could not read its log."
                if not stop.is_set():
                    self.post({"log": found, "stop": stop})
                stop.wait(3)
        threading.Thread(target=work, daemon=True).start()

    def page_logs(self, x, w):
        def pause():
            self.log_paused = not self.log_paused

        def newest():
            self.follow, self.speed = True, 0
        self.heading(x, w, "Live log", "Developer", [
            ("Newest", "forward", newest, False, not self.follow),
            ("Go on" if self.log_paused else "Pause", "play" if self.log_paused else "pause", pause, "chosen" if self.log_paused else False)])
        for n, (source, label) in enumerate(LOGS):
            self.button((x + n * 142, 108, 134, 52), label, lambda s=source: self.open_logs(s),
                        "chosen" if source == self.log_source else False, 20, source != "camera" or bool(CAM))
        look.card(self.screen, look.RAIL, (x, 172, w, H - 188), 18)
        if not isinstance(self.log, list) or not self.log:
            self.text("Reading the log" if self.log is None else self.log or "Nothing in this log yet.", x + 24, 196, 24, MUTED, width=w - 48)
            return
        if self.finger and self.finger.get("moved"):
            self.follow = False
        if self.follow:
            self.offset = 10 ** 9  # rows() stops at the end
        chosen = self.log_line
        for y, line in self.rows(x + 8, w - 16, 180, self.log, 38, H - (180 if chosen else 24)):
            color = {"bad": WARN, "warn": ACCENT}.get(line["level"], TEXT)
            if line is chosen:
                look.card(self.screen, RAISED, (x + 8, y, w - 16, 38), 8)
            self.text(line["time"], x + 22, y + 19, 18, MUTED, anchor="midleft")
            self.text(line["who"], x + 112, y + 19, 18, look.HUES["Camera"], anchor="midleft", width=130)
            self.text(line["text"], x + 252, y + 19, 19, color, anchor="midleft", width=w - 276)
            self.hits.append((pygame.Rect(x + 8, y, w - 16, 38), lambda one=line: setattr(self, "log_line", one)))
        if self.reach and self.offset >= self.reach and not self.finger:
            self.follow = True
        if chosen:  # the whole line, for one that was cut off
            box = pygame.Rect(x + 8, H - 172, w - 16, 148)
            look.card(self.screen, PANEL, box, 16)
            self.paragraph(chosen["text"], box.x + 20, box.y + 14, box.w - 100, 20, TEXT, 4)
            self.button((box.right - 68, box.y + 12, 56, 56), "Close line", lambda: setattr(self, "log_line", None), icon="close", bare=True, size=20)

    def page_touch(self, x, w):
        self.heading(x, w, "Touch test", "Developer")
        self.text("Touch inside the box. A dot should appear under your finger.", x, 112, 24, MUTED)
        box = pygame.Rect(x, 160, w, H - 176)
        look.card(self.screen, PANEL, box, 24)
        self.hits.append((box, lambda: self.dots.append(self.touch)))
        for dot in self.dots[-40:]:
            pygame.draw.circle(self.screen, ACCENT, dot, 14)

    def page_wifi(self, x, w):
        self.heading(x, w, "Wi-Fi", "Developer", [
            ("Search", "search", lambda: self.ask_host("Looking for networks", "wifi_list", 45), False, not self.busy)])
        now = self.wifi.get("network")
        self.text(self.busy or ("Connected to {}  ({})".format(now, self.wifi.get("address")) if now
                                else "Not connected"), x, 110, 24, ACCENT if self.busy else MUTED, width=w)
        networks = self.wifi.get("networks", [])
        if not networks and not self.busy:
            self.empty(x, 180, "No networks found. Tap Search.", picture="wifi")
        for y, network in self.rows(x, w, 156, networks):
            used = network["name"] == now
            self.row(x, y, w)
            self.icon("wifi", x + 42, y + 36, 36, look.GOOD if used else TEXT if network["signal"] > 45 else MUTED)
            self.text(network["name"], x + 82, y + 8, 28, TEXT, True, width=560)
            self.text("{}% signal{}".format(network["signal"], "" if network["locked"] else ", no password"),
                      x + 82, y + 44, 21, MUTED)
            if used:
                self.text("In use", x + w - 254, y + 38, 24, look.GOOD, True, "midright")
            self.button((x + w - 228, y + 8, 220, 60), "New password" if used else "Choose",
                        lambda c=network: self.choose_network(c), enabled=not self.busy, size=23)

    def page_password(self, x, w):
        self.heading(x, w, "Wi-Fi password", "Wifi")
        self.text(self.busy or "For " + self.network["name"], x + w, 60, 24, ACCENT if self.busy else MUTED, anchor="midright", width=560)
        shown = self.password if len(self.password) < 52 else "…" + self.password[-51:]
        self.field((x, 116, w, 76), shown, "Type the password" if self.network["locked"] else "No password needed")
        ready = not self.busy and (8 <= len(self.password) <= 63 or
                                   not (self.network["locked"] or self.password))
        self.button((x, 210, 280, 76), "Connect SARA", self.join, ready, enabled=ready, icon="wifi")
        self.button((x + 292, 210, 300, 76), "Save on the camera", self.save_on_camera, enabled=ready and bool(CAM), icon="chip")
        self.paragraph("Changing the router's password? First save the new one on the camera, then change the router, "
                       "then connect SARA.", x + 612, 210, w - 612, 19, MUTED, 3)

        def press(key):
            self.password = (self.password + key)[:63]

        def delete():
            self.password = self.password[:-1]

        self.keyboard(x, w, 308, press, delete)

    def page_sound(self, x, w):
        self.heading(x, w, "Bluetooth", "Developer", [
            ("SARA's voice", "speaker", self.open_voice, False, not self.busy),
            ("Find speakers", "search", lambda: self.ask_host("Searching for 12 seconds. Put the speaker in pairing mode.",
                                                              "bluetooth_find", 60), False, not self.busy)])
        devices = self.devices or []
        on = next((d for d in devices if d["connected"]), None)
        self.text(self.busy or ("Connected to " + on["name"] if on else "No speaker connected"), x, 110, 24,
                  ACCENT if self.busy else MUTED, width=w)
        if not devices and not self.busy:
            self.empty(x, 180, "Put your Bluetooth speaker in pairing mode, then tap Find speakers.", picture="bluetooth")
        for n, d in enumerate(devices[:4]):
            y = 150 + n * 84
            self.row(x, y, w)
            self.icon("speaker" if d["audio"] else "bluetooth", x + 42, y + 38, 36, look.GOOD if d["connected"] else MUTED)
            self.text(d["name"], x + 82, y + 8, 28, TEXT, True, width=520)
            self.text(", ".join(["Connected" if d["connected"] else "Paired" if d["known"] else "New"] +
                                (["microphone"] if d["mic"] else [] if d["audio"] else ["not a speaker"])),
                      x + 82, y + 44, 21, MUTED)
            if d["known"]:
                self.button((x + w - 366, y + 8, 146, 60), "Forget",
                            lambda m=d["mac"]: self.ask_host("Forgetting it", "bluetooth_forget", mac=m),
                            enabled=not self.busy, size=23)
            self.button((x + w - 208, y + 8, 200, 60), "Connected" if d["connected"] else "Connect",
                        lambda d=d: self.ask_host("Connecting to " + d["name"], "bluetooth_connect", 170,
                                                  "Connected to " + d["name"], mac=d["mac"]),
                        "chosen" if d["connected"] else False, enabled=not self.busy and not d["connected"], size=23)
        ready, word = bool(on) and not self.busy, self.wake_word
        self.switch((x, 500, 558, 68), "\"Hey Sara\" is " + ("on" if word["on"] else "off"), word["on"], self.switch_wake_word,
                    bool(word["state"]) and not self.busy)
        self.text({"listening": " ".join(("Listening on the " + word["message"] + " microphone.").split()) +
                                (" A USB one hears better." if word["message"] == "Bluetooth" else ""),
                   "starting": "Getting ready to listen for \"Hey Sara\".",
                   "music": "Waits while music plays on the speaker. Tap Talk instead, or use a USB microphone.",
                   "problem": word["message"]}.get(word["state"], "SARA only listens when you tap Talk."),
                  x + 580, 534, 22, WARN if word["state"] == "problem" else MUTED, anchor="midleft", width=w - 580)
        for n, (label, icon, action, yes, good) in enumerate([
                ("Play a sound", "play", lambda: self.ask_host("Playing a sound", "sound_tone", 60, "Did you hear three notes?"), ready, ready),
                ("Record 5 seconds", "mic", self.record, ready, ready),
                ("Play it again", "refresh", lambda: self.ask_host("Playing it back", "sound_replay", 60), False, ready and self.level is not None),
                ("Test 3.5 mm socket", "speaker", lambda: self.ask_host("Playing on the 3.5 mm socket", "sound_wired", 60,
                                                                        "Did you hear three notes?"), False, not self.busy)]):
            self.button((x + n * 285, 584, 273, 76), label, action, yes, 23, good, icon=icon)
        self.text("Microphone level", x, 706, 23, MUTED, anchor="midleft")
        bar = pygame.Rect(x + 210, 694, w - 210, 24)
        look.card(self.screen, PANEL, bar, 12)
        if self.level is not None:
            if self.level:
                look.card(self.screen, look.GOOD, (bar.x, bar.y, max(24, bar.w * self.level // 100), bar.h), 12)
            self.text("Too quiet. Speak closer to the speaker." if self.level < 4
                      else "The microphone hears you.", x + 210, 732, 22, WARN if self.level < 4 else TEXT)

    def record(self):
        self.level = None
        self.ask_host("Recording. Keep talking until it plays back.", "sound_record", 60)

    @staticmethod
    def code_picture(words, size):
        """A QR code of at most this size."""
        rows = [list(row) for row in segno.make(words, error="m", micro=False).matrix_iter(border=4)]
        small = pygame.Surface((len(rows), len(rows)))
        for y, row in enumerate(rows):
            for c, dark in enumerate(row):
                small.set_at((c, y), (0, 0, 0) if dark else (255, 255, 255))
        return pygame.transform.scale(small, (len(rows) * (size // len(rows)),) * 2)

    def page_phone(self, x, w):
        self.heading(x, w, "Connect a phone", "Developer")
        self.qr = self.qr or self.code_picture(PHONE_URL + "#k=" + TOKEN, 520)
        self.screen.blit(self.qr, (x, 136))
        for i, line in enumerate(["Join the same Wi-Fi as SARA.", "Point the phone's camera at this code.",
                                  "Open the link in Chrome.", "In the Chrome menu, choose Add to Home screen."]):
            look.card(self.screen, RAISED, (x + 560, 146 + i * 70, 48, 48), 24)
            self.text(str(i + 1), x + 584, 170 + i * 70, 24, TEXT, True, "center")
            self.text(line, x + 626, 170 + i * 70, 24, anchor="midleft", width=w - 626)
        self.paragraph("This code gives full access to the inventory. Only show it to people in your home.",
                       x + 560, 460, w - 560, 23, ACCENT, 3)

    # ---- add an item ----
    def reset_form(self):
        self.form = {"name": "", "quantity": 1, "unit": "pcs", "category": "Vegetables", "shelf": 0,
                     "barcode": None, "owner": None,
                     "emoji": None,  # the picture that was tapped; until then it follows the name
                     "sorted": False}  # was the type chosen by a person or the barcode? If not, it follows too
        self.keys = "abc"

    def add_by_hand(self):
        self.reset_form()
        self.go("Add")

    def set(self, **values):
        self.form.update(values)

    def type(self, key):
        if len(self.form["name"]) < 40:
            name = self.form["name"]
            self.rename(name + (key if name else key.strip().upper()))

    def rename(self, name):
        self.form["name"] = name
        found = emojis.matches(name)
        if found and not self.form["sorted"]:
            self.form["category"] = found[0][2]

    def pick_emoji(self, row):
        """Also fills in the name, when nothing has been typed or only another picture was tapped."""
        picture, name, category = row[:3]
        if not self.form["name"].strip() or self.form["name"] in [other[1] for other in emojis.TABLE]:
            self.form["name"] = name
        self.set(emoji=picture, category=category)

    def save(self):
        f = self.form
        name = f["name"].strip()
        if not name:
            self.show_toast("Type a name first.")
            return
        self.send("/items", {"name": name, "quantity": f["quantity"], "unit": f["unit"],
                             "category": f["category"], "shelf_life_days": SHELF[f["shelf"]][1],
                             "barcode": f["barcode"], "owner": f["owner"], "emoji": f["emoji"]},
                  name + " added")

    def page_add(self, x, w):
        f = self.form
        picture = f["emoji"] or emojis.guess(f["name"], f["category"])
        self.field((x + 80, 14, w - 420, 60), f["name"], "Item name", note=f["barcode"])
        self.lively(picture, x + 36, 46, 58)
        self.button((x + w - 328, 14, 154, 60), "Cancel", lambda: self.go("Inventory"))
        self.button((x + w - 162, 14, 162, 60), "Save", self.save, True, icon="check")

        step, left, room = STEPS.get(f["unit"], 1), x + 116, w - 116
        self.text("Amount", x, 109, 22, MUTED, anchor="midleft")
        self.button((left, 84, 84, 50), "−",
                    lambda: self.set(quantity=max(step, f["quantity"] - step)), size=36)
        self.text("{:g}".format(f["quantity"]), left + 146, 109, 32, TEXT, True, "center")
        self.button((left + 208, 84, 84, 50), "+", lambda: self.set(quantity=f["quantity"] + step), size=36)
        for i, unit in enumerate(STEPS):
            self.button((left + 332 + i * 110, 84, 102, 50), unit,
                        lambda u=unit: self.set(unit=u, quantity=STEPS[u]), "chosen" if unit == f["unit"] else False)
        self.text("Type", x, 165, 22, MUTED, anchor="midleft")
        for i, name in enumerate(CATEGORIES):
            self.button((left + i * 113, 141, 108, 48), name, lambda c=name: self.set(category=c, sorted=True),
                        "chosen" if name == f["category"] else False, 18)
        self.text("Keeps for", x, 220, 22, MUTED, anchor="midleft")
        for i, (label, _) in enumerate(SHELF):
            self.button((left + i * 203, 196, 198, 48), label, lambda s=i: self.set(shelf=s),
                        "chosen" if i == f["shelf"] else False, 21)
        if self.people:
            self.text("Whose", x, 275, 22, MUTED, anchor="midleft")
            self.choose_person(left, 251, room, "Everyone", self.people, f["owner"],
                               lambda who: self.set(owner=who), 48)
        self.text("Picture", x, 336, 22, MUTED, anchor="midleft")
        typed = "" if f["emoji"] and f["name"] in [row[1] for row in emojis.TABLE] else f["name"]
        self.emoji_row(left, 306, emojis.suggest(typed, f["category"], 10), picture, self.pick_emoji)
        self.keyboard(x, w, 376, self.type, lambda: self.rename(f["name"][:-1]))

    def emoji_row(self, x, y, rows, chosen, choose):
        for i, row in enumerate(rows):
            self.button((x + i * 101, y, 94, 62), "", lambda r=row: choose(r), "chosen" if row[0] == chosen else False)
            self.emoji(row[0], x + i * 101 + 47, y + 31, 46)

    def keyboard(self, x, w, top, press, delete):
        def layout(kind):
            self.keys = kind
        rows, kh = {"#+=": SYMBOLS, "123": NUMBERS}.get(self.keys, KEYS), 76
        kw = 200 if self.keys == "123" else (w + 8) // 10 - 8
        for r, row in enumerate(rows):
            row = row.upper() if self.keys == "ABC" else row
            left = x + (w - len(row) * (kw + 8) + 8) // 2
            for c, key in enumerate(row):
                self.button((left + c * (kw + 8), top + r * (kh + 8), kw, kh), key, lambda k=key: press(k), size=31,
                            key=True)
        y = top + 4 * (kh + 8)
        for i, kind in enumerate(("abc", "ABC", "123", "#+=")):
            self.button((x + i * 92, y, 84, kh), kind, lambda k=kind: layout(k), "chosen" if kind == self.keys else False)
        space = 748 if len(rows) > 4 else 376  # the last symbols need the room
        self.button((x + space, y, w - 188 - space, kh), "Space", lambda: press(" "), key=True)
        self.button((x + w - 180, y, 180, kh), "Delete", delete, key=True)

    def choose_person(self, x, y, w, nobody, people, chosen, choose, h=56):
        """One row of buttons: nobody in particular, then each person."""
        options = [(None, nobody)] + [(p["id"], called(p)) for p in people[:7]]
        bw = min(198, (w - 5 * (len(options) - 1)) // len(options))
        for i, (who, name) in enumerate(options):
            self.button((x + i * (bw + 5), y, bw, h), name, lambda p=who: choose(p), "chosen" if who == chosen else False, 21)

    # ---- one item: shared, or each person's own ----
    def open_item(self, item):
        self.go("Item")
        self.item = item["id"], item.get("owner_id")

    def page_item(self, x, w):
        lines = [i for i in self.items if i["id"] == self.item[0]]
        if not lines:
            self.heading(x, w, "Item", "Inventory")
            self.empty(x, 150, "This item is no longer in the inventory.", picture="jar")
            return
        personal = bool(lines[0].get("personal"))
        name = lines[0].get("product") or lines[0]["name"]
        picture = self.picture_of(lines[0])
        self.button((x, 28, 64, 64), "Back", lambda: self.go("Inventory"), icon="back", bare=True)
        self.lively(picture, x + 124, 62, 64)
        self.text(name, x + 172, 60, 42, TEXT, "black", "midleft", w - 172)
        half = (w - 16) // 2
        look.card(self.screen, PANEL, (x, 120, half, 408), 24)
        self.text("In stock", x + 26, 156, 24, MUTED, anchor="midleft")
        for n, line in enumerate(lines[:5]):
            y = 208 + n * 64
            person = next((p for p in self.people if p["id"] == line.get("owner_id")), None)
            whose = line["name"][:-len(name) - 3] if line.get("owner_id") else "Nobody's yet" if personal else "Everyone"
            if person:
                self.face(person, x + 48, y, 44)
            else:
                self.icon("home" if not personal else "jar", x + 48, y, 36, MUTED)
            self.text(whose, x + 86, y, 27, anchor="midleft", width=half - 280)
            self.text("Out" if line["quantity"] <= 0 else amount(line["quantity"], line["unit"]), x + half - 26, y, 28,
                      WARN if line["quantity"] <= 0 else TEXT, True, "midright")
        left = x + half + 16
        self.text("Who uses it?", left, 142, 24, MUTED, anchor="midleft")
        path = "/items/{}/share".format(lines[0]["id"])
        for i, (label, own, icon) in enumerate([("Everyone, it is shared", False, "home"), ("Each person has their own", True, "people")]):
            self.button((left, 172 + i * 92, half, 80), label,
                        lambda o=own: None if o == personal else self.send(path, {"personal": o}, name + " updated"),
                        "chosen" if own == personal else False, 25, icon=icon)
        spare = [i for i in lines if not i.get("owner_id") and i["quantity"] > 0]
        if spare:
            self.paragraph("Whose is the {} in stock? SARA asks before it changes anything.".format(
                amount(spare[0]["quantity"], spare[0]["unit"])), left, 372, half, 22, MUTED, 2)
            shown = self.people[:4]
            bw = (half - 8 * (len(shown) - 1)) // max(1, len(shown))
            for i, p in enumerate(shown):
                self.button((left + i * (bw + 8), 444, min(bw, 220), 72), called(p), lambda who=p["name"]: self.tell_sara(
                    "{} is personal, the one in stock is {}'s".format(name, who)))
        self.text("Picture", x, 582, 24, MUTED, anchor="midleft")
        self.emoji_row(x + 116, 551, emojis.suggest(name, lines[0]["category"], 10), picture, lambda row: self.send(
            "/items/{}/emoji".format(lines[0]["id"]), {"emoji": row[0]}, name + " updated"))

    # ---- people ----
    def page_people(self, x, w):
        self.heading(x, w, "People", actions=[("Everyone's tastes", "heart", lambda: self.open_tastes(None)),
                                              ("Add a person", "plus", lambda: self.open_name(None))])
        if not self.people:
            self.empty(x, 150, "Nobody yet. Add the people who live here.", picture="people")
        for y, person in self.rows(x, w, 116, self.people, 108):
            own = [i for i in self.items if i.get("owner_id") == person["id"]]
            lit = self.pressable((x, y, w, 98), "Open " + person["name"], lambda p=person: self.open_person(p))
            look.card(self.screen, RAISED if lit else PANEL, (x, y, w, 98), 22)
            self.face(person, x + 58, y + 49, 66)
            self.text(person["name"], x + 112, y + 15, 31, TEXT, True, width=600)
            self.text(", ".join(i["product"] for i in own) or "No items of their own", x + 112, y + 56, 22, MUTED, width=w - 200)
            self.icon("forward", x + w - 40, y + 49, 32, MUTED)

    def open_person(self, person):
        self.go("Person")
        self.person, self.things = person, None

        def work():
            try:
                self.post({"person": person["id"], "things": call("/people/{}".format(person["id"]))})
            except (ApiError, OSError, ValueError) as e:
                self.post({"person": person["id"], "things": str(e) if isinstance(e, ApiError)
                           else "Can't reach the inventory server."})
        threading.Thread(target=work, daemon=True).start()

    def page_person(self, x, w):
        self.button((x, 28, 64, 64), "Back", lambda: self.go("People"), icon="back", bare=True)
        self.face(self.person, x + 120, 60, 64)
        self.text(self.person["name"], x + 168, 60, 42, TEXT, "black", "midleft", w - 520)
        self.button((x + w - 340, 28, 164, 64), "Rename", lambda: self.open_name(self.person), icon="pencil")
        self.button((x + w - 164, 28, 164, 64), "Delete", self.open_remove, icon="trash")
        for i, (label, icon, action) in enumerate((("Get to know", "sparkle", self.open_chat), ("About", "pencil", self.open_about),
                                                   ("Tastes", "heart", self.open_tastes))):
            self.button((x + i * 380, 116, 368, 76), label, lambda a=action: a(self.person), not i, 26, icon=icon)
        things = self.things
        if things is None or isinstance(things, str) or not things:
            self.text("Looking" if things is None else things or "Nothing of their own yet.", x, 232, 26, MUTED, width=w)
            if things == []:
                self.text("Tap Add an item in Inventory and choose {} under Whose,".format(called(self.person)),
                          x, 282, 24, MUTED, width=w)
                self.text("or say \"add a soap for {}\".".format(called(self.person)), x, 318, 24, MUTED, width=w)
            return
        for y, thing in self.rows(x, w, 212, things):
            left, out = thing["days_left"], thing["quantity"] <= 0
            self.row(x, y, w)
            self.emoji(self.picture_of(thing), x + 42, y + 38, 50)
            self.text(thing["name"], x + 82, y + 8, 28, TEXT, True, width=520)
            self.text("Uses " + thing["use"] if thing["use"] else "SARA is still learning how fast this goes",
                      x + 82, y + 44, 21, MUTED, width=520)
            self.text("Out" if out else amount(thing["quantity"], thing["unit"]), x + 730, y + 38, 28,
                      WARN if out else TEXT, True, "center")
            if left is not None and not out:
                self.text("About {} day{} left".format(left, "" if left == 1 else "s") if left else "May run out today",
                          x + w - 22, y + 38, 24, WARN if thing["status"] in ("low", "out") else MUTED, anchor="midright")

    # ---- about: what SARA knows about someone besides tastes ----
    def open_about(self, person):
        self.go("About")
        self.person, self.sure = person, None
        self.load("about", "/people/{}/about".format(person["id"]))

    def note_row(self, x, y, w, text, note, sure, color=TEXT):
        """A line with a small note under it."""
        self.row(x, y, w)
        self.text(text, x + 22, y + (8 if note else 21), 27, color, width=w - 270)
        self.text(note, x + 22, y + 44, 21, WARN if sure else MUTED, width=w - 270)

    def page_about(self, x, w):
        person, base = self.person, "/people/{}/".format(self.person["id"])
        self.heading(x, w, "About " + called(person), "Person", [("Add", "plus", lambda: self.open_write(
            "What should SARA remember about {}?".format(called(person)), "College till 5 on weekdays", self.save_fact,
            lambda: self.open_about(person)), True)])
        known = self.waiting("about", x, 140, "Looking")
        if not known:
            return
        rows = [(f["text"], "", "about/{}/delete".format(f["id"])) for f in known["facts"]]
        if known["recordings"]:
            rows.append(("{} recording{} of their voice".format(known["recordings"], "" if known["recordings"] == 1 else "s"),
                         "From the chat. Kept on the Jetson, to learn the voice", "recordings/delete"))
        if not rows:
            self.text("Nothing yet. Tap Add, or Get to know on the page before.", x, 140, 26, MUTED)

        def remove(path):
            if self.sure != path:  # can't be undone, so it needs a second tap
                self.sure = path
                return
            self.load("about", base + path, {}, 20, lambda _: self.page == "About" and self.person == person and self.open_about(person))
        for y, (text, note, path) in self.rows(x, w, 116, rows):
            sure = self.sure == path
            self.note_row(x, y, w, text, "Sure? This can't be undone." if sure else note, sure)
            self.button((x + w - 208, y + 8, 200, 60), "Yes, delete" if sure else "Delete", lambda p=path: remove(p), sure and "danger", 23, icon="trash")

    def save_fact(self, text):
        person = self.person

        def done(value):
            if not isinstance(value, ApiError) and self.page == "Write":
                self.open_about(person)
        if not ("fact" in self.loaded and self.loaded["fact"] is None):  # a second tap while it is being saved
            self.load("fact", "/people/{}/about".format(person["id"]), {"text": text}, 20, done)

    def open_write(self, title, hint, save, back):
        """A page to type a sentence on."""
        self.go("Write")
        self.writing, self.written, self.keys = (title, hint, save, back), "", "abc"

    def page_write(self, x, w):
        title, hint, save, back = self.writing
        self.paragraph(title, x, 20, w - 356, 26, TEXT, 3, True)
        self.button((x + w - 332, 20, 154, 64), "Cancel", back)
        self.button((x + w - 166, 20, 166, 64), "Save", lambda: save(self.written.strip()) if self.written.strip()
                    else self.show_toast("Type something first."), True, icon="check")
        self.typing = pygame.Rect((x, 140, w, 120))
        look.outline(self.screen, ACCENT, PANEL, self.typing, 18)
        self.paragraph(self.written or hint, x + 24, 160, w - 48, 28, TEXT if self.written else MUTED, 2)

        def press(key):
            if len(self.written) < 100:
                self.written += key if self.written else key.strip().upper()

        def delete():
            self.written = self.written[:-1]
        self.keyboard(x, w, 300, press, delete)

    # ---- tastes: what someone likes, and what they must not get ----
    def open_tastes(self, person):
        self.go("Tastes")
        self.person, self.sure = person, None
        self.load("tastes", "/tastes/{}".format(person["id"] if person else 0))

    def page_tastes(self, x, w):
        person = self.person
        self.heading(x, w, called(person) + "'s tastes" if person else "Everyone's tastes", "Person" if person else "People",
                     [("Add", "plus", self.open_taste, True)])
        tastes = self.waiting("tastes", x, 140, "Looking")
        if tastes == []:
            self.text("Nothing yet. Tap Add, or tell SARA:", x, 140, 26, MUTED)
            for i, line in enumerate(("I'm allergic to peanuts", "Raj loves Amul butter", "I want low sugar biscuits",
                                      "Get the cheapest detergent")):
                words = "\"{}\"".format(line)
                look.card(self.screen, PANEL, (x, 196 + i * 72, self.font(26).size(words)[0] + 52, 60), 30)
                self.text(words, x + 26, 226 + i * 72, 26, anchor="midleft")

        def remove(taste):
            key = taste["kind"], taste["id"]
            if taste.get("strict") and self.sure != key:
                self.sure = key  # an allergy needs a second tap
                return
            self.load("tastes", "/tastes/{}/{}/delete".format(*key), {}, 20, lambda _: self.page == "Tastes" and self.open_tastes(person))
        for y, taste in self.rows(x, w, 116, tastes or []):
            sure = taste["id"] is not None and self.sure == (taste["kind"], taste["id"])
            note = ("Sure? SARA may then buy it." if sure else "Allergy: SARA never picks it" if taste.get("strict") else
                    "SARA learned this from what you buy" if taste.get("learned") else
                    {"rule": "Diet: SARA never picks what breaks it", "quality": "Quality", "style": "How to spend"}.get(taste["kind"], ""))
            self.note_row(x, y, w, taste["text"], note, sure, WARN if taste.get("strict") else TEXT)
            if taste["id"] is not None:
                self.button((x + w - 218, y + 8, 210, 60), "Yes, remove" if sure else "Remove", lambda t=taste: remove(t), sure and "danger", 23, icon="trash")

    def open_taste(self):
        self.go("Taste")
        self.taste, self.kind, self.keys = "", None, "abc"

    def page_taste(self, x, w):
        who = called(self.person) if self.person else "Everyone"
        self.field((x, 20, w - 348, 64), self.taste, "Food, item or brand")
        self.button((x + w - 332, 20, 154, 64), "Cancel", lambda: self.open_tastes(self.person))
        self.button((x + w - 166, 20, 166, 64), "Save", self.save_taste, True, icon="check")
        self.text("{}...".format(who), x, 104, 26, TEXT, True, width=w)
        wide = (w + 8) // len(TASTES)
        for i, (label, _) in enumerate(TASTES):
            self.button((x + i * wide, 146, wide - 8, 66), label, lambda k=i: setattr(self, "kind", k),
                        "chosen" if i == self.kind else False, 22)
        self.text("Or a diet", x, 272, 24, MUTED, anchor="midleft")
        for i, diet in enumerate(DIETS):
            self.button((x + 130 + i * 251, 239, 243, 66), diet, lambda d=diet: self.add_taste({"rule": d, "strict": False}), size=23)

        def press(key):
            if len(self.taste) < 40:
                self.taste += key if self.taste else key.strip().upper()

        def delete():
            self.taste = self.taste[:-1]
        self.keyboard(x, w, 372, press, delete)

    def save_taste(self):
        about = self.taste.strip()
        if not about or self.kind is None:
            self.show_toast("Type a name first." if not about else "Choose one: allergic to, loves and so on.")
            return
        more = TASTES[self.kind][1]
        self.add_taste(dict(more, **{"rule" if "strict" in more else "about": about}))

    def add_taste(self, body):
        person = self.person

        def done(value):
            if not isinstance(value, ApiError) and self.page == "Taste" and self.person == person:
                self.open_tastes(person)
        if not ("taste" in self.loaded and self.loaded["taste"] is None):  # a second tap while it is being saved
            self.load("taste", "/tastes/{}".format(person["id"] if person else 0), body, 20, done)

    def open_name(self, person):
        self.go("Name")
        self.person, self.keys = person, "abc"
        first, _, last = person["name"].partition(" ") if person else ("", "", "")
        self.names = [person.get("first", first), person.get("last", last)] if person else ["", ""]
        self.part = 1 if self.names[0] and not self.names[1] else 0

    def page_name(self, x, w):
        wide = (w - 80 - 348 - 12) // 2
        full = " ".join(name.strip() for name in self.names).strip()
        if full:
            self.face(dict(self.person or {"id": max([p["id"] for p in self.people], default=0) + 1}, name=full), x + 32, 52, 64)
        else:
            self.icon("people", x + 32, 52, 44, MUTED)
        for part, hint in enumerate(("First name", "Last name")):
            rect = pygame.Rect(x + 80 + part * (wide + 12), 20, wide, 64)
            if part == self.part:
                self.field(rect, self.names[part], hint, 28)
                continue
            lit = self.pressable(rect, hint, lambda part=part: setattr(self, "part", part))
            look.card(self.screen, RAISED if lit else PANEL, rect, 16)
            self.text(self.names[part] or hint, rect.x + 22, rect.centery, 28, TEXT if self.names[part] else MUTED, anchor="midleft", width=wide - 44)
        self.button((x + w - 332, 20, 154, 64), "Cancel", lambda: self.go("Person" if self.person else "People"))
        self.button((x + w - 166, 20, 166, 64), "Save", self.save_name, all(name.strip() for name in self.names), icon="check")
        first = self.names[0].strip()
        self.text("SARA says \"{0}\". The last name is for when there is another {0}.".format(first) if first
                  else "SARA uses the first name. The last name keeps two people with the same one apart.",
                  x + 80, 134, 24, MUTED, width=w - 80)

        def press(key):
            name = self.names[self.part]
            if key == " " and not self.part:
                self.part = 1 if name.strip() else 0  # "Raj Sharma" typed in one go
            elif len(name) < 40 and (name or key != " "):
                self.names[self.part] += key.upper() if not name or name.endswith(" ") else key

        def delete():
            if not self.names[self.part]:
                self.part = 0
            self.names[self.part] = self.names[self.part][:-1]
        self.keyboard(x, w, 220, press, delete)

    def save_name(self):
        first, last = (" ".join(name.split()) for name in self.names)
        if not first or not last:
            self.part = 1 if first else 0
            self.show_toast("Type the last name too." if first else "Type the first name.")
        elif self.person:
            self.send("/people/{}/rename".format(self.person["id"]), {"first": first, "last": last}, "Renamed to {} {}".format(first, last))
        else:
            self.send("/people", {"first": first, "last": last}, "{} {} added".format(first, last))

    def open_remove(self):
        self.go("Remove")
        self.give_to = None

    def page_remove(self, x, w):
        name, others = called(self.person), [p for p in self.people if p["id"] != self.person["id"]]
        self.face(self.person, x + 34, 60, 64)
        self.text("Delete {}?".format(self.person["name"]), x + 84, 60, 42, TEXT, "black", "midleft", w - 84)
        y = self.paragraph("This can't be undone. What {} bought and used stays in the history, without the name. "
                           "Their routines, tastes and allergies are deleted. SARA will still remember "
                           "{} if they come back: what she learnt, and their voice.".format(name, name), x, 120, w, 26, MUTED)
        self.text("Who gets their items?", x, y + 30, 28, TEXT, True)
        self.choose_person(x, y + 76, w, "Nobody", others, self.give_to, lambda who: setattr(self, "give_to", who), 64)
        self.button((x, y + 200, 320, 88), "Keep " + name, lambda: self.go("Person"), size=26)
        self.button((x + 336, y + 200, 320, 88), "Delete " + name, self.remove_person, "danger", 26, icon="trash")

    def remove_person(self):
        self.send("/people/{}/delete".format(self.person["id"]), {"give_to": self.give_to},
                  self.person["name"] + " deleted. SARA will still remember them.")
        self.person = None
        self.go("People")

    # ---- SARA's voice ----
    def open_voice(self):
        self.go("Voice")
        self.voices = None
        self.with_voices("Looking for voices")

    def with_voices(self, busy, work=None, done=""):
        """Does something with the voices in the background, then lists them again."""
        if self.busy:
            return
        self.busy = busy

        def run():
            toast, voices = done, []
            try:
                if work:
                    work()
                voices = call("/voices")
            except ApiError as e:
                toast, voices = str(e), self.voices or []
            except (OSError, ValueError):
                toast, voices = "Can't reach the inventory server.", self.voices or []
            self.post({"voices": voices, "toast": toast})
        threading.Thread(target=run, daemon=True).start()

    def page_voice(self, x, w):
        self.heading(x, w, "SARA's voice", "Developer")
        on = self.wake_word.get("speech_on")
        self.switch((x, 116, 480, 68), "Read answers out is " + ("on" if on else "off"), bool(on),
                    lambda: self.ask_host("Saving", "speech_set", on=not on), on is not None and not self.busy)
        self.text(self.busy, x + 504, 150, 24, ACCENT, anchor="midleft", width=w - 504)
        if self.voices == []:
            self.empty(x, 220, "No voices to choose from.", picture="speaker")

        def hear(voice):
            sound = fetch("/voices/try", json.dumps({"voice": voice["id"]}).encode(), 40)
            host("speech_play", 60, audio=base64.b64encode(sound).decode())
        for y, voice in self.rows(x, w, 204, self.voices or []):
            ready = voice["ready"] and not self.busy
            self.row(x, y, w)
            self.text(voice["id"].replace("-", " ").capitalize(), x + 22, y + 8, 28, TEXT, True, width=600)
            self.text(voice["about"] if voice["ready"] else "Not ready on the Jetson", x + 22, y + 44, 21, MUTED, width=w - 460)
            self.button((x + w - 408, y + 8, 160, 60), "Hear it", lambda v=voice: self.with_voices("Speaking", lambda: hear(v)),
                        enabled=ready and on is not None, size=23, icon="play")
            self.button((x + w - 236, y + 8, 228, 60), "In use" if voice["in_use"] else "Use this voice",
                        lambda v=voice: self.with_voices("Changing the voice", lambda: call("/voices", {"voice": v["id"]}),
                                                         "Changed"), "chosen" if voice["in_use"] else False,
                        enabled=ready and not voice["in_use"], size=23)

    # ---- main loop ----
    def tap(self, pos):
        self.touch = pos
        action = self.action_at(pos)
        if action:
            action()
        elif self.page == "Sleep":
            self.tap_scene()

    def tap_scene(self):
        """The cat, the plant, the glass and more answer a tap. Elsewhere the arrow shows the way to SARA."""
        now = time.monotonic()
        if not (self.room and self.room.touch(self.touch, now)):
            self.nudged = now

    def action_at(self, pos):
        return next((action for rect, action in reversed(self.hits) if rect.collidepoint(pos)), None)

    # On a list that scrolls, a button works when the finger lifts, because the finger may be scrolling.
    def finger_down(self, pos):
        self.held, self.touched = True, time.monotonic()
        if self.page == "Sleep":
            self.awake_at = self.touched
        self.corner(pos)
        if self.reveal:
            self.finger = None
            return  # what is under the finger is still on its way
        if self.page == "Sleep" or self.with_sara():  # a tap works when the finger lifts, because it may be swiping
            self.touch = pos
            self.finger = {"lift": True, "start": pos[1], "from": self.lift, "action": self.action_at(pos), "moved": False,
                           "trail": [(time.monotonic(), pos[1])]}
            return
        if not (self.view and self.reach and self.view.collidepoint(pos)):
            self.finger = None
            self.tap(pos)
            return
        action = None if self.speed else self.action_at(pos)  # touching a moving list only stops it
        self.speed = 0
        self.finger = {"start": pos[1], "offset": self.offset, "action": action, "moved": False,
                       "trail": [(time.monotonic(), pos[1])]}

    def finger_move(self, pos):
        f = self.finger
        if not f:
            return
        if f.get("lift"):
            f["moved"] = f["moved"] or abs(pos[1] - f["start"]) > 18
            f["trail"] = f["trail"][-5:] + [(time.monotonic(), pos[1])]
            if f["moved"] and self.page == "Sleep":
                self.lift = min(1, max(0, f["from"] + (f["start"] - pos[1]) / H))
            return
        if not f["moved"] and abs(pos[1] - f["start"]) > 14:
            f.update(moved=True, start=f["start"] + (14 if pos[1] > f["start"] else -14))  # so the list doesn't jump
        if f["moved"]:
            self.offset = min(max(0, f["offset"] + f["start"] - pos[1]), self.reach)
            f["trail"] = f["trail"][-5:] + [(time.monotonic(), pos[1])]

    def finger_up(self, _pos):
        self.held = False
        f, self.finger = self.finger, None
        if not f:
            return
        if not f["moved"]:
            if f["action"]:
                f["action"]()
            elif self.page == "Sleep":
                self.tap_scene()
            return
        (then, a), (last, b) = f["trail"][0], f["trail"][-1]
        if f.get("lift"):
            quick = (a - b) / (last - then) if last > then and time.monotonic() - last < 0.12 else 0  # pixels a second, up
            if self.page == "Sleep":
                self.lift_to = 1 if quick > 500 or self.lift > 0.3 and quick > -300 else 0
            elif b - f["start"] > 110:  # down, on SARA's screen
                self.touch = W // 2, 0
                self.go("Sleep")
            return
        if time.monotonic() - last < 0.1 and last > then:  # let go while moving: the list glides on
            self.speed = max(-4000, min(4000, (a - b) / (last - then)))

    def glide(self, seconds):
        if not self.speed:
            return
        self.offset += self.speed * seconds
        self.speed *= 0.05 ** seconds
        if abs(self.speed) < 40 or not 0 < self.offset < self.reach:
            self.speed = 0
        self.offset = min(max(0, self.offset), self.reach)

    def handle(self, event):
        if event.type == pygame.QUIT:
            self.running = False
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.finger_down(event.pos)
        elif event.type == pygame.MOUSEMOTION:
            self.finger_move(event.pos)
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.finger_up(event.pos)
        elif event.type == self.wake:
            if hasattr(event, "camera"):
                self.receive_camera(event.camera)
            else:
                self.receive(event.result)

    def run(self):
        self.jobs.put(None)
        drawn = time.monotonic()
        while self.running:
            now = time.monotonic()
            self.glide(min(0.1, now - drawn))
            drawn = now
            self.draw()
            # Sleeping between events keeps the Pi cool; once a second is enough for the clock.
            for event in [pygame.event.wait(10 if self.speed else self.pause)] + pygame.event.get():
                self.handle(event)
        pygame.quit()


def main():
    output = panel.Framebuffer()
    print("Panel {}x{}, {} bit".format(output.width, output.height, output.bits), flush=True)
    try:
        app = App(output)
        signal.signal(signal.SIGTERM, lambda *_: setattr(app, "running", False))
        kinds = {"down": pygame.MOUSEBUTTONDOWN, "move": pygame.MOUSEMOTION, "up": pygame.MOUSEBUTTONUP}
        panel.watch_touch((output.width, output.height), lambda what, pos: pygame.event.post(
            pygame.event.Event(kinds[what], button=1, pos=pos)))
        app.run()
    finally:
        output.close()


if __name__ == "__main__":
    main()
