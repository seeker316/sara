"""The real backend on this computer, for run.sh: backend.py <backend folder> <port> <data folder>
With GEMINI_API_KEY set it uses the real AI. Without, it understands only a few typed phrases."""
import os
import re
import sys

backend, port, data = os.path.abspath(sys.argv[1]), int(sys.argv[2]), os.path.abspath(sys.argv[3])
os.makedirs(data, exist_ok=True)
os.environ.update(SARA_DATA_DIR=data, SARA_API_TOKEN="local", SARA_CAMERA_URL="", SARA_CAMERA_TOKEN="")
sys.path[:0] = [backend, backend + "/tests"]
LAB = os.path.abspath(os.path.dirname(__file__) + "/../lab") if os.environ.get("SARA_KEYS") else None  # started by tests/lab
sys.dont_write_bytecode = True
os.chdir(backend)
import uvicorn  # noqa: E402
from dotenv import dotenv_values  # noqa: E402
from app.ai.base import ProviderError  # noqa: E402
from app.main import app  # noqa: E402
from helpers import FakeSource, ScriptedProvider, act, use_fakes  # noqa: E402

NUMBER = r"(?:(\d+(?:\.\d+)?)\s*(kg|g|ml|l|litres?|liters?|pcs|packs?)?\s*(?:of )?)?"
HINDI = {"doodh": "milk", "anda": "eggs", "ande": "eggs", "chawal": "rice", "pyaaz": "onions"}
PHRASES = [  # what was typed -> the action
    (r"(?:remove|delete) " + NUMBER + r"(?:the )?(.+?) from (?:the )?(?:stock|inventory)", "remove_stock"),
    (r"(?:remove|delete) ()()(?:the )?(.+?) from (?:the )?(?:shopping )?list", "list_remove"),
    (r"add ()()(.+?) to (?:the )?(?:shopping )?list", "list_add"),
    (r"(?:add|bought) " + NUMBER + r"(.+)", "add_stock"),
    (r"(?:used|use) " + NUMBER + r"(.+)", "use"),
    (r"()()(.+?) khatam ho gaya", "finished"), (r"()()(.+?) phek diya", "remove_stock"),
    (r"()()(.+?) (?:is|are) finished", "finished"),
    (r"how much ()()(.+?) is left", "ask_stock"), (r"what expires soon()()()", "ask_expiring"),
    (r"what.?s running low()()()", "ask_low"), (r"what is on the (?:shopping )?list()()()", "ask_list")]


def understand(text):
    text = text.strip(" .?!").lower()
    for pattern, kind in PHRASES:
        found = re.fullmatch(pattern, text)
        if found:
            amount, unit, name = found.groups()
            unit = {"litre": "l", "litres": "l", "liter": "l", "liters": "l", "packs": "pack"}.get(unit, unit)
            return {"actions": [act(kind, HINDI.get(name, name) or None, amount=float(amount) if amount else None,
                                    unit=(unit or "pcs") if amount else None)],
                    "language": "hi" if "khatam" in text or "phek" in text else "en"}
    return {"actions": [], "language": "en"}


class Provider(ScriptedProvider):
    def generate(self, prompt, images, schema):
        if "hands of SARA" not in prompt:
            raise ProviderError("This preview has no AI key, so it can't listen or read photos. Type a command instead.")
        said = re.search(r'What was said: "(.*?)"', prompt)
        self.command = understand(said.group(1)) if said else {"actions": []}
        return super().generate(prompt, images, schema)


if LAB:  # the lab's voices and models, with the keys from its file; typed phrases stand in for a missing Gemini key
    import yaml
    from app.ai.registry import PROVIDERS
    sys.path.insert(0, LAB)
    import engines  # noqa: F401  (adds the voices' engines)
    os.environ.update({k: v for k, v in dotenv_values(os.environ["SARA_KEYS"]).items() if v})
    with open(LAB + "/models.yaml") as f:
        models = yaml.safe_load(f)
    if not os.environ.get("GEMINI_API_KEY"):
        PROVIDERS["typed"] = lambda spec, key, client=None: Provider([])
        models["models"].append({"id": "typed", "provider": "typed", "model": "typed", "description": "a few typed phrases"})
        models["default"], os.environ["SARA_COMMAND_MODEL"] = "qwen-local", "typed"
    with open(data + "/models.yaml", "w") as f:
        yaml.safe_dump(models, f, allow_unicode=True)
    os.environ["SARA_MODELS_FILE"] = data + "/models.yaml"
    from app.config import get_settings
    get_settings.cache_clear()
elif not os.environ.get("GEMINI_API_KEY"):
    use_fakes(app, Provider([]), [FakeSource({})])
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
