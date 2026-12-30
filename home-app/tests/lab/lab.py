"""Compare voices and photo recognition on this computer: lab.py <backend folder> <lab folder> <keys file>
Shows http://localhost:18070. Photos, answers and recordings stay in the lab folder. Text and photos go
to Google, Sarvam or Anthropic only when you press Speak or Look for one of their models."""
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
backend, LAB, KEYS = (Path(p).resolve() for p in sys.argv[1:4])
PORT = int(os.environ.get("LAB_PORT", "18070"))
SARA = os.environ.get("LAB_SARA", "http://127.0.0.1:18000")
os.environ.update(SARA_DATA_DIR=str(LAB / "data"), SARA_VOICES_DIR=str(LAB.parent / "voices"), SARA_MODELS_FILE=str(HERE / "models.yaml"))
sys.path[:0] = [str(backend), str(HERE)]
import httpx  # noqa: E402
from dotenv import dotenv_values  # noqa: E402

import engines  # noqa: E402
from app.ai.base import ProviderError  # noqa: E402
from app.ai.extract import ExtractionFailedError, extract_groceries  # noqa: E402
from app.ai.images import prepare_image  # noqa: E402
from app.ai.registry import ModelRegistry  # noqa: E402
from app.speech.base import SpeechError, wav_seconds  # noqa: E402
from app.speech.spoken import spoken  # noqa: E402

LINES = ["दूध ख़त्म हो गया है। क्या मैं इसे शॉपिंग लिस्ट में डाल दूँ?",
         "You have two litres of milk left. It should last until Friday.",
         "आपके पास 500 ग्राम मसूर दाल है, और potatoes लगभग ख़त्म होने वाले हैं।",
         "Doodh khatam ho gaya. Kya main isko shopping list mein daal doon?"]
lock = threading.Lock()


def read(name, empty):
    path = LAB / name
    return json.loads(path.read_text()) if path.is_file() else empty


def write(name, value):
    path = LAB / name
    path.with_suffix(".new").write_text(json.dumps(value, ensure_ascii=False, indent=1))
    path.with_suffix(".new").replace(path)


def registry():
    keys = dotenv_values(KEYS) if KEYS.is_file() else {}  # read each time, so a new key works at once
    return ModelRegistry.from_file(HERE / "models.yaml", secrets=lambda name: keys.get(name) or os.environ.get(name))


def photos():
    return sorted(p.name for p in (LAB / "photos").glob("*.jpg"))


def problem(known, spec):
    trouble = known.speech_engine(spec.id).problem()
    if not trouble:
        return None
    return f"needs {spec.api_key_env}" if spec.api_key_env else "not downloaded yet (get_voices.sh)"


def model_problem(known, spec):
    if spec.api_key_env:
        return None if known.key_status(spec) else f"needs {spec.api_key_env}"
    try:
        urllib.request.urlopen(spec.base_url.replace("/v1", "/health"), timeout=2).close()
    except OSError:
        return "not running yet (get_eyes.sh, then start the lab again)"
    return None


def state():
    known = registry()
    return {"lines": LINES, "photos": photos(), "keys": str(KEYS), "ratings": read("ratings.json", {}),
            "looks": read("looks.json", {}), "items": read("items.json", []),
            "voices": [{"id": v.id, "about": v.description, "language": v.language, "problem": problem(known, v),
                        "controls": engines.controls(v)} for v in known.voice_specs()],
            "models": [{"id": m.id, "about": m.description, "problem": model_problem(known, m)}
                       for m in known.specs()]}


def speak(ask):
    text = spoken(str(ask["text"]).strip())[:500]
    if not text:
        raise ValueError("Write something to say")
    known = registry()
    spec = known.voice_spec(ask["voice"])
    engine = known.speech_engine(spec.id)
    options = {}
    for control in engines.controls(spec):
        value = (ask.get("options") or {}).get(control["name"], control["value"])
        options[control["name"]] = min(max(float(value), control["min"]), control["max"]) if "min" in control else str(value)[:300]
    engine.spec = spec.model_copy(update={"options": options})
    name = hashlib.sha256(json.dumps([spec.engine, spec.model, spec.voice, options, text]).encode()).hexdigest()[:24]
    (LAB / "sound").mkdir(exist_ok=True)
    sound, facts = LAB / "sound" / f"{name}.wav", LAB / "sound" / f"{name}.json"
    if not facts.is_file():
        start = time.monotonic()
        data = engine.synthesize(text)
        took, seconds = time.monotonic() - start, wav_seconds(data)
        sound.write_bytes(data)
        facts.write_text(json.dumps({"took": round(took, 2), "seconds": round(seconds or 0, 1), "cost": engines.cost(spec, text, seconds)}))
    return {"sound": f"/sound/{name}.wav", **json.loads(facts.read_text())}


def compare(found, wanted):
    """Pair what a model found with the items in the photos: each finding counts for one item at most."""
    texts = [" ".join(str(f.get(k) or "") for k in ("brand", "name", "variant")).lower() for f in found]
    fits = [[i for i, t in enumerate(texts) if any(all(w in t for w in words.split()) for words in item["words"])] for item in wanted]
    owner = {}

    def place(item, seen):
        for i in fits[item]:
            if i not in seen:
                seen.add(i)
                if i not in owner or place(owner[i], seen):
                    owner[i] = item
                    return True
        return False
    for item in sorted(range(len(wanted)), key=lambda n: not wanted[n]["sure"]):  # clear items first
        place(item, set())
    placed = set(owner.values())
    sure = [n for n, item in enumerate(wanted) if item["sure"]]
    return {"found": sum(n in placed for n in sure), "of": len(sure), "missed": [wanted[n]["name"] for n in sure if n not in placed],
            "unclear": [found[i]["name"] for i, n in sorted(owner.items()) if not wanted[n]["sure"]],
            "extra": [" ".join(filter(None, (f.get("brand"), f["name"]))) for i, f in enumerate(found) if i not in owner]}


