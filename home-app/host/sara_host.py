#!/usr/bin/env python3
"""Runs on the Pi itself, outside Docker, as root. It does the few things the screen app
can't do from its container: join Wi-Fi, connect a Bluetooth speaker and test its sound.

One JSON object comes in per connection, and one goes back. Only the fixed list in ACTIONS
can be run. The socket belongs to root, so only the screen app's container can use it.
"""
import array
import base64
import calendar
import collections
import hashlib
import io
import json
import math
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import player  # noqa: E402

SOCKET = os.environ.get("SARA_HOST_SOCKET", "/run/sara/host.sock")
WORK = os.environ.get("SARA_HOST_WORK", "/run/sara-sound")
RECORDING, TONE = WORK + "/recording.wav", WORK + "/tone.wav"
MAC = re.compile(r"([0-9A-F]{2}:){5}[0-9A-F]{2}")
RECORD_SECONDS, WARM_UP = 5, 2  # the microphone sends silence for its first two seconds
MIC_SETTING = os.environ.get("SARA_MIC_SETTING", "/var/lib/sara/mic-8k")  # exists = a Bluetooth microphone at 8 kHz (mic-rate.sh)
MIC_RATE = 8000 if os.path.exists(MIC_SETTING) else 16000
WAKE = [sys.executable, "-I", os.environ.get("SARA_WAKE", "/opt/sara/wake.py")]
WAKE_FILES = os.environ.get("SARA_WAKE_DIR", "/opt/sara/wake")
WAKE_SETTING = os.environ.get("SARA_WAKE_SETTING", "/var/lib/sara/wake-off")  # exists = switched off
TALK_SECONDS, QUIET_SECONDS, NO_SPEECH_SECONDS = 15, 1.3, 8
FROM_PAUSE = 17  # tenths of a second from a pause to the end of "हे सारा"
SPEECH_SETTING = os.path.join(os.path.dirname(WAKE_SETTING), "speech-off")  # exists = answers are not read out
LOOK_SETTING = os.path.join(os.path.dirname(WAKE_SETTING), "look")  # the wallpaper that was chosen
SPEAKER_SETTING = os.path.join(os.path.dirname(WAKE_SETTING), "speaker")  # the address of the speaker used last
wifi_lock, sound_lock, bluetooth_lock = threading.Lock(), threading.Lock(), threading.Lock()


class Problem(Exception):
    """A message the person at the screen can act on."""


def run(*command, timeout=20):
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                              stdin=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C.UTF-8"))
    except subprocess.TimeoutExpired:
        return 1, "timed out"
    except FileNotFoundError:
        raise Problem("{} is not installed. Run update.sh on the Pi.".format(command[0]))
    text = done.stdout.decode("utf-8", "replace")
    return done.returncode, re.sub(r"\x1b\[[0-9;]*[A-Za-z]|[\x01\x02]", "", text)


# ---- Wi-Fi ----
def fields(line):
    """Splits nmcli's short output, where \\: is a colon inside a value."""
    return [re.sub(r"\\(.)", r"\1", part) for part in re.split(r"(?<!\\):", line)]


def wifi_profiles():
    """(uuid, network name, is it in use) for every saved Wi-Fi."""
    found = []
    for line in run("nmcli", "-t", "-f", "UUID,TYPE,ACTIVE", "con", "show")[1].splitlines():
        uuid, kind, active = (fields(line) + ["", "", ""])[:3]
        if kind == "802-11-wireless":
            name = run("nmcli", "-g", "802-11-wireless.ssid", "con", "show", uuid)[1].strip("\n")
            found.append((uuid, re.sub(r"\\(.)", r"\1", name), active == "yes"))
    return found


def wifi_state():
    current = next((name for _, name, active in wifi_profiles() if active), "")
    address = run("nmcli", "-g", "IP4.ADDRESS", "dev", "show", "wlan0")[1].strip().split("/")[0]
    return {"network": current, "address": address}


def wifi_list():
    networks = {}
    for line in run("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "ifname", "wlan0",
                    "--rescan", "yes", timeout=30)[1].splitlines():
        parts = fields(line)
        if len(parts) == 3 and parts[0] and parts[1].isdigit():
            if int(parts[1]) > networks.get(parts[0], {"signal": -1})["signal"]:
                networks[parts[0]] = {"name": parts[0], "signal": int(parts[1]), "locked": parts[2] not in ("", "--")}
    return dict(wifi_state(), networks=sorted(networks.values(), key=lambda n: -n["signal"]))


