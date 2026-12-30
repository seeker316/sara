"""The Pi service's live log, wallpaper setting and health, with pretend journalctl, docker and vcgencmd:
    python3 tests/test_host.py"""
import json
import os
import sys
import tempfile

folder = tempfile.mkdtemp()
os.environ.update(SARA_HOST_SOCKET=folder + "/host.sock", SARA_HOST_WORK=folder, SARA_WAKE_SETTING=folder + "/wake-off",
                  PATH=folder + ":" + os.environ["PATH"])
KEY = "abcd1234" * 5


def entry(at, text, who="python3", unit="sara-host.service", level=6):
    return json.dumps({"__REALTIME_TIMESTAMP": str(at * 10 ** 6), "MESSAGE": text, "SYSLOG_IDENTIFIER": who,
                       "_SYSTEMD_UNIT": unit, "PRIORITY": str(level)})


journal = [entry(1000, "Heard Hey Sara"), "not json", entry(1001, "psk=hunter2 token: tiger99"), entry(1002, "using " + KEY),
           entry(1003, "Same"), entry(1004, "Same"), entry(1005, "Same"), entry(1006, "It broke", "kernel", "", 3)]
SCRIPTS = {"journalctl": "cat <<'X'\n" + "\n".join(journal) + "\nX",
           "docker": """case "$1" in ps) echo box;; logs) echo '1970-01-01T00:16:42.5Z GET /phone#k=opensesame'; esac""",
           "vcgencmd": "echo throttled=0x50005", "nmcli": "echo full"}
for name, script in SCRIPTS.items():
    with open(folder + "/" + name, "w") as f:
        f.write("#!/bin/sh\n" + script + "\n")
    os.chmod(f.name, 0o700)
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../host")
import sara_host as host  # noqa: E402

lines = host.logs("voice")["lines"]
said = " | ".join(line["text"] for line in lines)
assert "Heard Hey Sara" in said and lines[0]["who"] == "voice", lines
assert not any(secret in said for secret in ("hunter2", "tiger99", KEY)) and said.count("[hidden]") == 3, said
assert "Same  (3 times)" in said and said.count("Same") == 1, said
assert lines[-1]["level"] == "bad" and lines[-1]["who"] == "kernel", lines[-1]
server = host.logs("server")["lines"]
assert len(server) == 1 and server[0]["who"] == "server" and "opensesame" not in server[0]["text"], server
assert len(host.logs("all")["lines"]) > len(lines)
try:
    host.logs("; reboot")
    raise SystemExit("an unknown log was accepted")
except ValueError:
    pass

assert host.look_get() == {"scene": "auto"}
assert host.look_set("night") == host.look_get() == {"scene": "night"}
try:
    host.look_set("../x")
    raise SystemExit("an unknown wallpaper was accepted")
except ValueError:
    pass
assert host.look_get() == {"scene": "night"}
if os.path.exists("/sys/class/thermal/thermal_zone0/temp"):
    health = host.device_health()
    assert health["low_power"] and health["internet"] and health["memory"] > 0 and health["uptime"] > 0, health
print("Live log, wallpaper and health: all checks passed")
