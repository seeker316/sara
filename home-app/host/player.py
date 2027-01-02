"""SARA as a speaker in the Spotify app: follows Spotify's own player and plays its sound.

The player (Soloist) runs as sara-music.service, as a user without rights. It tells what plays over a
socket on this Pi only, and leaves its sound in a pipe. This passes the sound to the Bluetooth speaker, or
else to the 3.5 mm socket, and steps aside while SARA listens or speaks.
"""
import base64
import json
import os
import re
import select
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request

PROGRAM = os.environ.get("SARA_MUSIC_PROGRAM", "/opt/sara/music/soloist")
STATE = os.environ.get("SARA_MUSIC_STATE", "/var/lib/sara-music")
PIPE = os.environ.get("SARA_MUSIC_PIPE", "/run/sara-music/sound")
PORT = int(os.environ.get("SARA_MUSIC_PORT", "9090"))
SECOND = 44100 * 4  # bytes: two channels of 16 bits
START, MOST = SECOND * 3 // 10, SECOND * 3 // 2  # sound to collect before playing, and at most to keep
BIGGEST = 4000000  # bytes, of a message or a cover
STEP = 15  # how much louder or quieter at once, of 100
PRESSES = {"play": "play", "pause": "pause", "next": "skip_next", "previous": "skip_prev"}


class Refused(Exception):
    """What the player could not do, for the person at the screen."""


class Line:
    """Just enough of a WebSocket to talk to a program on this Pi."""

    def __init__(self, port):
        self.socket = socket.create_connection(("127.0.0.1", port), 5)
        self.lock = threading.Lock()
        try:
            self.socket.sendall("GET / HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {}\r\n\r\n".format(
                                    port, base64.b64encode(os.urandom(16)).decode()).encode())
            self.file = self.socket.makefile("rb")
            if b" 101 " not in self.file.readline(1000):
                raise OSError("not a WebSocket")
            while self.file.readline(1000) not in (b"\r\n", b""):
                pass
            self.socket.settimeout(None)
        except OSError:
            self.socket.close()
            raise

    def exactly(self, size):
        data = self.file.read(size)
        if len(data) < size:
            raise OSError("the player went away")
        return data

    def read(self):
        whole = b""
        while True:
            first, size = self.exactly(2)
            if size > 125:
                size = struct.unpack("!H", self.exactly(2))[0] if size == 126 else struct.unpack("!Q", self.exactly(8))[0]
            if size + len(whole) > BIGGEST:
                raise OSError("too much at once")
            data, kind = self.exactly(size), first & 15
            if kind == 8:
                raise OSError("the player said goodbye")
            if kind == 9:
                self.write(data, 10)
            elif kind in (0, 1):
                whole += data
                if first & 128:
                    return json.loads(whole.decode("utf-8", "replace"))

    def write(self, data, kind=1):
        mask = os.urandom(4)
        head = bytes([128 | kind, 128 | len(data)]) if len(data) < 126 else bytes([128 | kind, 254]) + struct.pack("!H", len(data))
        with self.lock:
            self.socket.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()


def name_of(entity):
    return ((entity or {}).get("decorations") or {}).get("identity", {}).get("name") or ""