def wifi_join(name, password):
    """Joins a network. If that fails, the old connection comes back and nothing is changed."""
    if not isinstance(name, str) or not 1 <= len(name.encode()) <= 32:
        raise Problem("That Wi-Fi name can't be used.")
    if password and not (8 <= len(password) <= 63 and password.isascii() and password.isprintable()):
        raise Problem("A Wi-Fi password has 8 to 63 characters.")
    if not wifi_lock.acquire(blocking=False):
        raise Problem("Already joining a network. Please wait.")
    try:
        saved = wifi_profiles()
        before = next((uuid for uuid, _, active in saved if active), None)
        same = [uuid for uuid, other, _ in saved if other == name]
        fresh = "sara-new"
        run("nmcli", "con", "delete", "id", fresh)
        if same:  # keep its fixed address and DNS servers
            code, text = run("nmcli", "con", "clone", before if before in same else same[0], fresh)
        else:
            code, text = run("nmcli", "con", "add", "type", "wifi", "ifname", "wlan0", "con-name", fresh,
                             "ssid", name)
        if code == 0 and password:
            # The usual scrambled form of the password, so the real one is never stored on the Pi.
            key = hashlib.pbkdf2_hmac("sha1", password.encode(), name.encode(), 4096, 32).hex()
            code, text = run("nmcli", "con", "mod", "id", fresh, "wifi-sec.key-mgmt", "wpa-psk",
                             "wifi-sec.psk", key)
        if code == 0:
            code, text = run("nmcli", "-w", "45", "con", "up", "id", fresh, timeout=60)
        if code != 0:
            run("nmcli", "con", "delete", "id", fresh)
            if before:
                run("nmcli", "-w", "30", "con", "up", "uuid", before, timeout=45)
            print("Wi-Fi join failed:", text.strip().splitlines()[-1:], flush=True)
            raise Problem("Could not join. Check the password. SARA kept the old Wi-Fi settings.")
        for uuid in same:
            run("nmcli", "con", "delete", "uuid", uuid)
        run("nmcli", "con", "mod", "id", fresh, "connection.id", name)
        return wifi_state()
    finally:
        wifi_lock.release()


# ---- Bluetooth ----
def bluetooth(*command, timeout=20):
    return run("bluetoothctl", *command, timeout=timeout)


def bluetooth_on():
    if "Powered: yes" in bluetooth("show")[1]:
        return
    run("rfkill", "unblock", "bluetooth")
    for _ in range(5):
        if "succeeded" in bluetooth("power", "on")[1]:
            return
        time.sleep(1)
    raise Problem("The Pi's Bluetooth did not start.")


def device(mac):
    text = bluetooth("info", mac)[1]

    def value(key):
        found = re.search(r"^\s*" + key + r": (.*)$", text, re.M)
        return found.group(1).strip() if found else ""
    found = [u for u in ("0000110b", "0000111e", "00001108") if u in text]  # speaker, hands-free, headset
    return {"mac": mac, "name": value("Alias") or value("Name"), "known": value("Paired") == "yes",
            "connected": value("Connected") == "yes", "seen": bool(text) and "not available" not in text,
            "audio": value("Icon").startswith("audio") or bool(found), "mic": len(found) > ("0000110b" in found)}


