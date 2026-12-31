"""Shared test helpers: generated barcode photos and PDFs, a fake product database and a scripted AI model."""

import io
import json
import sqlite3
import wave
from io import BytesIO
from typing import Optional

import zxingcpp
from PIL import Image

from app.ai.base import Provider, RawResponse, Usage
from app.ai.registry import ModelRegistry, ModelSpec, ModelsConfig
from app.barcode.lookup import BarcodeSource, LookupUnavailable, ProductFacts
from app.speech.base import SpeechEngine, VoiceSpec


def barcode_photo(*codes: str, fmt=zxingcpp.BarcodeFormat.EAN13, size=(1400, 1000)) -> bytes:
    """A white 'photo' with the given barcodes printed on it, as PNG bytes."""
    canvas = Image.new("L", size, 255)
    for i, code in enumerate(codes):
        view = memoryview(zxingcpp.create_barcode(code, fmt).to_image(scale=3))
        bars = Image.frombytes("L", (view.shape[1], view.shape[0]), view.tobytes())
        canvas.paste(bars, (100 + (i % 2) * 650, 100 + (i // 2) * 300))
    out = BytesIO()
    canvas.convert("RGB").save(out, format="PNG")
    return out.getvalue()


class FakeSource(BarcodeSource):
    def __init__(self, products: Optional[dict[str, ProductFacts]] = None, name: str = "fakefacts",
                 unavailable: bool = False):
        self.name = name
        self.products = products or {}
        self.unavailable = unavailable
        self.calls: list[str] = []

    def fetch(self, code: str) -> Optional[ProductFacts]:
        self.calls.append(code)
        if self.unavailable:
            raise LookupUnavailable("offline")
        return self.products.get(code)


def ai_item(name, brand=None, **extra):
    item = {"name": name, "brand": brand, "variant": None, "category": None, "count": 1, "count_kind": "package",
            "package_size": None, "package_unit": None, "estimated_weight": None, "weight_unit": None,
            "barcode": None, "price": None, "confidence": 0.8, "notes": None}
    item.update(extra)
    return item


def text_pdf(*pages: list[str]) -> bytes:
    """A real PDF with a text layer: one page per list of lines (like an app invoice)."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        content = "BT /F1 14 Tf 50 780 Td 18 TL " + " ".join(f"({line}) '" for line in lines) + " ET"
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode())
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def image_pdf(size=(600, 800)) -> bytes:
    """A scanned bill: a PDF holding only a picture, no text."""
    out = BytesIO()
    Image.new("RGB", size, "white").save(out, format="PDF")
    return out.getvalue()


def bill_line(text, name, line_total=None, **extra):
    line = {"text": text, "name": name, "brand": None, "variant": None, "category": None, "count_kind": "package",
            "quantity": 1, "unit": None, "package_size": None, "package_unit": None, "unit_price": None,
            "line_total": line_total, "barcode": None, "line_type": "product", "image": 1, "confidence": 0.9}
    line.update(extra)
    return line


def bill_answer(lines, **extra):
    bill = {"store_name": None, "store_legal_name": None, "store_kind": None, "bill_number": None,
            "bill_date": None, "lines": lines, "discount": None, "tax_added": None, "charges": [],
            "total": None, "notes": None}
    bill.update(extra)
    return bill


class ScriptedProvider(Provider):
    """Answers with a fixed item list (or, to the bill prompt, a fixed bill; to the speech prompt, what
    it 'heard'; to the command prompt, fixed actions) and remembers its prompts and the media types
    it was sent."""

    accepts_audio = True

    def __init__(self, items, kind="haul"):
        super().__init__(ModelSpec(id="fake", provider="fake", model="fake-1"), None)
        self.answer = {"image_kind": kind, "items": items, "bill_images": [], "notes": None}
        self.bill = bill_answer([])
        self.heard = {"text": "", "english": "", "language": None}
        self.command = {"actions": []}  # a dict, or a string sent as it is (e.g. broken JSON)
        self.said_in = {"spoken": "हिंदी में जवाब"}  # a reply put in another language (or a broken string)
        self.said_in_prompts = []
        self.traits = {}  # trait -> yes/no/unknown, the answer to every trait check
        self.trait_prompts = []
        self.chat = chat_answer()  # the getting-to-know answer, or a list of them (one per turn)
        self.chat_prompts = []
        self.persona = persona_answer()  # SARA's way of saying the reply, or a list (one per reply)
        self.persona_prompts = []
        self.meal = {"dishes": []}  # the cook's answer (app.meals), a list of them (one per call), or an error
        self.meal_prompts = []
        self.prompts = []
        self.images = []
        self.media = []

    def generate(self, prompt, images, schema):
        if "voice and personality of a home assistant" in prompt:  # the reply said SARA's way: kept apart
            self.persona_prompts.append(prompt)
            answer = self.persona.pop(0) if isinstance(self.persona, list) else self.persona
            if isinstance(answer, Exception):
                raise answer
            return RawResponse(answer if isinstance(answer, str) else json.dumps(answer), Usage(800, 120), "STOP")
        if "voice of SARA" in prompt:  # a reply put in Hindi to be spoken, in the background: kept apart
            self.said_in_prompts.append(prompt)
            text = self.said_in if isinstance(self.said_in, str) else json.dumps(self.said_in)
            return RawResponse(text, Usage(100, 50), "STOP")
        if "taste checker of SARA" in prompt:  # checking a product for diet rules and qualities: kept apart
            self.trait_prompts.append(prompt)
            asked = [line[2:].strip() for line in prompt.splitlines() if line.startswith("- ")]
            answer = {"traits": [{"trait": t, "value": self.traits.get(t, "unknown")} for t in asked]}
            return RawResponse(json.dumps(answer), Usage(300, 40), "STOP")
        if "cook of SARA" in prompt:  # dishes from the stock (app.meals): kept apart
            self.meal_prompts.append(prompt)
            answer = self.meal.pop(0) if isinstance(self.meal, list) else self.meal
            if isinstance(answer, Exception):
                raise answer
            return RawResponse(answer if isinstance(answer, str) else json.dumps(answer), Usage(1200, 300), "STOP")
        if "getting-to-know chat of SARA" in prompt:  # an answer in the chat with someone new: kept apart
            self.chat_prompts.append(prompt)
            answer = self.chat.pop(0) if isinstance(self.chat, list) else self.chat
            return RawResponse(answer if isinstance(answer, str) else json.dumps(answer), Usage(1500, 120), "STOP")
        self.prompts.append(prompt)
        self.images.append(len(images))
        self.media.append([i.mime_type for i in images])
        answer = self.bill if "bill reader of SARA" in prompt else self.answer
        if "ears of SARA" in prompt:
            answer = self.heard
        if "hands of SARA" in prompt:
            answer = self.command
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return RawResponse(text, Usage(1000, 100), "STOP")


def persona_answer(reply="Done, love! Anything else?", read=("neutral",), mood="content", strength=0.3,
                   stance=None, style=None, remember=None, spoken=None, **bond):
    """One answer of the persona model (app.persona)."""
    steps = {k: 0 for k in ("warmth", "trust", "play", "flirt", "annoyed")}
    steps.update(bond)
    return {"reply": reply, "spoken": spoken, "read": list(read), "bond": steps, "mood": mood,
            "mood_strength": strength, "style": style, "stance": stance, "remember": remember}


def chat_answer(reaction="Nice!", next_question="What's your favourite food?", **fields):
    """One answer of the getting-to-know chat model."""
    answer = {"is_answer": True, "stop": False, "facts": [], "diet": [], "likes": [], "reaction": reaction,
              "next_question": next_question, "language": "en"}
    answer.update(fields)
    return answer


def dish(name, *ingredients, minutes=30, steps=(), day=None, meal=None, why=None):
    """One dish as the cook model gives it; each ingredient (name, product_id, amount, unit, must,
    instead, note), the last ones optional."""
    parts = []
    for item in ingredients:
        item = list(item) + [None] * (7 - len(item))
        name_, product_id, amount, unit, must, instead, note = item
        parts.append({"name": name_, "product_id": product_id, "amount": amount, "unit": unit,
                      "must": True if must is None else must, "instead": instead, "note": note})
    return {"name": name, "day": day, "meal": meal, "minutes": minutes, "why": why, "ingredients": parts,
            "steps": list(steps)}


def act(kind, name=None, **fields):
    """One action as the command model gives it."""
    action = {"kind": kind, "product_id": None, "name": name, "brand": None, "amount": None, "unit": None,
              "fraction": None, "category": None, "note": None}
    action.update(fields)
    return action


class FakeSpeech(SpeechEngine):
    """A voice that 'speaks' a short WAV and remembers what it was asked to say."""

    name = "fake"
    said: list = []  # (voice id, words), shared by all fake voices

    def problem(self):
        return self.spec.options.get("problem")

    def synthesize(self, text):
        FakeSpeech.said.append((self.spec.id, text))
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 8000)  # half a second of silence
        return buffer.getvalue()


FAKE_VOICES = [VoiceSpec(id="sara", engine="fake", language="en", description="English"),
               VoiceSpec(id="sara-hindi", engine="fake", language="hi", description="Hindi"),
               VoiceSpec(id="broken", engine="fake", options={"problem": "voice file missing"})]


def use_fakes(app, provider, sources, models=None):
    """Point the app at a scripted model, fake voices and fake barcode sources (undo with
    dependency_overrides.clear()). `models`: more model specs, all answered by the same provider."""
    from app.ai.registry import get_registry
    from app.barcode.lookup import get_barcode_sources
    config = ModelsConfig.model_construct(default="fake", models=[provider.spec, *(models or [])],
                                          voices=FAKE_VOICES, default_voice="sara")
    registry = ModelRegistry(config, secrets=lambda n: None, providers={"fake": lambda *a, **k: provider})
    registry._engines["fake"] = FakeSpeech
    FakeSpeech.said = []
    app.dependency_overrides[get_registry] = lambda: registry
    app.dependency_overrides[get_barcode_sources] = lambda: sources
    return registry


def wav(seconds=1.0, rate=16000, loud=True, frequency=440) -> bytes:
    """A mono 16-bit WAV: a tone (stands in for speech) or silence."""
    import math
    import wave
    from array import array
    count = int(seconds * rate)
    samples = array("h", (int(8000 * math.sin(2 * math.pi * frequency * n / rate)) if loud else 0
                          for n in range(count)))
    out = BytesIO()
    with wave.open(out, "wb") as recording:
        recording.setnchannels(1)
        recording.setsampwidth(2)
        recording.setframerate(rate)
        recording.writeframes(samples.tobytes())
    return out.getvalue()


# ---------- shopping apps ----------

from app.shops.base import Bill, BillLine, Fee, Offer, ShopApp, ShopError  # noqa: E402
from app.shops.packs import readings  # noqa: E402


def offer(app_id, name, price, pack, key=None, brand=None, rating=None, rating_count=None) -> Offer:
    amounts = readings(pack)
    base, quantity = amounts[0] if amounts else (None, None)
    return Offer(app_id=app_id, key=key or f"{app_id}-{name}-{pack}".replace(" ", "-").lower(), name=name,
                 brand=brand, price=price, pack=pack, quantity=quantity, base_unit=base, rating=rating,
                 rating_count=rating_count, ref={"pvid": key or name, "spid": "s", "spinId": key or name})


class FakeApp(ShopApp):
    """A pretend shopping app: every search returns all its products (matching picks the right
    ones); a bill adds `delivery` below `free_from`."""

    def __init__(self, app_id, store_name, offers, delivery=0.0, free_from=None, signed_in=True,
                 touches_cart=False):
        self.id, self.name, self.store_name = app_id, store_name, store_name
        self.offers, self.delivery, self.free_from = offers, delivery, free_from
        self._signed_in, self.bill_touches_app_cart = signed_in, touches_cart
        self.fail = None
        self.searches, self.bills = [], []

    def signed_in(self):
        return self._signed_in

    def search(self, queries):
        self.searches.append(list(queries))
        if self.fail:
            raise ShopError(self.fail)
        return {q: list(self.offers) for q in queries}

    def bill(self, picks):
        self.bills.append(picks)
        items = round(sum(p.offer.price * p.packs for p in picks), 2)
        free = self.free_from is not None and items >= self.free_from
        fee = Fee(name="Delivery Fee", amount=0, was=self.delivery) if free else Fee(name="Delivery Fee",
                                                                                    amount=self.delivery)
        return Bill(app_id=self.id, lines=[BillLine(name=p.offer.name, quantity=p.packs, price=p.offer.price * p.packs)
                                           for p in picks], items_total=items, fees=[fee],
                    total=items + fee.amount)


def use_shops(app, apps, stores=None, planner=None, shops_dir=None):
    """Point the API at pretend shopping apps (undo with dependency_overrides.clear()).
    `apps`: [(FakeApp, FeeRules dict, enabled)]."""
    from pathlib import Path
    from app.shops.registry import AppSpec, FeeRules, PlannerConfig, ShopRegistry, ShopsConfig, get_shop_registry
    specs = [AppSpec(id=a.id, adapter="fake", name=a.store_name, store=a.store_name, enabled=on,
                     address_id="home", fees=FeeRules(**fees)) for a, fees, on in apps]
    config = ShopsConfig(apps=specs, stores={k: FeeRules(**v) for k, v in (stores or {}).items()},
                         planner=PlannerConfig(**(planner or {})))
    registry = ShopRegistry(config, Path(shops_dir or "."), apps={a.id: a for a, _, _ in apps})
    app.dependency_overrides[get_shop_registry] = lambda: registry
    return registry


def copy_db(template, data_dir) -> None:
    """Give a test its own copy of the template database."""
    target = data_dir / "database" / "sara.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(template) as source, sqlite3.connect(target) as copy:
        source.backup(copy)
    source.close()
    copy.close()


SURNAMES = {"Prateek": "Kumar", "Raj": "Sharma"}


def full(name: str) -> str:
    """A full name for a test person ("Raj" -> "Raj Sharma"); names with a last name stay."""
    return name if " " in name.strip() else f"{name} {SURNAMES.get(name, 'Singh')}"