class Player:
    AFTER = {"voice": 12, "speech": 3, "test": 2}  # seconds from the end of each until the music goes on
    HOLD = 150  # seconds a talk may keep the music silent without a new word from the screen
    IDLE = 1.5  # seconds without sound before the speaker is let go

    def __init__(self, output, busy):
        """output(): (ALSA device, is it the speaker that also is the microphone). busy(): someone uses the sound."""
        self.output, self.busy = output, busy
        self.line, self.now, self.answer = None, {}, None
        self.logged_in = self.active = False
        self.answered, self.pressing = threading.Event(), threading.Lock()
        self.gate = threading.Lock()  # held while the sound is being opened or closed
        self.aside, self.resume, self.free_at, self.after = False, False, 0, 2
        self.process, self.wireless, self.problem = None, False, ""
        self.talk, self.held = None, 0  # which talk keeps the music silent, and until when at most

    def start(self):
        for work in (self.follow, self.pump):
            threading.Thread(target=work, daemon=True).start()

    # ---- what the player says ----
    def follow(self):
        while True:
            if os.path.exists(PROGRAM):
                try:
                    line = Line(PORT)
                    print("Spotify's player is here", flush=True)
                    self.line = line
                    while True:
                        self.take(line.read())
                except (OSError, ValueError, AttributeError, TypeError, KeyError) as e:
                    if self.line:
                        print("Spotify's player:", e, flush=True)
                        self.line.close()
                self.line, self.now, self.logged_in, self.active, self.resume = None, {}, False, False, False
            time.sleep(3)

    def take(self, said):
        kind = said.get("type")
        if kind in ("auth_state", "device_changed"):
            self.logged_in = bool(said.get("logged_in", self.logged_in or kind == "device_changed"))
            self.active = bool(said.get("is_active"))
        elif kind == "playback_state":
            self.now, self.logged_in, self.active = said, True, bool(said.get("is_active", self.active))
        elif kind in ("track_changed", "playback_changed", "position_sync", "volume_changed"):
            self.now = dict(self.now, **{k: said[k] for k in ("item", "status", "position", "volume") if k in said})
        elif kind in ("command_result", "error"):
            self.answer = said
            self.answered.set()

    def playing(self):
        return self.active and self.now.get("status") in ("playing", "buffering")

    def send(self, command, wait=2, **values):
        with self.pressing:
            line = self.line
            if not line:
                raise Refused("Spotify is not ready yet. Try again in a moment.")
            self.answered.clear()
            try:
                line.write(json.dumps(dict(values, type="command", command=command)).encode())
            except OSError:
                raise Refused("Spotify is not ready yet. Try again in a moment.")
            if wait and self.answered.wait(wait) and self.answer.get("type") == "error":
                print("Spotify's player refused {}: {}".format(command, str(self.answer.get("message"))[:200]), flush=True)
                raise Refused("Spotify can't do that right now. Play something on your phone first.")

    # ---- making room for SARA's ears and voice ----
    def needs_speaker(self):
        """True while music plays on the Bluetooth speaker: its microphone can't be used then."""
        return self.wireless and (self.playing() or self.resume)

    def step_aside(self, reason):
        """Silences the music now. It goes on by itself some seconds after the sound is free again."""
        self.after, self.free_at = self.AFTER[reason], None
        with self.gate:
            first, self.aside = not self.aside, True
            self.close()
        if self.playing() and first:
            self.resume = True
            try:
                self.send("pause", wait=0)  # the microphone must not wait for the answer
            except Refused:
                pass

    def hold(self, talk, on):
        """A whole talk is one: the music stays silent while SARA thinks and between the turns, until the talk is over."""
        if on:
            self.talk, self.held = talk, time.monotonic() + self.HOLD
        elif talk == self.talk:  # an earlier talk that ends late does not end this one
            self.talk, self.held, self.after = None, 0, self.AFTER["test"]

    def come_back(self):
        if self.busy() or time.monotonic() < self.held:
            self.free_at = None
        elif self.free_at is None:
            self.free_at = time.monotonic()
        elif time.monotonic() - self.free_at >= self.after:
            self.aside = False
            if self.resume:
                try:
                    self.send("play")
                except Refused:
                    pass
                self.resume = False

    # ---- the sound ----
    def open(self):
        device, self.wireless = self.output()
        self.process = subprocess.Popen(["aplay", "-q", "-D", device, "-t", "raw", "-f", "S16_LE", "-r", "44100", "-c", "2",
                                         "--buffer-time=400000"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, bufsize=0)
        os.set_blocking(self.process.stdin.fileno(), False)

    def close(self):
        process, self.process = self.process, None
        if process:
            process.kill()
            process.wait()
            process.stdin.close()

    def pump(self):
        while True:
            try:
                pipe = os.open(PIPE, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                time.sleep(2)
                continue
            try:
                self.pass_on(pipe)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                print("Music:", repr(e), flush=True)
                time.sleep(2)
            finally:
                os.close(pipe)
                with self.gate:
                    self.close()

    def pass_on(self, pipe):
        waiting, written, last, failed, retry, opened = bytearray(), 0, 0, 0, 0, 0
        while True:
            now = time.monotonic()
            if select.select([pipe], [], [], 0.2)[0]:
                data = os.read(pipe, 65536)
                if not data:
                    return time.sleep(1)  # the player stopped; its pipe will be a new one
                waiting += data
                last = now
            if self.aside:
                self.come_back()
            with self.gate:
                if self.aside or now - last > self.IDLE:
                    self.close()
                    waiting.clear()
                    if not self.aside and not self.playing():
                        self.wireless = False
                    continue
                if not self.process:
                    if now < retry or len(waiting) < START:
                        del waiting[:max(0, len(waiting) - MOST) // 4 * 4]
                        continue
                    self.wireless = self.output()[1]
                    if self.busy(self.wireless):  # the wake word lets go of the microphone first
                        retry = now + 0.3
                        del waiting[:max(0, len(waiting) - START) // 4 * 4]
                        continue
                    self.open()
                    written, opened = 0, now
                elif self.process.poll() is not None:
                    failed = 1 if now - opened > 10 else failed + 1
                    self.close()
                    retry = now + 2
                    if failed == 3:
                        print("Music: the speaker does not play", flush=True)
                        self.problem = "The speaker does not play. Check it on the Developer page, under Bluetooth."
                    continue
                if now - opened > 5:
                    failed, self.problem = 0, ""
                if len(waiting) > MOST:  # the speaker's clock is a little slower than the player's
                    keep = -written % 4
                    del waiting[keep:keep + (len(waiting) - START) // 4 * 4]
                try:
                    done = os.write(self.process.stdin.fileno(), waiting[:65536]) if waiting else 0
                    written += done
                    del waiting[:done]
                except BlockingIOError:
                    pass
                except BrokenPipeError:
                    continue  # seen by poll() next time
            if waiting:
                time.sleep(0.01)

    # ---- for the screen ----
    def step(self):
        """How far it is: missing, key, expired, starting, waiting (for a phone) or ready."""
        if not os.path.exists(PROGRAM):
            return "missing"
        for name, step in (("expired", "expired"), ("key-saved", "key")):
            if os.path.exists(os.path.join(STATE, name)) == (name == "expired"):
                return step
        return "starting" if not self.line else "ready" if self.logged_in else "waiting"

    def state(self):
        now, step = self.now, self.step()
        found = {"step": step, "active": self.active, "playing": self.playing() or self.resume, "problem": self.problem}
        item = now.get("item") if step == "ready" else None
        if not item:
            return dict(found, title="", artist="", cover="", at=0, long=0, volume=now.get("volume"))
        more, place = item.get("decorations") or {}, now.get("position") or {}
        long = int((more.get("playback") or {}).get("duration_ms") or 0)
        at = place.get("position_ms", 0) + (time.time() * 1000 - place.get("timestamp_ms", 0)) * place.get("speed", 0)
        covers = {c.get("size"): c.get("url") for c in (more.get("visual_identity") or {}).get("cover") or []}
        artists = [name_of(c.get("entity")) for c in more.get("creators") or []]
        return dict(found, title=name_of(item), artist=", ".join(filter(None, artists)) or name_of((more.get("parent") or {}).get("entity")),
                    cover=covers.get("large") or covers.get("default") or "", at=int(min(max(at, 0), long)), long=long, volume=now.get("volume"))

    def press(self, press, volume=None):
        if press == "volume":
            if isinstance(volume, bool) or not isinstance(volume, int) or not 0 <= volume <= 100:
                raise ValueError("no such volume")
            self.send("set_volume", volume=volume)
            self.now = dict(self.now, volume=volume)
        elif press == "pause" and self.resume:
            self.resume = False  # it is silent already, because SARA is listening or speaking
        else:
            self.send(PRESSES[press])

    def wish(self, talk, do, uri=None, level=None):
        """What was asked for in a talk, done when SARA has finished speaking. The talk is over with it."""
        if do not in ("play", "pause", "resume", "next", "previous", "louder", "quieter", "volume"):
            raise ValueError("no such wish")
        if do == "play" and not re.fullmatch(r"spotify:(track|album|playlist|episode):[0-9A-Za-z]{10,40}", str(uri)):
            raise ValueError("no such music")
        if do in ("louder", "quieter"):
            now = self.now.get("volume")
            now = now if isinstance(now, int) else 50
            level = min(max(now + (STEP if do == "louder" else -STEP), 0), 100)
        if do in ("louder", "quieter", "volume"):
            self.press("volume", level)  # the music comes back by itself
            return self.hold(talk, False)
        if do == "pause":
            if self.playing() or self.resume:
                self.press("pause")
            return self.hold(talk, False)
        was, self.resume = self.playing() or self.resume, False  # the old song does not come back first
        self.hold(talk, False)
        end = time.monotonic() + 8
        while self.busy() or time.monotonic() < self.held:
            if time.monotonic() > end:
                self.resume = was
                raise Refused("SARA was still busy. Ask for the music again.")
            time.sleep(0.05)
        self.aside = False
        try:
            if do == "play":
                self.send("play", wait=4, uri=uri)
            elif do == "resume":
                self.send("play")
            else:
                self.send(PRESSES[do])
                if was:
                    self.send("play")
        except Refused:
            if self.line and do == "play":
                raise Refused("Spotify can't play that now. Pick SARA in the Spotify app once, then ask again.")
            raise

    def cover(self):
        url = self.state()["cover"]
        place = urllib.parse.urlsplit(url)
        if place.scheme != "https" or not (place.hostname or "").endswith((".scdn.co", ".spotifycdn.com")):
            raise Refused("No cover.")
        with urllib.request.urlopen(url, timeout=10) as got:
            data = got.read(BIGGEST + 1)
        if len(data) > BIGGEST:
            raise Refused("No cover.")
        return base64.b64encode(data).decode()
