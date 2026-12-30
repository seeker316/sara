"""Checks the lab with made-up services: test_lab.py <backend folder>. Nothing leaves this computer."""
import base64
import io
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE, tmp = Path(__file__).resolve().parent, Path(tempfile.mkdtemp())
os.environ["LAB_PORT"] = "18071"
(tmp / "lab/photos").mkdir(parents=True)
for k in ("GEMINI_API_KEY", "SARVAM_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ.pop(k, None)
sys.argv[1:] = [sys.argv[1], str(tmp / "lab"), str(tmp / "keys.env")]
sys.path.insert(0, str(HERE))
import httpx  # noqa: E402
import lab  # noqa: E402
from PIL import Image  # noqa: E402

sound = io.BytesIO()
with wave.open(sound, "wb") as w:
    w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000), w.writeframes(b"\0\0" * 24000)
wav = base64.b64encode(sound.getvalue()).decode()
sent = []


def service(request):
    sent.append((request, json.loads(request.content)))
    if "sarvam" in request.url.host:
        return httpx.Response(200, json={"audios": [wav]})
    return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [{"type": "audio", "data": wav}]}]})


real = httpx.Client
httpx.Client = lambda **k: real(transport=httpx.MockTransport(service))
posted = []


class Preview(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.answer([{"name": "Onions", "brand": None}])

    def do_POST(self):
        posted.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        self.answer({"id": 7})

    def answer(self, body):
        body = json.dumps(body).encode()
        self.send_response(200), self.send_header("Content-Length", str(len(body))), self.end_headers(), self.wfile.write(body)


preview = ThreadingHTTPServer(("127.0.0.1", 0), Preview)
lab.SARA = f"http://127.0.0.1:{preview.server_port}"
server = ThreadingHTTPServer(("127.0.0.1", 18071), lab.Handler)
for s in (preview, server):
    threading.Thread(target=s.serve_forever, daemon=True).start()


def ask(path, body=None, **headers):
    r = urllib.request.Request("http://127.0.0.1:18071" + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(r) as a:
            data = a.read()
            return a.status, json.loads(data) if "json" in a.headers["Content-Type"] else data
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


Image.new("RGB", (40, 40)).save(tmp / "lab/photos/01.jpg")
wanted = [dict(name="Atta", words=["atta", "wheat flour"], sure=True, photos=[1]), dict(name="Atta noodles", words=["noodle"], sure=True, photos=[1]),
          dict(name="Ghee", words=["ghee"], sure=True, photos=[1]), dict(name="Jar", words=["pickle"], sure=False, photos=[1]), dict(name="Tea", words=["tea"], sure=True, photos=[2])]
(tmp / "lab/items.json").write_text(json.dumps(wanted))
voices = {v["id"]: v["problem"] for v in ask("/state")[1]["voices"]}
assert all(voices.values()), voices  # nothing is ready without keys and files
assert ask("/speak", {"voice": "sarvam-v3-priya", "text": "hi"})[0] == 400 and not sent
(tmp / "keys.env").write_text("GEMINI_API_KEY=gk\nSARVAM_API_KEY=sk\n")
voices = {v["id"]: v["problem"] for v in ask("/state")[1]["voices"]}
assert voices["gemini-lite-sulafat"] is None and voices["sarvam-v4-ishita"] is None and voices["kokoro-hindi"]

code, a = ask("/speak", {"voice": "sarvam-v4-ishita", "text": "2 L दूध", "options": {"pitch": 9, "pace": "1.2", "speaker": "x"}})
assert code == 200 and a["seconds"] == 1 and ask(a["sound"])[1][:4] == b"RIFF", a
request, body = sent[-1]
assert request.headers["api-subscription-key"] == "sk" and str(request.url) == "https://api.sarvam.ai/text-to-speech"
assert (body["pitch"], body["pace"], body["speaker"], body["text"]) == (0.5, 1.2, "ishita_hi_ads", "2 litres दूध"), body
ask("/speak", {"voice": "sarvam-v4-ishita", "text": "2 L दूध", "options": {"pitch": 9, "pace": "1.2"}})
assert len(sent) == 1  # said before: not paid for twice
assert ask("/speak", {"voice": "sarvam-v3-priya", "text": "hi"})[0] == 200 and "pitch" not in sent[-1][1] and sent[-1][1]["temperature"] == 0.6
assert ask("/speak", {"voice": "gemini-lite-sulafat", "text": "hi", "options": {"style": "slow"}})[0] == 200
request, body = sent[-1]
assert request.headers["x-goog-api-key"] == "gk" and body["input"][0]["content"][0]["annotations"][0]["style"] == "slow"
assert body["generation_config"]["speech_config"] == [{"voice": "Sulafat"}]


def found(*items):
    from types import SimpleNamespace as N
    from app.ai.schema import ExtractionResult
    result = ExtractionResult(image_kind="haul", items=[dict(zip(("brand", "name", "variant"), i)) for i in items])
    return lambda provider, images: N(result=result, call=N(latency_ms=1500, cost_usd=0.001))


lab.extract_groceries = found(("Maggi", "Noodles", "Atta Noodles"), ("Aashirvaad", "Wheat flour", None), (None, "Pickle", None), (None, "Soap", None))
code, a = ask("/look", {"model": "gemini-flash-lite", "photos": ["01.jpg", "../keys.env"]})
assert code == 200 and (a["found"], a["of"], a["missed"], a["unclear"], a["extra"]) == (2, 3, ["Ghee"], ["Pickle"], ["Soap"]), a
assert len(ask("/state")[1]["looks"]) == 1
assert ask("/look", {"model": "claude-haiku", "photos": ["01.jpg"]})[0] == 400  # no key
assert ask("/look", {"model": "gemini-flash", "photos": []})[0] == 400

# the offline model: not running says so; running, it gets one photo at a time and repeats are merged
assert ask("/look", {"model": "qwen-local", "photos": ["01.jpg"]})[0] == 400 or os.environ.get("EYES")
Image.new("RGB", (40, 40)).save(tmp / "lab/photos/02.jpg")
lab.model_problem, one, sizes = lambda known, spec: None, lab.extract_groceries, []
lab.extract_groceries = lambda provider, images: sizes.append(len(images)) or one(provider, images)
code, a = ask("/look", {"model": "qwen-local", "photos": ["01.jpg", "02.jpg"]})
assert code == 200 and sizes == [1, 1] and len(a["items"]) == 4 and a["seconds"] == 3 and a["missed"] == ["Ghee", "Tea"], a

assert ask("/rate", {"voice": "sarvam-v3-priya", "line": "hi", "stars": 9})[1] == {"sarvam-v3-priya": {"hi": 5}}
code, a = ask("/stock", {"items": [dict(name="Onions", amount=8, unit="pcs"), dict(name="Masoor dal", brand="", amount="500", unit="g", category="staples"), dict(name="Rice", amount=5, unit="kg")]})
assert a == {"added": ["Masoor dal", "Rice"], "there": ["Onions"]}, a
assert [p for p, _ in posted] == ["/products", "/inventory/lots"] * 2 and posted[2][1]["base_unit"] == "g" and posted[3][1]["unit"] == "kg"

changed = [dict(i, amount="2.5", unit="kg", use=True, sure="no") for i in wanted]
assert ask("/save", {"items": changed})[0] == 200 and ask("/save", {"items": changed[1:]})[0] == 400
kept = ask("/state")[1]["items"][0]
assert (kept["amount"], kept["unit"], kept["use"], kept["sure"], kept["words"]) == (2.5, "kg", True, True, wanted[0]["words"])

assert ask("/state", Host="evil.example")[0] == 403 and ask("/rate", {}, **{"Content-Type": "text/plain"})[0] == 415
assert ask("/photo/..%2Fkeys.env")[0] == 404 and ask("/sound/../../keys.env")[0] == 404
print("Lab: all checks passed")
