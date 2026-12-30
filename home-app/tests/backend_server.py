"""The real backend with an empty database and scripted AI answers, for tests.
Usage: backend_server.py <backend folder> <port> <data folder>"""
import os
import re
import sys

backend, port, data = sys.argv[1:]
os.makedirs(data, exist_ok=True)
os.environ.update(SARA_DATA_DIR=data, SARA_API_TOKEN="btok", SARA_CAMERA_URL="", SARA_CAMERA_TOKEN="")
sys.path[:0] = [backend, backend + "/tests"]
sys.dont_write_bytecode = True
os.chdir(data)
import uvicorn  # noqa: E402

os.environ["SARA_PERSONALITY"] = "false"  # plain replies, as in the backend's own tests
from app.main import app  # noqa: E402
from helpers import FakeApp, FakeSource, ScriptedProvider, act, chat_answer, offer, use_fakes, use_shops  # noqa: E402

COMMANDS = {
    "add milk": [act("add_stock", "milk", amount=2, unit="l", category="dairy")],
    "bought soap": [act("add_stock", "soap", amount=1, unit="pcs")],
    "bought my soap": [act("add_stock", "soap", amount=1, unit="pcs", person="me")],
    "juice for Raj": [act("add_stock", "juice", amount=1, unit="l", category="beverages", person="Raj")],
    "add Mina": [act("add_person", person="Mina")],
    "add Mina Das": [act("add_person", person="Mina Das")],
    "Raj's": [act("add_stock", "soap", amount=1, unit="pcs", person="Raj")],
}


class Provider(ScriptedProvider):
    def generate(self, prompt, images, schema):
        said = re.search(r'What was said: "(.*?)"', prompt)
        self.command = {"actions": COMMANDS.get(said.group(1), []) if said else []}
        self.chat = chat_answer(diet=[{"rule": "vegetarian", "strict": False}]) if '"I am vegetarian"' in prompt else chat_answer(
            facts=[{"topic": "hobby", "fact": "plays badminton"}])
        return super().generate(prompt, images, schema)


if os.environ.get("SARA_TEST_MAILS"):  # restore defaults: its emails go to a file
    from app.reset import mail  # noqa: E402

    def post(message):
        if os.path.exists(os.environ["SARA_TEST_MAILS"] + ".down"):
            raise mail.MailError("Couldn't send the email (Test)")
        with open(os.environ["SARA_TEST_MAILS"], "a") as f:
            code = re.search(r"Your code: (\d{6})", message.get_body(("plain",)).get_content())
            f.write("{} {}\n".format(message["To"], code.group(1) if code else "done"))
    mail.sender = post
provider = Provider([])
provider.heard = {"text": "bought my soap", "english": "bought my soap", "language": "en"}
use_fakes(app, provider, [FakeSource({})])
use_shops(app, [(FakeApp("zepto", "Zepto", [
    offer("zepto", "Harvest Gold Brown Bread", 40, "400 g", brand="Harvest Gold", key="hg"),
    offer("zepto", "Britannia Brown Bread", 45, "400 g", brand="Britannia", key="br", rating=4.3, rating_count=2100),
    offer("zepto", "Fresh Paneer", 90, "200 g", key="pn")], delivery=35, free_from=199), {"delivery_fee": 35, "free_delivery_from": 199}, True),
    (FakeApp("instamart", "Swiggy Instamart", [], signed_in=False, touches_cart=True), {}, False)])
uvicorn.run(app, host="127.0.0.1", port=int(port), log_level="warning")