def bluetooth_devices(paired_only=False):
    text = bluetooth("devices", *(["Paired"] if paired_only else []))[1]
    found = [device(mac) for mac in dict.fromkeys(re.findall(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2})", text, re.M))]
    useful = [d for d in found if d["known"] or d["audio"]]  # not the TVs and sensors next door
    return sorted(useful, key=lambda d: (not d["connected"], not d["known"], d["name"].lower()))


def bluetooth_state():
    return {"devices": bluetooth_devices(paired_only=True)}


def bluetooth_find():
    with bluetooth_lock:  # a search and a connection get in each other's way
        bluetooth_on()
        bluetooth("--timeout", "12", "scan", "on", timeout=20)
    return {"devices": bluetooth_devices()}


def checked(mac):
    if not isinstance(mac, str) or not MAC.fullmatch(mac):
        raise Problem("That is not a Bluetooth device.")
    return mac


def bluetooth_connect(mac):
    checked(mac)
    with bluetooth_lock:  # not while the keeper is trying too
        return connect(mac)


def connect(mac):
    bluetooth_on()
    if not device(mac)["known"]:
        bluetooth("pairable", "on")  # without this the pairing is dropped a moment later
        # A new device is forgotten about 30 s after a search, so look for it again first.
        search = subprocess.Popen(["bluetoothctl", "--timeout", "60", "scan", "on"], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(20):
                if device(mac)["seen"]:
                    break
                time.sleep(1)
        finally:
            search.terminate()  # pairing fails while a search is running
            search.wait()
        time.sleep(1)
        text = bluetooth("--agent", "NoInputNoOutput", "--timeout", "30", "pair", mac, timeout=40)[1]
        time.sleep(2)
        if not device(mac)["known"]:
            print("Pairing failed:", re.findall(r"Failed to pair.*|not available", text) or "no answer", flush=True)
            raise Problem("Pairing failed. Put the speaker in pairing mode and try again.")
    bluetooth("trust", mac)  # lets it reconnect by itself
    for _ in range(3):  # the first call often goes unanswered; each one takes about 5 seconds
        text = reach(mac)
        if not text:
            time.sleep(2)  # its sound channels open just after it connects
            remember(mac)
            wake.nudge.set()
            return bluetooth_state()
        time.sleep(1)
    print("Connecting failed:", text.strip().splitlines()[-1:], flush=True)
    raise Problem("The speaker didn't answer. Turn it on, disconnect it from your phone, then try again.")


def reach(mac):
    """One try. Returns nothing when it is connected, or else what went wrong."""
    text = bluetooth("--timeout", "15", "connect", mac, timeout=20)[1]
    for _ in range(4 if "successful" in text else 1):
        if device(mac)["connected"]:
            return ""
        time.sleep(0.5)
    return text or "no answer"


def remember(mac):
    if mac != remembered():
        with open(SPEAKER_SETTING, "w") as f:
            f.write(mac)


def remembered():
    try:
        with open(SPEAKER_SETTING) as f:
            mac = f.read().strip()
        return mac if MAC.fullmatch(mac) else None
    except OSError:
        return None


class Keeper(threading.Thread):
    """Connects the speaker used last again when it drops, or when the Pi or the speaker was off."""
    CHECK, SLOWEST = 8, 60  # seconds: between checks, and between tries when the speaker stays away

    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.lost, self.pause = None, 0

    def run(self):
        while True:
            try:
                wait = self.look()
            except (Problem, OSError, subprocess.SubprocessError) as e:
                print("Speaker check:", repr(e), flush=True)
                wait = self.SLOWEST
            time.sleep(wait)

    def look(self):
        """Returns how long to wait before looking again."""
        if not bluetooth_lock.acquire(blocking=False):
            return self.CHECK  # someone is connecting a speaker on the screen
        try:
            mac = remembered()
            if mac and device(mac)["connected"]:
                self.back(mac)
                return self.CHECK
            other = next((d["mac"] for d in bluetooth_devices(paired_only=True) if d["connected"] and d["audio"]), None)
            if other:
                remember(other)
                self.back(other)
                return self.CHECK
            if not mac:
                return self.CHECK
            if self.lost is None:
                self.lost, self.pause = time.monotonic(), self.CHECK / 4
                print("Speaker lost. Connecting it again.", flush=True)
            bluetooth_on()
            if not reach(mac):
                self.back(mac)
                return self.CHECK
            self.pause = min(self.SLOWEST, self.pause * 2)
            return self.pause
        finally:
            bluetooth_lock.release()

    def back(self, _mac):
        if self.lost is not None:
            print("Speaker back after {:.0f} s".format(time.monotonic() - self.lost), flush=True)
            self.lost = None
            wake.nudge.set()  # its microphone is back too


def bluetooth_forget(mac):
    if checked(mac) == remembered():
        os.unlink(SPEAKER_SETTING)  # or the keeper would go on looking for it
    bluetooth("remove", mac)
    return bluetooth_state()


# ---- sound ----
def speaker():
    found = next((d for d in bluetooth_devices(paired_only=True) if d["connected"]), None)
    if not found:
        raise Problem("Connect a Bluetooth speaker first.")
    return found["mac"]


def pcm(mac, profile):
    return "bluealsa:DEV={},PROFILE={}".format(mac, profile)


def take_sound(message, reason="test"):
    """Gets the speaker and microphone, first from SARA's voice, the music or the wake word if one has them."""
    speech_stop()
    if not wake.give_way(reason):
        raise Problem(message)


def sound(work):
    take_sound("A sound test is already running.")
    try:
        os.makedirs(WORK, mode=0o700, exist_ok=True)
        return work(speaker())
    finally:
        sound_lock.release()


def play(mac, path):
    # Good quality first; the call channel is the fallback for speakers that only offer that.
    for profile in ("a2dp", "sco"):
        code, text = run("aplay", "-q", "-D", pcm(mac, profile), path, timeout=25)
        if code == 0:
            return {"played": True}
    print("Playing failed:", text.strip().splitlines()[-1:], flush=True)
    raise Problem("The speaker did not play. Disconnect it from your phone, then connect it again here.")


def boost(path):
    """Drops the silent start and makes a quiet voice loud enough to check."""
    with wave.open(path) as recording:
        samples = array.array("h", recording.readframes(recording.getnframes()))[MIC_RATE * WARM_UP:]
    write_wav(path, louder(samples), MIC_RATE)
    return round(max(map(abs, samples), default=0) * 100 / 32768)


def louder(samples):
    peak = max(map(abs, samples), default=0)
    gain = min(8, 20000 / peak) if peak else 1
    return array.array("h", (int(s * gain) for s in samples)) if gain > 1 else samples


def write_wav(target, samples, rate):
    with wave.open(target, "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(rate)
        out.writeframes(samples.tobytes())


def make_tone():
    rate, samples = 44100, array.array("h")
    for pitch in (523, 659, 784):
        n = int(rate * 0.45)
        samples.extend(int(9000 * math.sin(2 * math.pi * pitch * i / rate) * min(1, i / 800, (n - i) / 800))
                       for i in range(n))
    with wave.open(TONE, "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(rate)
        out.writeframes(samples.tobytes())


def sound_tone():
    def work(mac):
        if not os.path.exists(TONE):
            make_tone()
        return play(mac, TONE)
    return sound(work)


def sound_wired():
    """Three notes on the Pi's 3.5 mm socket. No Bluetooth needed."""
    os.makedirs(WORK, mode=0o700, exist_ok=True)
    if not os.path.exists(TONE):
        make_tone()
    code, text = run("aplay", "-q", "-D", "plughw:CARD=Headphones", TONE, timeout=25)
    if code != 0:
        print("Wired sound failed:", text.strip().splitlines()[-1:], flush=True)
        raise Problem("The 3.5 mm socket did not play.")
    return {"played": True}


def sound_record():
    def work(mac):
        wide_enough(mac)
        code, text = run("arecord", "-q", "-D", pcm(mac, "sco"), "-f", "S16_LE", "-r", str(MIC_RATE), "-c", "1",
                         "-t", "wav", "-d", str(RECORD_SECONDS + WARM_UP), RECORDING, timeout=20)
        if code != 0:
            print("Recording failed:", text.strip().splitlines()[-1:], flush=True)
            raise Problem("No microphone found on this speaker, or it is busy with a phone.")
        with wave.open(RECORDING) as recording:
            if recording.getnframes() < MIC_RATE * (WARM_UP + 1):
                raise Problem("The microphone stopped early. Connect the speaker again.")
        return {"level": boost(RECORDING)}
    return sound(work)


def sound_replay():
    def work(mac):
        if not os.path.exists(RECORDING):
            raise Problem("Record something first.")
        return play(mac, RECORDING)
    return sound(work)


# ---- SARA's voice: plays an answer that the backend has spoken ----
class Speech:
    def __init__(self):
        self.stop, self.done, self.process = threading.Event(), threading.Event(), None

    def play(self, sound):
        """Plays a WAV on the Bluetooth speaker, or else on the 3.5 mm socket. True unless it was stopped."""
        outputs = ["plughw:CARD=Headphones"]
        try:
            mac = speaker()
            outputs = ['plug:SLAVE="{}"'.format(pcm(mac, profile)) for profile in ("a2dp", "sco")] + outputs
        except Problem:
            pass
        for output in outputs:
            if self.stop.is_set():
                return False
            self.process = subprocess.Popen(["aplay", "-q", "-D", output], stdin=subprocess.PIPE,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if self.stop.is_set():
                self.process.kill()
            try:
                self.process.communicate(sound, timeout=90)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
                raise Problem("The speaker did not finish.")
            if self.stop.is_set():
                return False
            if self.process.returncode == 0:
                return True
        raise Problem("The speaker did not play. Check it on the Developer page, under Bluetooth.")


speech, speech_lock = None, threading.Lock()


def speech_play(audio):
    """audio: a WAV file in base64. Answers when it has been played, or was stopped."""
    global speech
    sound = base64.b64decode(audio, validate=True)
    if sound[:4] != b"RIFF":
        raise ValueError("not a WAV")
    mine = Speech()
    with speech_lock:
        speech_stop()  # the newest answer wins
        speech = mine
    try:
        if not wake.give_way("speech"):
            raise Problem("The speaker is busy.")
        try:
            return {"played": mine.play(sound)}
        finally:
            sound_lock.release()
    finally:
        mine.done.set()


def speech_stop():
    now = speech
    if now and not now.done.is_set():
        now.stop.set()
        if now.process:
            now.process.kill()
        now.done.wait(10)
    return {"stopped": True}


def speech_set(on):
    if on is True:
        if os.path.exists(SPEECH_SETTING):
            os.unlink(SPEECH_SETTING)
    else:
        open(SPEECH_SETTING, "w").close()
        speech_stop()
    return {"speech_on": on is True}


# ---- Talk: record one spoken command, held in memory only ----
def microphone():
    """(ALSA device, sample rate, is it Bluetooth). A USB microphone is clearer, so it wins."""
    for card in re.findall(r"^card \d+: (\w+) \[", run("arecord", "-l")[1], re.M):
        return "plughw:CARD=" + card, 16000, False
    try:
        mac = speaker()
    except Problem:
        raise Problem("No microphone. Connect the Bluetooth speaker or a USB microphone.")
    wide_enough(mac)
    return pcm(mac, "sco"), MIC_RATE, True


def wide_enough(mac):
    """A speaker whose microphone only does 8 kHz would fail with no reason given."""
    until = time.monotonic() + 4  # just after connecting it says 8 kHz, until the two have agreed on 16
    while True:
        try:
            paths = [p for p in run("bluealsa-cli", "list-pcms")[1].split() if mac.replace(":", "_") in p and re.search(r"/h[fs]pag/source$", p)]
            rate = re.search(r"Sampling: (\d+)", run("bluealsa-cli", "info", paths[0])[1]) if paths else None
        except (Problem, OSError, subprocess.SubprocessError):
            return  # not known: recording will show it
        if not rate or int(rate.group(1)) >= MIC_RATE:
            return
        if time.monotonic() > until:
            raise Problem("This speaker's microphone is only 8 kHz. SARA needs 16 kHz: connect a USB microphone.")
        time.sleep(0.5)


def open_microphone(device, rate):
    return subprocess.Popen(
        ["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def loudness(samples):
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class Recorder:
    """Listens until the person stops speaking."""

    def __init__(self, called=None):
        """called: (open microphone, rate, wireless, sound so far, room loudness) from the wake word."""
        self.samples, self.heard, self.problem = array.array("h"), 0, None
        self.ready, self.done, self.stopped = threading.Event(), threading.Event(), False
        # For the picture on the screen: how loud each twentieth of a second was, 0 to 1, the newest last.
        self.floor, self.hush, self.levels, self.peak = None, None, collections.deque(maxlen=40), 0
        if called:
            self.process, self.rate, self.wireless, self.samples, self.floor = called
            self.ready.set()
        else:
            device, self.rate, self.wireless = microphone()
            self.process = open_microphone(device, self.rate)
        # Ends a recording even if the microphone goes silent and sends nothing at all.
        self.limit = threading.Timer(TALK_SECONDS + 8, self.process.kill)
        self.limit.start()
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        try:
            size, warming, elapsed, quiet = self.rate // 10, self.floor is None, 0, 0
            # loudness of the last two seconds
            recent = collections.deque([] if self.floor is None else [self.floor], maxlen=20)
            # The first two seconds after the microphone opens. They are judged again with each new part,
            # because an answer given at once is louder only than the quiet that comes after it.
            early = [] if warming else None
            while not self.stopped:
                data = self.process.stdout.read(size * 2)
                if len(data) < size * 2:
                    if not self.stopped:
                        self.problem = "The microphone stopped. Connect it again."
                    break
                part = array.array("h", data)
                halves = [loudness(half) for half in (part[:size // 2], part[size // 2:])]
                level = math.sqrt(sum(half * half for half in halves) / 2)
                elapsed += 0.1
                floor = min(recent, default=level)
                recent.append(level)
                if warming:
                    # A Bluetooth microphone sends near silence for about two seconds first.
                    opened = elapsed >= 1.5 and level > max(20, 3 * floor)
                    if elapsed < 0.3 or (self.wireless and not opened and elapsed < 3.5):
                        continue
                    warming, elapsed = False, 0
                    recent.clear()
                    self.ready.set()
                self.show(halves)
                self.samples.extend(part)
                if early is not None:
                    early.append(level)
                    loud = [n for n, one in enumerate(early) if one > max(40, 2.5 * min(early))]
                    self.heard, quiet = len(loud), (len(early) - 1 - max(loud, default=-1)) / 10
                    if len(early) == recent.maxlen:
                        early = None
                elif level > max(40, 2.5 * floor):
                    self.heard, quiet = self.heard + 1, 0
                else:
                    quiet += 0.1
                if self.heard >= 3 and quiet >= QUIET_SECONDS or elapsed >= TALK_SECONDS or (
                        self.heard < 3 and elapsed >= NO_SPEECH_SECONDS):
                    break
        finally:
            print("Recorded {:.1f} s, {:.1f} s of it speech{}".format(  # never what was said
                len(self.samples) / self.rate, self.heard / 10, ": stopped by the screen" if self.stopped
                else ": " + self.problem if self.problem else ""), flush=True)
            self.limit.cancel()
            self.process.kill()
            self.process.wait()
            self.process.stdout.close()
            sound_lock.release()
            self.done.set()
            self.ready.set()


    def show(self, halves):
        """Notes the loudness over the room's own noise: 0.3 is just enough to count as speech, 1 is a loud voice."""
        for level in halves:
            # The room's noise: down at once, up slowly, so that a long sentence does not become "the room".
            self.hush = min(level, self.hush * 1.01) if self.hush else min(level, self.floor or level)
            loud = min(1, max(0, math.log(max(level, 1) / max(self.hush, 16)) / 3))
            self.levels.append(round(loud, 2))
            self.peak = max(self.peak, loud)


talk = None  # the newest Recorder


def voice_start():
    """Returns once the microphone is really listening."""
    global talk
    take_sound("The microphone is busy. Try again in a moment.", "voice")
    try:
        talk = None
        talk = recorder = Recorder()  # it gives the lock back when it ends
    finally:
        if talk is None:
            sound_lock.release()
    recorder.ready.wait(10)
    if recorder.problem or not recorder.ready.is_set():
        recorder.process.kill()
        raise Problem(recorder.problem or "The microphone did not start.")
    return {"listening": True}


def voice_finish():
    """Waits for the person to stop speaking, then returns the sound as a WAV file."""
    recorder = talk
    if not recorder:
        raise Problem("Nothing was recorded.")
    recorder.done.wait(TALK_SECONDS + 10)
    if recorder.problem:
        raise Problem(recorder.problem)
    if recorder.heard < 3 and not recorder.stopped or len(recorder.samples) < recorder.rate // 2:
        raise Problem("I didn't hear anything. Try again, closer to the microphone.")
    out = io.BytesIO()
    write_wav(out, louder(recorder.samples), recorder.rate)
    recorder.samples = array.array("h")
    return {"audio": base64.b64encode(out.getvalue()).decode()}


def voice_level():
    """How loud SARA hears the person: now, over the last two seconds, and at most since she began to listen."""
    recorder = talk
    if not recorder or recorder.done.is_set():
        return {"level": 0, "levels": [], "peak": 0}
    levels = list(recorder.levels)
    return {"level": max(levels[-2:], default=0), "levels": levels, "peak": round(recorder.peak, 2)}


def voice_stop():
    if talk:
        talk.stopped = True
        music.after = music.AFTER["test"]  # no answer will come, so the music need not wait for one
    return {"stopped": True}


# ---- the wake word: "Hey Sara" ----
class Wake(threading.Thread):
    """Keeps the microphone open and passes it to a Recorder when someone says "Hey Sara".

    The sound goes only to wake.py on this Pi, and only while the room is not quiet. When Talk or
    a sound test needs the microphone, this lets go of it and comes back afterwards.
    """

    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.on = not os.path.exists(WAKE_SETTING)
        self.calls, self.state, self.message = 0, "off", ""
        self.change = threading.Condition()
        self.waiting = 0  # how many others want the microphone now
        self.holding = self.wireless = False
        self.process = self.detector = None
        self.heard, self.maybe, self.ready = threading.Event(), threading.Event(), threading.Event()
        self.peak = 0  # how loud the microphone has been lately
        self.nudge, self.failed = threading.Event(), 0  # nudge: a speaker came back, so don't wait any longer

    def tell(self, state, message="", call=False):
        with self.change:
            if call or (state, message) != (self.state, self.message):
                self.state, self.message, self.calls = state, message, self.calls + call
                self.change.notify_all()

    def report(self):
        return {"on": self.on, "calls": self.calls, "state": self.state, "message": self.message,
                "speech_on": not os.path.exists(SPEECH_SETTING)}

    def let_go(self):
        process = self.process
        if process:
            process.kill()  # ends a read that is waiting for sound

    def give_way(self, reason):
        """Takes sound_lock for someone else. False if a person is already using the sound."""
        self.waiting += 1
        try:
            music.step_aside(reason)
            deadline = time.monotonic() + 8
            while not sound_lock.acquire(timeout=0.05):
                if not self.holding or time.monotonic() > deadline:
                    return False
                self.let_go()
            return True
        finally:
            self.waiting -= 1

    def run(self):
        while True:
            pause = 0
            try:
                if not self.on:
                    self.stop_detector()
                    self.tell("off")
                    pause = 0.5
                elif self.waiting:
                    pause = 0.1
                elif music.needs_speaker() and microphone()[2]:
                    self.tell("music")  # a Bluetooth speaker can't play music and listen at once
                    pause = 0.5
                elif self.start_detector():
                    pause = self.turn()
            except Problem as e:
                if str(e) != self.message:
                    print("Wake word:", e, flush=True)
                self.failed += 1
                if self.failed > 2:  # a short break in the sound is put right before anyone needs to know
                    self.tell("problem", str(e))
                pause = 1 if self.failed < 3 else 5
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                print("Wake word:", repr(e), flush=True)
                self.tell("problem", "The wake word stopped. Trying again.")
                pause = 10
            end = time.monotonic() + pause
            while time.monotonic() < end and (self.on or pause < 1) and not self.nudge.is_set():
                time.sleep(0.1)
            self.nudge.clear()

    def turn(self):
        """One stretch of listening. Returns how long to wait before the next one."""
        self.holding = True  # said first, so nobody takes this for a person using the sound
        if not sound_lock.acquire(blocking=False):
            self.holding = False
            return 0.2
        passed_on = False
        try:
            passed_on = self.listen()
        finally:
            self.holding, self.process = False, None
            if not passed_on:
                sound_lock.release()
        return 0.2

    def start_detector(self):
        if self.detector and self.detector.poll() is None:
            return True
        if not os.path.exists(WAKE_FILES + "/version"):
            raise Problem("The wake word is not installed. Run update.sh on the Pi.")
        self.tell("starting")
        self.ready.clear()
        rights = {"user": 65534, "group": 65534, "extra_groups": []} if os.geteuid() == 0 else {}
        self.detector = subprocess.Popen(["nice", "-n", "5"] + WAKE, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=0, cwd="/", **rights)
        os.set_blocking(self.detector.stdin.fileno(), False)
        threading.Thread(target=self.hear, args=(self.detector,), daemon=True).start()
        for _ in range(900):  # it takes about 13 seconds to load on a Pi 3
            if self.ready.wait(0.1):
                return True
            if self.detector.poll() is not None or not self.on:
                break
        self.stop_detector()
        if not self.on:
            return False
        raise Problem("The wake word did not start. Trying again.")

    def stop_detector(self):
        if self.detector:
            self.detector.kill()
            self.detector.wait()
            self.detector.stdin.close()
            self.detector = None

    def hear(self, detector):
        with detector.stdout:
            for line in detector.stdout:
                {b"ready": self.ready, b"maybe": self.maybe}.get(line.strip(), self.heard).set()

    def feed(self, part, rate):
        self.peak = max(max(map(abs, part)), self.peak * 0.97, 1)  # falls by half in two seconds
        gain = min(8, 8000 / self.peak)
        if gain > 1:  # a quiet microphone; the detector misses quiet voices
            part = array.array("h", (int(s * gain) for s in part))
        if rate == 8000:  # Bluetooth: fill in the samples between
            wide = array.array("h", bytes(len(part) * 4))
            wide[::2] = part
            wide[1::2] = array.array("h", ((a + b) // 2 for a, b in zip(part, part[1:] + part[-1:])))
            part = wide
        try:
            os.write(self.detector.stdin.fileno(), part.tobytes())  # 3200 bytes: all of it or none
        except BlockingIOError:
            pass  # the Pi is too busy to keep up; skip this tenth of a second

    def listen(self):
        """True when the microphone has been passed on, still open, to record a command."""
        global talk
        device, rate, wireless = microphone()
        self.wireless = wireless
        self.process = process = open_microphone(device, rate)
        self.heard.clear(), self.maybe.clear()
        size, passed_on = rate // 10, False
        quiet, since = 3, 0  # tenths of a second: of quiet just now, and since speech began after a pause
        before = collections.deque(maxlen=10)  # the last second, so nothing said is cut off
        unheard = collections.deque(maxlen=5)  # half a second the detector has not had yet
        levels, awake = collections.deque(maxlen=50), 0
        try:
            while self.on and not self.waiting and not (wireless and music.needs_speaker()):
                data = process.stdout.read(size * 2)
                if len(data) < size * 2:
                    if self.waiting or not self.on or wireless and music.needs_speaker():
                        break
                    raise Problem("The microphone stopped. Trying again.")
                if self.detector.poll() is not None:
                    raise Problem("The wake word stopped. Trying again.")
                part = array.array("h", data)
                levels.append(loudness(part))
                floor = min(levels)
                if self.state != "listening":
                    self.tell("listening", "Bluetooth" if wireless else "USB")
                self.failed = 0
                loud = levels[-1] > max(40, 1.6 * floor)
                since = 0 if loud and quiet >= 3 else since + 1
                quiet = 0 if loud else quiet + 1
                if self.maybe.is_set():
                    self.maybe.clear()
                    if since <= FROM_PAUSE:
                        self.heard.set()
                if loud:
                    awake = 15  # keep going for 1.5 s, so the end of the phrase gets through
                before.append(part)
                unheard.append(part)
                if awake:
                    awake -= 1
                    while unheard:
                        self.feed(unheard.popleft(), rate)
                if self.heard.is_set():
                    print("Heard \"Hey Sara\"", flush=True)
                    music.step_aside("voice")
                    said = array.array("h")
                    for earlier in before:
                        said.extend(earlier)
                    talk = Recorder((process, rate, wireless, said, floor))  # it now owns the sound
                    passed_on = True
                    self.tell("listening", self.message, call=True)
                    return True
        finally:
            if not passed_on:
                process.kill()
                process.wait()
                process.stdout.close()
        return False


wake = Wake()


# ---- music: SARA as a speaker in the Spotify app (player.py) ----
def music_output():
    try:
        return 'plug:SLAVE="{}"'.format(pcm(speaker(), "a2dp")), True
    except Problem:
        return "plughw:CARD=Headphones", False


def sound_busy(wireless=False):
    """The wake word's microphone is no trouble for the music, unless it is the speaker's own."""
    return bool(wake.waiting) or sound_lock.locked() and (wireless and wake.wireless or not wake.holding)


music = player.Player(music_output, sound_busy)


def talk_hold(talk, on):
    """talk: a number the screen gives to each talk. The screen says it again at every turn, in case it stops halfway."""
    music.hold(talk, on is True)
    return {"held": on is True}


def music_state():
    return music.state()


def music_cover():
    return {"picture": music.cover()}


def music_press(press, volume=None):
    music.press(press, volume)
    return music.state()


def music_wish(talk, do, uri=None, level=None):
    """Music asked for by voice, when SARA has said her answer."""
    music.wish(talk, do, uri, level)
    return music.state()


def wake_wait(calls=None, state=None, message=None):
    """Answers as soon as someone says "Hey Sara" or something changes, or after 20 seconds."""
    with wake.change:
        wake.change.wait_for(lambda: (wake.calls, wake.state, wake.message) != (calls, state, message), 20)
        return wake.report()


def wake_set(on):
    if on is True:
        if os.path.exists(WAKE_SETTING):
            os.unlink(WAKE_SETTING)
    else:
        open(WAKE_SETTING, "w").close()
    wake.on = on is True
    if wake.on:
        wake.tell("starting")
    else:
        if wake.holding:
            wake.let_go()
        wake.tell("off")
    return wake.report()


# ---- for the screen: its wallpaper, how the Pi is doing, and the live log ----
SCENES = ("auto", "dawn", "day", "dusk", "night")


def look_get():
    try:
        with open(LOOK_SETTING) as f:
            scene = f.read().strip()
    except OSError:
        scene = ""
    return {"scene": scene if scene in SCENES else "auto"}


def look_set(scene):
    if scene not in SCENES:
        raise ValueError("no such wallpaper")
    with open(LOOK_SETTING, "w") as f:
        f.write(scene)
    return {"scene": scene}


def device_health():
    with open("/sys/class/thermal/thermal_zone0/temp") as f:
        temperature = int(f.read()) / 1000
    with open("/proc/uptime") as f:
        uptime = float(f.read().split()[0])
    with open("/proc/meminfo") as f:
        memory = int(re.search(r"MemAvailable:\s+(\d+)", f.read()).group(1)) // 1024
    power = re.search(r"0x([0-9a-f]+)", run("vcgencmd", "get_throttled")[1])
    return {"temperature": temperature, "uptime": uptime, "memory": memory,
            "low_power": bool(power and int(power.group(1), 16) & 1),
            "internet": run("nmcli", "-t", "networking", "connectivity", "check", timeout=15)[1].strip() == "full"}


LOG_LINES = 200
UNITS = {"voice": ["sara-host", "sara-music"], "bluetooth": ["bluetooth", "bluealsa"], "wifi": ["NetworkManager", "wpa_supplicant"],
         "all": ["sara-host", "sara-music", "bluetooth", "NetworkManager"]}
CONTAINERS = {"screen": ["hmi"], "server": ["api"], "all": ["hmi", "api"]}
CHATTER = re.compile(r"ba-transport-pcm\.c|keep-alive|IO loop|IO thread|dbus\.c|PropertiesChanged|PCM client|: playing spotify:")  # bluealsa, each second
# Keys and passwords never reach the screen, whatever a program writes in its log.
SECRETS = [(re.compile(r"(?i)\b(token|psk|password|passphrase|secret|api[_-]?key|authorization)(\W{1,4})(bearer\s+)?[^\s,;\"']+"), r"\1\2[hidden]"),
           (re.compile(r"(#k=)\S+"), r"\1[hidden]"), (re.compile(r"\b(?=\w*\d)(?=\w*[A-Za-z])[\w-]{32,}"), "[hidden]")]


def log_line(when, who, text, level=""):
    for secret, instead in SECRETS:
        text = secret.sub(instead, text)
    if not level and re.search(r"(?i)\b(error|failed|failure|traceback|exception|timeout)\b|can't", text):
        level = "bad"
    return {"at": when, "time": time.strftime("%H:%M:%S", time.localtime(when)), "who": who, "text": text[:400], "level": level}


def journal(*choice):
    found = []
    text = run("journalctl", "--no-pager", "-o", "json", "-n", str(LOG_LINES * 2), *choice)[1]
    for line in text.splitlines():
        try:
            entry = json.loads(line)
            words, when = entry["MESSAGE"], int(entry["__REALTIME_TIMESTAMP"]) / 1e6
            if not isinstance(words, str) or CHATTER.search(words):
                continue
            who = entry.get("SYSLOG_IDENTIFIER", "")
            level = int(entry.get("PRIORITY", 6))
        except (ValueError, KeyError, TypeError):
            continue
        found.append(log_line(when, "voice" if entry.get("_SYSTEMD_UNIT") == "sara-host.service" else who, words,
                              "bad" if level <= 3 else "warn" if level == 4 else ""))
    return found


def container_log(service):
    code, text = run("docker", "ps", "-aq", "--filter", "label=com.docker.compose.service=" + service)
    found = []
    for name in text.split()[:1] if code == 0 else []:
        for line in run("docker", "logs", "--timestamps", "--tail", str(LOG_LINES), name)[1].splitlines():
            stamp = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*Z ?(.*)", line)
            if stamp and stamp.group(2).strip():
                when = calendar.timegm(time.strptime(stamp.group(1), "%Y-%m-%dT%H:%M:%S"))
                found.append(log_line(when, {"hmi": "screen", "api": "server"}[service], stamp.group(2)))
    return found


def logs(source):
    """The newest lines of one part of SARA, oldest first. The same line many times over becomes one."""
    if source not in ("all", "voice", "bluetooth", "wifi", "screen", "server", "system"):
        raise ValueError("no such log")
    lines = []
    if source in UNITS:
        lines += journal(*[part for unit in UNITS[source] for part in ("-u", unit)])
    if source in ("system", "all"):
        lines += journal("-k")
    for service in CONTAINERS.get(source, []):
        lines += container_log(service)
    shown = []
    for line in sorted(lines, key=lambda one: one["at"]):
        if shown and (shown[-1]["who"], shown[-1]["first"]) == (line["who"], line["text"]):
            line.update(first=line["text"], times=shown[-1]["times"] + 1)
            line["text"] += "  (%d times)" % line["times"]
            shown[-1] = line
        else:
            shown.append(dict(line, first=line["text"], times=1))
    return {"lines": [{k: line[k] for k in ("time", "who", "text", "level")} for line in shown[-LOG_LINES:]]}


ACTIONS = {f.__name__: f for f in (look_get, look_set, device_health, logs, wifi_state, wifi_list, wifi_join, bluetooth_state, bluetooth_find,
                                   bluetooth_connect, bluetooth_forget, voice_start, voice_finish,
                                   voice_stop, voice_level, sound_tone, sound_wired, sound_record, sound_replay,
                                   wake_wait, wake_set, talk_hold, music_state, music_press, music_wish, music_cover, speech_play, speech_stop, speech_set)}


class Handler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        try:
            request = json.loads(self.rfile.readline(8000000))
            reply = ACTIONS[request.pop("action")](**request)
        except (Problem, player.Refused) as e:
            reply = {"error": str(e)}
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            print("Bad request:", type(e).__name__, flush=True)  # never the content: it can hold a password
            reply = {"error": "The Pi did not understand that."}
        except (OSError, EOFError, wave.Error, subprocess.SubprocessError) as e:
            print("Failed:", repr(e), flush=True)
            reply = {"error": "The Pi could not do that. Try again."}
        try:
            self.wfile.write(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass  # the app stopped waiting


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    os.makedirs(os.path.dirname(SOCKET), exist_ok=True)
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    os.umask(0o077)
    with Server(SOCKET, Handler) as server:
        wake.start()
        Keeper().start()
        music.start()
        print("SARA host service ready", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
