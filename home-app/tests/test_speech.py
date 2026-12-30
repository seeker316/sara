"""The Pi service reading answers out, with a pretend aplay. Needs no speaker:
    python3 tests/test_speech.py"""
import base64
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time

folder = tempfile.mkdtemp()
os.environ.update(SARA_HOST_SOCKET=folder + "/host.sock", SARA_HOST_WORK=folder + "/work",
                  SARA_WAKE_SETTING=folder + "/wake-off", PATH=folder + ":" + os.environ["PATH"])
for name, script in {
        # Bluetooth fails when the file "deaf" exists; a sound takes as long as the file "length" says.
        "aplay": 'n=$(cat {0}/length)\necho "$3" >> {0}/log\ncat > {0}/heard\ncase "$3" in *bluealsa*) [ -e {0}/deaf ] && exit 1;; esac\n'
                 'exec sleep $n\n',
        "bluetoothctl": "exit 0\n"}.items():
    with open(folder + "/" + name, "w") as f:
        f.write("#!/bin/sh\n" + script.format(folder))
    os.chmod(f.name, stat.S_IRWXU)
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../host")
import sara_host as host  # noqa: E402

connected = []
host.bluetooth_devices = lambda paired_only=False: connected
server = host.Server(host.SOCKET, host.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
WAV = b"RIFF" + bytes(range(256)) * 4000  # 1 MB, over 20 seconds of speech


def put(name, text):
    with open(folder + "/" + name, "w") as f:
        f.write(str(text))


def ask(action, **values):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(20)
        s.connect(host.SOCKET)
        s.sendall(json.dumps(dict(values, action=action)).encode() + b"\n")
        return json.loads(s.makefile().readline())


def played():
    with open(folder + "/log") as f:
        lines = f.read().splitlines()
    os.unlink(folder + "/log")
    return ["bluetooth" if "bluealsa" in line else "wired" for line in lines]


def later(*a, **k):
    out = []
    thread = threading.Thread(target=lambda: out.append(ask(*a, **k)))
    thread.start()
    for _ in range(100):
        if os.path.exists(folder + "/log"):
            break
        time.sleep(0.02)
    return thread, out


audio = base64.b64encode(WAV).decode()
put("length", 0)
assert ask("speech_play", audio=audio) == {"played": True} and played() == ["wired"]
with open(folder + "/heard", "rb") as f:
    assert f.read() == WAV, "the whole sound must arrive"
connected.append({"mac": "11:22:33:44:55:66", "connected": True})
assert ask("speech_play", audio=audio) == {"played": True} and played() == ["bluetooth"]
put("deaf", "")
assert ask("speech_play", audio=audio) == {"played": True} and played() == ["bluetooth", "bluetooth", "wired"]
os.unlink(folder + "/deaf")

put("length", 10)
start = time.time()
thread, out = later("speech_play", audio=audio)
assert ask("speech_stop") == {"stopped": True} and not host.sound_lock.locked()
thread.join()
assert out == [{"played": False}] and played() == ["bluetooth"], "stopped, so not tried on another output"
thread, out = later("speech_play", audio=audio)
host.take_sound("busy")  # what Talk does first
thread.join()
assert out == [{"played": False}] and host.sound_lock.locked()
assert ask("speech_play", audio=audio) == {"error": "The speaker is busy."}, "never while someone is talking"
host.sound_lock.release()
played()
thread, out = later("speech_play", audio=audio)
put("length", 0)
assert ask("speech_play", audio=audio) == {"played": True}, "the newest answer wins"
thread.join()
assert out == [{"played": False}] and time.time() - start < 6

for bad in ("%%%", base64.b64encode(b"hello").decode(), 5, None):
    assert "error" in ask("speech_play", audio=bad), bad
assert ask("speech_stop") == {"stopped": True}
assert ask("speech_set", on=False) == {"speech_on": False} and host.wake.report()["speech_on"] is False
assert ask("speech_set", on=True) == {"speech_on": True} and host.wake.report()["speech_on"] is True
print("Reading answers out: all checks passed")
server.shutdown()
