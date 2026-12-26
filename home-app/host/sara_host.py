#!/usr/bin/env python3
"""Runs on the Pi itself, outside Docker, as root. It does the few things the screen app
can't do from its container: join Wi-Fi, connect a Bluetooth speaker and test its sound.

One JSON object comes in per connection, and one goes back. Only the fixed list in ACTIONS
can be run. The socket belongs to root, so only the screen app's container can use it.
"""
import array
import base64
import collections
import hashlib
import io
import json
import math
import os
import re
import socketserver
import subprocess
import threading
import time
import wave

SOCKET = os.environ.get("SARA_HOST_SOCKET", "/run/sara/host.sock")
WORK = os.environ.get("SARA_HOST_WORK", "/run/sara-sound")
RECORDING, TONE = WORK + "/recording.wav", WORK + "/tone.wav"
MAC = re.compile(r"([0-9A-F]{2}:){5}[0-9A-F]{2}")
RECORD_SECONDS, WARM_UP = 5, 2  # the microphone sends silence for its first two seconds
MIC_RATE = 8000
TALK_SECONDS, QUIET_SECONDS, NO_SPEECH_SECONDS = 15, 1.3, 6
wifi_lock, sound_lock = threading.Lock(), threading.Lock()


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
    bluetooth_on()
    bluetooth("--timeout", "12", "scan", "on", timeout=20)
    return {"devices": bluetooth_devices()}


def checked(mac):
    if not isinstance(mac, str) or not MAC.fullmatch(mac):
        raise Problem("That is not a Bluetooth device.")
    return mac


def bluetooth_connect(mac):
    checked(mac)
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
    text = bluetooth("--timeout", "20", "connect", mac, timeout=30)[1]
    for _ in range(10):
        if device(mac)["connected"]:
            time.sleep(2)  # its sound channels open just after it connects
            return bluetooth_state()
        time.sleep(1)
    print("Connecting failed:", text.strip().splitlines()[-1:], flush=True)
    raise Problem("Paired, but it did not connect. Turn the speaker off and on, then try again.")


def bluetooth_forget(mac):
    bluetooth("remove", checked(mac))
    return bluetooth_state()


# ---- sound ----
def speaker():
    found = next((d for d in bluetooth_devices(paired_only=True) if d["connected"]), None)
    if not found:
        raise Problem("Connect a Bluetooth speaker first.")
    return found["mac"]


def pcm(mac, profile):
    return "bluealsa:DEV={},PROFILE={}".format(mac, profile)


def sound(work):
    if not sound_lock.acquire(blocking=False):
        raise Problem("A sound test is already running.")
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


# ---- Talk: record one spoken command, held in memory only ----
def microphone():
    """(ALSA device, sample rate, is it Bluetooth). A USB microphone is clearer, so it wins."""
    for card in re.findall(r"^card \d+: (\w+) \[", run("arecord", "-l")[1], re.M):
        return "plughw:CARD=" + card, 16000, False
    try:
        return pcm(speaker(), "sco"), MIC_RATE, True
    except Problem:
        raise Problem("No microphone. Connect the Bluetooth speaker or a USB microphone.")


class Recorder:
    """Listens until the person stops speaking."""

    def __init__(self):
        device, self.rate, self.wireless = microphone()
        self.samples, self.heard, self.problem = array.array("h"), 0, None
        self.ready, self.done, self.stopped = threading.Event(), threading.Event(), False
        self.process = subprocess.Popen(
            ["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(self.rate), "-c", "1", "-t", "raw"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        # Ends a recording even if the microphone goes silent and sends nothing at all.
        self.limit = threading.Timer(TALK_SECONDS + 8, self.process.kill)
        self.limit.start()
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        try:
            size, warming, elapsed, quiet = self.rate // 10, True, 0, 0
            recent = collections.deque(maxlen=20)  # loudness of the last two seconds
            while not self.stopped:
                data = self.process.stdout.read(size * 2)
                if len(data) < size * 2:
                    if not self.stopped:
                        self.problem = "The microphone stopped. Connect it again."
                    break
                part = array.array("h", data)
                level = math.sqrt(sum(s * s for s in part) / size)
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
                    continue
                self.samples.extend(part)
                if level > max(40, 2.5 * floor):
                    self.heard, quiet = self.heard + 1, 0
                else:
                    quiet += 0.1
                if self.heard >= 3 and quiet >= QUIET_SECONDS or elapsed >= TALK_SECONDS or (
                        self.heard < 3 and elapsed >= NO_SPEECH_SECONDS):
                    break
        finally:
            self.limit.cancel()
            self.process.kill()
            self.process.wait()
            self.process.stdout.close()
            sound_lock.release()
            self.done.set()
            self.ready.set()


talk = None  # the newest Recorder


def voice_start():
    """Returns once the microphone is really listening."""
    global talk
    if not sound_lock.acquire(blocking=False):
        raise Problem("The microphone is busy. Try again in a moment.")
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


def voice_stop():
    if talk:
        talk.stopped = True
    return {"stopped": True}


ACTIONS = {f.__name__: f for f in (wifi_state, wifi_list, wifi_join, bluetooth_state, bluetooth_find,
                                   bluetooth_connect, bluetooth_forget, voice_start, voice_finish,
                                   voice_stop, sound_tone, sound_wired, sound_record, sound_replay)}


class Handler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        try:
            request = json.loads(self.rfile.readline(4096))
            reply = ACTIONS[request.pop("action")](**request)
        except Problem as e:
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
        print("SARA host service ready", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