def look(ask):
    names = [n for n in photos() if n in set(ask["photos"])]
    if not names:
        raise ValueError("Choose a photo")
    known = registry()
    trouble = model_problem(known, known.spec(ask["model"]))
    if trouble:
        raise ValueError(f"This model {trouble}")
    images = [prepare_image((LAB / "photos" / n).read_bytes()) for n in names]
    offline = not known.spec(ask["model"]).api_key_env  # it has room for one photo at a time
    provider = known.provider(ask["model"], httpx.Client(timeout=1200) if offline else None)  # a full shelf takes minutes
    answers = [extract_groceries(provider, part) for part in ([[i] for i in images] if offline else [images])]
    found = list({(str(i["brand"]).lower(), i["name"].lower()): i for a in answers
                  for i in [i.model_dump(mode="json") for i in a.result.items]}.values())
    numbers = {int(n.split(".")[0]) for n in names}
    wanted = [i for i in read("items.json", []) if numbers & set(i["photos"])]
    result = {"model": ask["model"], "photos": names, "items": found, "seconds": round(sum(a.call.latency_ms for a in answers) / 1000, 1),
              "cost": None if any(a.call.cost_usd is None for a in answers) else sum(a.call.cost_usd for a in answers), **compare(found, wanted)}
    with lock:
        looks = read("looks.json", {})
        looks[f"{ask['model']}|{'+'.join(names)}"] = result
        write("looks.json", looks)
    return result


def rate(ask):
    registry().voice_spec(ask["voice"])
    with lock:
        ratings = read("ratings.json", {})
        ratings.setdefault(ask["voice"], {})[str(ask["line"])[:500]] = min(max(int(ask["stars"]), 1), 5)
        write("ratings.json", ratings)
    return ratings


def save(ask):
    """Keep the corrections made to the list: only these fields, and only for items already on it."""
    with lock:
        items = read("items.json", [])
        if len(items) != len(ask["items"]):
            raise ValueError("Reload the page first")
        for item, new in zip(items, ask["items"]):
            item.update(name=str(new["name"])[:120], brand=str(new.get("brand") or "")[:120] or None, amount=float(new["amount"]),
                        unit=str(new["unit"]), use=bool(new["use"]))
        write("items.json", items)
    return {}


def sara(method, path, body=None):
    request = urllib.request.Request(SARA + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "X-Sara-Token": "local"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            return json.loads(answer.read() or b"null")
    except urllib.error.HTTPError as exc:
        raise ValueError(f"SARA said no: {exc.read().decode()[:200]}") from exc
    except OSError as exc:
        raise ValueError("The preview isn't running") from exc


def stock(ask):
    """Put the chosen items in the preview on this computer (never the real Jetson). Ones already there are left alone."""
    known = {(p["name"].lower(), (p.get("brand") or "").lower()) for p in sara("GET", "/products")}
    added, there = [], []
    for item in ask["items"]:
        name, brand = str(item["name"]).strip(), str(item.get("brand") or "").strip()
        if (name.lower(), brand.lower()) in known:
            there.append(name)
            continue
        unit = item["unit"]
        product = sara("POST", "/products", {"name": name, "brand": brand or None, "category": item.get("category") or None,
                                             "base_unit": {"kg": "g", "l": "ml"}.get(unit, unit)})
        sara("POST", "/inventory/lots", {"product_id": product["id"], "amount": float(item["amount"]), "unit": unit})
        known.add((name.lower(), brand.lower()))
        added.append(name)
    return {"added": added, "there": there}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body, kind="application/json"):
        body = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        ok = self.headers.get("Host") in (f"localhost:{PORT}", f"127.0.0.1:{PORT}")
        if not ok:
            self.reply(403, {"error": "Only from this computer"})
        return ok

    def do_GET(self):
        if not self.local():
            return
        folder, _, name = self.path.strip("/").partition("/")
        if not folder:
            return self.reply(200, (HERE / "lab.html").read_bytes(), "text/html; charset=utf-8")
        if folder == "state":
            return self.reply(200, state())
        if folder == "photo" and name in photos():
            return self.reply(200, (LAB / "photos" / name).read_bytes(), "image/jpeg")
        if folder == "sound" and name in {p.name for p in (LAB / "sound").glob("*.wav")}:
            return self.reply(200, (LAB / "sound" / name).read_bytes(), "audio/wav")
        self.reply(404, {"error": "Not here"})

    def do_POST(self):
        if not self.local():
            return
        if self.headers.get("Content-Type") != "application/json":  # other web pages can't send this
            return self.reply(415, {"error": "JSON only"})
        job = {"/speak": speak, "/look": look, "/rate": rate, "/stock": stock, "/save": save}.get(self.path)
        if not job:
            return self.reply(404, {"error": "Not here"})
        try:
            self.reply(200, job(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 200_000)))))
        except (SpeechError, ProviderError, ExtractionFailedError, ValueError, KeyError, TypeError) as exc:
            self.reply(400, {"error": str(exc)[:400] or type(exc).__name__})


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
