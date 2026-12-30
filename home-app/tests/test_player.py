"""SARA as a Spotify speaker, with a pretend Spotify player, aplay and Bluetooth. Plays nothing:
    python3 tests/test_player.py"""
import base64
import hashlib
import json
import os
import socket
import stat
import struct
import sys
import tempfile
import threading
import time

folder = tempfile.mkdtemp()
with socket.socket() as spare:
    spare.bind(("127.0.0.1", 0))
    PORT = spare.getsockname()[1]
os.environ.update(SARA_HOST_SOCKET=folder + "/host.sock", SARA_HOST_WORK=folder + "/work", SARA_WAKE_SETTING=folder + "/wake-off",
                  SARA_MUSIC_PROGRAM=folder + "/soloist", SARA_MUSIC_STATE=folder, SARA_MUSIC_PIPE=folder + "/sound",
                  SARA_MUSIC_PORT=str(PORT), PATH=folder + ":" + os.environ["PATH"])
for name, script in {
        "aplay": 'echo "$3" >> {0}/log\ncase "$3" in *bluealsa*) [ -e {0}/deaf ] && exit 1;; esac\nexec cat >> {0}/heard\n',
        "arecord": "exit 1\n", "bluetoothctl": "exit 0\n"}.items():
    with open(folder + "/" + name, "w") as f:
        f.write("#!/bin/sh\n" + script.format(folder))
    os.chmod(f.name, stat.S_IRWXU)
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../host")
import sara_host as host  # noqa: E402

MAC = "AA:BB:CC:DD:EE:FF"
connected = [{"mac": MAC, "connected": True, "audio": True}]
host.bluetooth_devices = lambda paired_only=False: connected
music, asked = host.music, []
assert music.state()["step"] == "missing"
open(folder + "/soloist", "w").close()
assert music.state()["step"] == "key"
open(folder + "/key-saved", "w").close()
assert music.state()["step"] == "starting"
open(folder + "/expired", "w").close()
assert music.state()["step"] == "expired"
os.unlink(folder + "/expired")
os.mkfifo(folder + "/sound")


def until(check, seconds=8):
    end = time.time() + seconds
    while not check():
        assert time.time() < end, (music.state(), asked, vars(music))
        time.sleep(0.01)


def track(title, cover="https://i.scdn.co/image/abc"):
    return {"uri": "spotify:track:1", "decorations": {
        "identity": {"name": title}, "visual_identity": {"cover": [{"url": cover, "size": "large"}]},
        "creators": [{"entity": {"decorations": {"identity": {"name": n}}}} for n in ("A. R. Rahman", "Javed Ali")],
        "playback": {"duration_ms": 200000}}}


