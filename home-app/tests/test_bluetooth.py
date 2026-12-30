"""The Pi service keeping its speaker and "Hey Sara", with a pretend speaker, microphone and detector:
    python3 tests/test_bluetooth.py"""
import array
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time

folder, MAC, OTHER = tempfile.mkdtemp(), "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"
os.environ.update(SARA_HOST_SOCKET=folder + "/host.sock", SARA_HOST_WORK=folder, SARA_WAKE=folder + "/wake.py",
                  SARA_WAKE_DIR=folder, SARA_WAKE_SETTING=folder + "/wake-off", PATH=folder + ":" + os.environ["PATH"])
SCRIPTS = {
    # The speaker answers when the file "near" exists, after as many failed tries as the file "deaf" says.
    "bluetoothctl": """case "$*" in
show) echo "Powered: yes";;
devices*) printf "Device {mac} One\\nDevice {other} Two\\n";;
"info {mac}") echo "Device"; echo " Alias: One"; echo " Paired: yes"; echo " Icon: audio-card"; echo " UUID: 0000110b 0000111e"
  [ -e {f}/on ] && echo " Connected: yes" || echo " Connected: no";;
"info {other}") echo "Device"; echo " Alias: Two"; echo " Paired: yes"; echo " Connected: no"; echo " Icon: audio-card";;
*connect*) echo "$*" >> {f}/tries; n=$(cat {f}/deaf 2>/dev/null || echo 0)
  if [ -e {f}/near ] && [ "$n" -le 0 ]; then touch {f}/on; echo "Connection successful"
  else echo $((n - 1)) > {f}/deaf; echo "Failed to connect: org.bluez.Error.Failed br-connection-page-timeout"; exit 1; fi;;
esac""",
    "arecord": """[ "$1" = -l ] && exit 0
[ -e {f}/on ] || exit 1
echo open >> {f}/opened
while [ -e {f}/on ]; do
  if [ -e {f}/talking ]; then cat {f}/quiet {f}/loud; else cat {f}/quiet {f}/quiet {f}/quiet {f}/quiet {f}/loud {f}/loud; fi; sleep 0.2; done""",
    "rfkill": "exit 0"}
for name, script in SCRIPTS.items():
    with open(folder + "/" + name, "w") as f:
        f.write("#!/bin/sh\n" + script.replace("{f}", folder).replace("{mac}", MAC).replace("{other}", OTHER) + "\n")
    os.chmod(f.name, stat.S_IRWXU)
for name, level in (("quiet", 20), ("loud", 3000)):
    with open(folder + "/" + name, "wb") as f:
        f.write(array.array("h", [level, -level] * 400).tobytes())  # a tenth of a second
with open(folder + "/wake.py", "w") as f:  # hears "Hey Sara" when the file "said" exists
    f.write("""import os, sys
print("ready", flush=True)
while len(sys.stdin.buffer.read(3200)) == 3200:
    if os.path.exists("%s/said"):
        word = open("%s/said").read(); os.unlink("%s/said"); print(word or "heard", flush=True)
""" % (folder, folder, folder))
open(folder + "/version", "w").close()
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../host")
import sara_host as host  # noqa: E402

host.TALK_SECONDS = 1


def put(name, text=""):
    with open(folder + "/" + name, "w") as f:
        f.write(str(text))


def gone(*names):
    for name in names:
        if os.path.exists(folder + "/" + name):
            os.unlink(folder + "/" + name)


def tries():
    try:
        with open(folder + "/tries") as f:
            return len(f.readlines())
    except FileNotFoundError:
        return 0


def until(check, seconds, what):
    start = time.time()
    while not check():
        assert time.time() - start < seconds, (what, host.wake.report())
        time.sleep(0.02)
    return time.time() - start


def hey_sara():
    """Said once; SARA must start recording a command, and listen again when it is over."""
    calls = host.wake.calls
    put("said")
    until(lambda: host.wake.calls == calls + 1, 3, "not heard")
    until(lambda: host.wake.holding, 5, "not listening again")


# connecting: a speaker that misses the first two calls is tried again at once
put("near"), put("deaf", 2)
start = time.time()
assert host.bluetooth_connect(MAC)["devices"][0]["connected"] and tries() == 3 and time.time() - start < 6
assert host.remembered() == MAC
gone("near", "on", "tries")
start = time.time()
try:
    host.bluetooth_connect(MAC)
    raise SystemExit("a speaker that is off can't connect")
except host.Problem as e:
    assert "didn't answer" in str(e) and tries() == 3 and time.time() - start < 6, e

# the keeper and the wake word look after themselves
keeper = host.Keeper()
keeper.CHECK, keeper.SLOWEST = 0.4, 0.8
put("near"), put("on"), gone("tries", "deaf")
host.wake.start(), keeper.start()
until(lambda: host.wake.report()["state"] == "listening", 5, "start")
hey_sara()
hey_sara()  # and again straight away
put("said", "maybe")  # said the Hindi way, just after a pause
until(lambda: host.wake.calls == 3, 3, "Hindi not heard")
until(lambda: host.wake.holding, 5, "not listening again")
put("talking")  # someone who goes on talking without a pause
time.sleep(host.FROM_PAUSE / 5 + 0.5)
put("said", "maybe")
until(lambda: not os.path.exists(folder + "/said"), 3, "the detector gets no sound")
time.sleep(0.6)
assert host.wake.calls == 3, "in the middle of a sentence it is only a word that sounds like it"
gone("talking")
gone("on")  # it drops, but is still near
took = until(lambda: os.path.exists(folder + "/on") and host.wake.holding and getattr(host.wake.process, "poll", int)() is None, 5, "not back")
hey_sara()
print("Dropped and listening again after {:.1f} s".format(took))
gone("near", "on")  # switched off
until(lambda: host.wake.report()["state"] == "problem", 6, "no message")
assert "Bluetooth speaker" in host.wake.report()["message"]
until(lambda: tries() > 3, 5, "gave up")
put("near")  # switched on again
until(lambda: host.wake.report()["state"] == "listening", 4, "not back after it was off")
hey_sara()
count = tries()
time.sleep(1.5)
assert tries() == count, "a connected speaker is left alone"
host.bluetooth_forget(MAC)
gone("on")
time.sleep(1.5)
assert tries() == count and host.remembered() is None, "a forgotten speaker is not called"

# an answer given at once, while the Bluetooth microphone is still opening, counts; the room's noise does not
host.TALK_SECONDS = 15
host.microphone = lambda: ("", 8000, True)
for heard, *pieces in ((True, (2, 2), (0.5, 900), (10, 30)), (True, (1.6, 30), (0.5, 900), (10, 30)),
                       (True, (2, 2), (1, 30), (0.5, 900), (10, 30)), (False, (2, 2), (10, 30)), (False, (3, 2), (10, 150))):
    with open(folder + "/sound", "wb") as f:
        for seconds, level in pieces:
            f.write(array.array("h", [level, -level] * int(seconds * 4000)).tobytes())
    host.open_microphone = lambda *_: subprocess.Popen(["cat", folder + "/sound"], stdout=subprocess.PIPE)
    host.sound_lock.acquire()
    recorder = host.Recorder()
    assert recorder.done.wait(5) and not recorder.problem and (recorder.heard >= 3) == heard, (pieces, recorder.heard)
    assert not heard or max(recorder.samples) == 900, "the answer must be in the recording"
print("Speaker and wake word: all checks passed", flush=True)
os._exit(0)