class Pretend:
    """Spotify's player as its documentation describes it."""

    def __init__(self):
        self.server = socket.create_server(("127.0.0.1", PORT))
        self.line, self.status, self.refuse = None, "paused", False
        threading.Thread(target=self.serve, daemon=True).start()

    def tell(self, **said):
        data = json.dumps(said).encode()
        head = bytes([129, len(data)]) if len(data) < 126 else bytes([129, 126]) + struct.pack("!H", len(data))
        self.line.sendall(head + data)

    def serve(self):
        self.line = self.server.accept()[0]
        f = self.line.makefile("rb")
        key = [line.split(b": ")[1].strip() for line in iter(f.readline, b"\r\n") if line.startswith(b"Sec-WebSocket-Key")][0]
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        self.line.sendall(b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        self.tell(type="auth_state", logged_in=False, is_active=False)
        while True:
            head = f.read(2)
            if len(head) < 2:
                return
            assert head[1] & 128, "a client must mask what it sends"
            mask, data = f.read(4), f.read(head[1] & 127)
            said = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
            asked.append(said["command"])
            if self.refuse:
                self.tell(type="error", message="no")
                continue
            self.tell(type="command_result", command=said["command"])
            if said["command"] in ("play", "pause"):
                self.play(said["command"] == "play")

    def play(self, on):
        self.status = "playing" if on else "paused"
        self.tell(type="playback_changed", status=self.status)


spotify = Pretend()
total = [0]


def source():
    """Sound at the real speed while a song plays, as the sound server sends it. Each frame has its own number."""
    pipe = os.open(folder + "/sound", os.O_RDWR | os.O_NONBLOCK)
    began, sent = time.monotonic(), 0
    while True:
        time.sleep(0.02)
        due = int((time.monotonic() - began) * 44100)
        if spotify.status == "playing":
            try:
                os.write(pipe, b"".join(struct.pack("<hh", n % 30000, -(n % 30000)) for n in range(sent, due)))
            except BlockingIOError:
                pass
        sent = due


threading.Thread(target=source, daemon=True).start()
music.start()
until(lambda: music.state()["step"] == "waiting")
now = int(time.time() * 1000)
spotify.tell(type="playback_state", status="paused", item=track("Kun Faya Kun"), is_active=True, volume=40,
             position={"position_ms": 5000, "timestamp_ms": now - 60000, "speed": 0})
until(lambda: music.state()["title"])
state = music.state()
assert (state["step"], state["artist"], state["at"], state["long"], state["volume"], state["playing"]) == (
    "ready", "A. R. Rahman, Javed Ali", 5000, 200000, 40, False), state
spotify.tell(type="position_sync", position={"position_ms": 5000, "timestamp_ms": now - 60000, "speed": 1})
until(lambda: 64000 < music.state()["at"] < 70000)


def heard():
    try:
        with open(folder + "/heard", "rb") as f:
            return f.read()
    except FileNotFoundError:
        return b""


def outputs():
    with open(folder + "/log") as f:
        return ["bluetooth" if "bluealsa" in line else "wired" for line in f]


# a song goes to the Bluetooth speaker, whole and in order
host.music_press("play")
until(lambda: len(heard()) > 44100 * 4)
assert outputs() == ["bluetooth"] and music.needs_speaker() and music.playing()
data = heard()
frames = struct.unpack("<%dh" % (len(data) // 4 * 2), data[:len(data) // 4 * 4])
left = frames[::2]
assert all(a == -b for a, b in zip(left, frames[1::2])), "left and right are mixed up"
assert sum((b - a) % 30000 != 1 for a, b in zip(left, left[1:])) == 0, "something is missing"

# Talk: silent at once, the microphone is free, and afterwards the music goes on by itself
music.AFTER.update(voice=0.6, speech=0.4, test=0.3)
asked.clear()
began = time.monotonic()
assert host.wake.give_way("voice")
assert time.monotonic() - began < 0.5 and music.process is None
until(lambda: asked == ["pause"])
size = len(heard())
time.sleep(1)
assert len(heard()) == size and asked == ["pause"] and music.state()["playing"], "it stays silent while SARA is busy"
host.sound_lock.release()
time.sleep(0.2)
assert host.wake.give_way("speech")  # the answer: still one pause
host.sound_lock.release()
until(lambda: asked == ["pause", "play"] and len(heard()) > size)

# paused on the screen while SARA speaks: it stays paused
assert host.wake.give_way("speech")
until(lambda: spotify.status == "paused")
host.music_press("pause")
host.sound_lock.release()
asked.clear()
time.sleep(1)
assert asked == [] and not music.state()["playing"]
until(lambda: not music.needs_speaker())  # and "Hey Sara" may listen again

# no Bluetooth speaker: the 3.5 mm socket, next to "Hey Sara" on a USB microphone
connected.clear()
os.unlink(folder + "/log")
host.wake.holding = host.sound_lock.acquire()
size = len(heard())
host.music_press("play")
until(lambda: len(heard()) > size)
assert outputs() == ["wired"] and not music.needs_speaker()
host.wake.holding = False
host.sound_lock.release()
host.music_press("pause")
until(lambda: music.process is None)

# on Bluetooth it waits until the wake word has let go of the speaker's microphone
connected.append({"mac": MAC, "connected": True, "audio": True})
os.unlink(folder + "/log")
host.wake.holding = host.wake.wireless = host.sound_lock.acquire()
host.music_press("play")
until(music.needs_speaker)
time.sleep(0.5)
assert not os.path.exists(folder + "/log")
host.wake.holding = host.wake.wireless = False
host.sound_lock.release()
until(lambda: os.path.exists(folder + "/log"))
assert outputs() == ["bluetooth"]

# a speaker that does not play is said on the screen, and tried again
host.music_press("pause")
until(lambda: music.process is None)
open(folder + "/deaf", "w").close()
host.music_press("play")
until(lambda: "does not play" in music.state()["problem"], 12)
os.unlink(folder + "/deaf")
size = len(heard())
until(lambda: len(heard()) > size)
until(lambda: not music.state()["problem"], 8)

# presses that make no sense, a refusal, and covers from Spotify only
host.music_press("volume", 55)
assert music.state()["volume"] == 55 and asked[-1] == "set_volume"
for press, volume in (("reboot", None), ("volume", 101), ("volume", "50"), ("volume", True)):
    try:
        host.music_press(press, volume)
        raise SystemExit("accepted: {} {}".format(press, volume))
    except (ValueError, KeyError):
        pass
spotify.refuse = True
try:
    host.music_press("next")
    raise SystemExit("a refusal was not told")
except host.player.Refused as e:
    assert "Play something" in str(e)
for url in ("https://example.com/x", "http://i.scdn.co/x", "file:///etc/passwd", "https://evilscdn.co/x", ""):
    spotify.tell(type="track_changed", item=track("Other", url))
    until(lambda: music.state()["cover"] == url)
    try:
        host.music_cover()
        raise SystemExit("fetched " + url)
    except host.player.Refused:
        pass

# the player stops: said, and the sound is let go
spotify.status = "paused"
spotify.line.shutdown(socket.SHUT_RDWR)
until(lambda: music.state()["step"] == "starting" and music.process is None)
assert music.state()["title"] == "" and not music.needs_speaker()
print("Spotify speaker: all checks passed")
