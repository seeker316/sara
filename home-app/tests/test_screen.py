"""The screen's Talk and Home pages against a pretend API and microphone. Saves pictures in /out.
    docker run --rm -v $PWD/tests:/t:ro -v <folder>:/out sara python3 /t/test_screen.py"""
import base64
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.update(SARA_API_URL="http://127.0.0.1:8080", SARA_TOKEN="t")
sys.path.insert(0, "/app")
import app  # noqa: E402
import pygame  # noqa: E402

LOW = [{"product_id": 1, "message": m, "out": out, "on_list": listed, "where": ""} for m, out, listed in (
    ("Raj's Dove Soap has run out", True, True), ("Milk: about 2 days left", False, False),
    ("Basmati rice, the long one from the shop near the station: less than a day left", False, True), ("Tea", False, False))]
ITEMS = [{"id": n, "name": name, "category": "Dairy", "unit": "pcs", "quantity": 1, "expires_on": day, "on_list": False}
         for n, (name, day) in enumerate([("Milk %d" % i, time.strftime("%Y-%m-%d")) for i in range(5)])]
ITEMS.append({"id": 9, "name": "Raj's Dove Soap", "category": "Household", "unit": "pcs", "quantity": 2,
              "expires_on": None, "on_list": False, "personal": True, "owner_id": 4})
CHECK = ("Just checking: one Dove Soap usually lasts Raj about 4 weeks, but this one was bought 10 days ago. "
         "Mark Raj's current Dove Soap as finished? Say yes or no.")
PEOPLE = [{"id": 4, "name": "Raj Sharma", "first": "Raj", "last": "Sharma", "short": "Raj"},
          {"id": 5, "name": "Prateek", "first": "Prateek", "last": "", "short": "Prateek"}]  # Prateek: from before last names
THINGS = [{"id": 9, "name": "Dove Soap", "quantity": 2, "unit": "pcs", "days_left": 12, "status": "ok", "use": "about 1 every 3 weeks"},
          {"id": 10, "name": "Shampoo", "quantity": 150, "unit": "ml", "days_left": 1, "status": "low", "use": "about 10 ml a day"},
          {"id": 11, "name": "Comb", "quantity": 0, "unit": "pcs", "days_left": None, "status": "out", "use": ""}]
VOICES = [{"id": "sara", "about": "English, warm", "in_use": True, "ready": True},
          {"id": "sara-hindi", "about": "Hindi", "in_use": False, "ready": True},
          {"id": "sara-cloud", "about": "Cloud", "in_use": False, "ready": False}]
OTHER = {"others": [{"name": "Modern Brown Bread", "place": "Instamart", "cost": 48}],
         "left_out": [{"name": "Harvest Gold Brown Bread", "place": "Zepto", "why": "Raj hates Harvest Gold"}]}
PLAN = {"summary": "Cheapest way: order Britannia Brown Bread and Amul Taaza Toned Milk on Zepto, ₹161, with ₹48 in fees, and get Onion "
        "from the local shop, about ₹30. No price for Dragonfruit.", "total": 191, "estimate": True, "problems": [],
        "missing": [{"label": "Dragonfruit", "others": [], "left_out": []}], "groups": [
    {"place": "Zepto", "kind": "app", "items_total": 113, "total": 161, "estimate": False,
     "fees": [{"name": "Delivery Fee", "amount": 0, "was": 35}, {"name": "Packaging Fee", "amount": 13, "was": None}],
     "items": [dict(OTHER, product_id=7, label="Brown Bread", name="Britannia Brown Bread", packs=1, pack="400 g", cost=45, estimate=False,
                    substitute=True, why=["Raj loves Britannia (soft)", "check the label: couldn't confirm it has no peanuts (Raj)"],
                    rating=4.3, rating_count=2100, app_id="zepto", key="br"),
               dict(OTHER, product_id=8, label="Milk", name="Amul Taaza Toned Milk", packs=2, pack="1 L", cost=1068.5, estimate=False,
                    substitute=False, why=["cheapest option"], rating=None, rating_count=None, app_id="zepto", key="m")]},
    {"place": "Local shop", "kind": "outside", "items_total": 30, "total": 30, "estimate": True, "fees": [], "items": [
        dict(product_id=9, label="Onion", name="Onion", packs=1, pack="", cost=30, estimate=True, substitute=False, why=[], rating=None,
             rating_count=None, app_id=None, key=None, others=[], left_out=[])]}]}
TASTES = [{"kind": "rule", "id": 1, "text": "Allergic to peanuts", "strict": True}, {"kind": "rule", "id": 2, "text": "Vegetarian", "strict": False},
          {"kind": "like", "id": 1, "text": "Raj loves Britannia (soft)", "learned": False},
          {"kind": "like", "id": None, "text": "Amul bought again and again", "learned": True},
          {"kind": "quality", "id": 1, "text": "Wants low sugar biscuits"}, {"kind": "style", "id": 1, "text": "Coffee: the best one"}]
FIRST = "What do you do: work, study, something else?"


def chat(reply=FIRST, asked=1, noted=(), going=True, pending=False, **more):
    return dict({"text": "", "english": "", "reply": reply, "command_id": 7, "pending": pending, "changed": False,
                 "asks": going and not pending, "speech": None, "yes_means": None, "no_means": None,
                 "chat": {"person": 4, "name": "Raj", "open": going, "asked": asked, "of": 8, "noted": list(noted)}}, **more)


state = {"about": {"facts": [], "recordings": 0}, "chat": [], "questions": [], "tastes": TASTES, "refuse": None, "people": [], "shopping": [],
         "low": LOW, "items": ITEMS, "around": {"weather": None, "events": None, "music": False}, "music": {}, "join": {"connected": False, "step": "new", "problem": ""}, "cover": b"", "answers": [], "posted": []}


def answer(reply, pending=False, asks=False, text="bought a soap", **more):
    return {**more, "text": text, "english": text, "reply": reply, "command_id": 7, "pending": pending, "asks": asks}


class Api(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/reset":
            return self.reply(state["resetinfo"])
        if self.path.startswith("/speech/"):
            return self.reply(b"RIFF" + self.path[8:].encode())
        self.reply({"/items": state["items"], "/health": {"ok": True, "inventory": "jetson", "backend": "ok"}, "/shopping": state["shopping"], "/alerts": state["low"], "/people": state["people"], "/around": state["around"], "/music": state["music"], "/music/connect": state["join"], "/music/cover": state["cover"],
                    "/people/4": THINGS, "/people/5": [], "/people/6": [], "/voices": VOICES, "/questions": state["questions"], "/tastes/4": state["tastes"], "/tastes/0": [], "/people/4/about": state["about"], "/people/4/chat": chat(),
                    "/apps": [{"id": "zepto", "name": "Zepto", "on": True, "ready": True},
                              {"id": "instamart", "name": "Swiggy Instamart", "on": False, "ready": False}]}[self.path])

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        state["posted"].append((self.path, body))
        if self.path == "/voices/try":
            return self.reply(b"RIFFtry")
        if self.path == state["refuse"]:
            return self.reply(None)
        if self.path == "/people" and state.get("new"):
            state["people"] = state["people"] + [state["new"]]
            return self.reply({"id": state["new"]["id"]})
        if self.path.startswith("/people/4/chat") or self.path == "/voice/7/confirm" and state["chat"]:
            time.sleep(0.05)
            return self.reply(state["chat"].pop(0))
        if self.path.startswith("/reset/"):
            time.sleep(0.1)
            code, answer = state["reset"].pop(0)
            return self.reply(answer, code)
        if self.path == "/lyrics":
            return self.reply({"lines": state.get("lyrics", [])})
        if self.path == "/music/connect":
            return self.reply({"url": "https://192.168.1.9:8443/spotify#abcdefghijklmnopqrstuvwx"})
        if self.path == "/place":
            return self.reply({"name": "Pune", "region": "Maharashtra"})
        if self.path == "/plan":
            time.sleep(0.2)
            return self.reply(PLAN)
        if self.path.endswith("/search"):
            return self.reply([{"key": k, "name": n, "price": 45, "pack": "400 g", "rating": g} for k, n, g in (
                ("br", "Britannia Brown Bread", 4.3), ("mo", "Modern Brown Bread", None))])
        if self.path.endswith("/adjust") and state.get("ask"):
            state["questions"] = [state.pop("ask")]
            return self.reply({"ok": True, "question": state["questions"][0]["text"]})
        if self.path.startswith("/questions/"):
            state["questions"] = []
        if self.path == "/voice":
            time.sleep(state.get("slow", 0))
        self.reply(state["answers"].pop(0) if self.path in ("/voice", "/voice/text")
                   else {"reply": "Done.", "ok": True, "speech": "d1"})

    def reply(self, value, code=200):
        data = value if isinstance(value, bytes) else json.dumps(value if value is not None else {"error": "Not found"}).encode()
        self.send_response(404 if value is None else code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8080), Api).serve_forever, daemon=True).start()
pi = {"calls": [], "health": {"temperature": 71.2, "uptime": 9000, "memory": 541, "low_power": True, "internet": True},
      "log": [{"time": "12:00:%02d" % (n % 60), "who": "voice", "text": "Line %d" % n, "level": ""} for n in range(60)]
      + [{"time": "12:01:00", "who": "kernel", "text": "Bluetooth: hci0: command tx timeout " + "and more " * 40, "level": "bad"}]}
sound = {"speech": 0, "starts": 0, "on": False, "heard": 0.8, "log": [], "stop": threading.Event(), "length": 0.2}


def host(action, wait=30, **values):
    if action == "wake_wait":
        time.sleep(1)
        return {"on": True, "state": "listening", "message": "", "calls": 0, "speech_on": sound["on"]}
    if action == "voice_level":
        return {"level": sound["heard"], "levels": [sound["heard"]] * 40, "peak": sound["heard"]}
    if action in ("logs", "look_set", "look_get", "device_health", "wifi_state", "wifi_list", "bluetooth_state"):
        pi["calls"].append((action, values))
        return {"logs": {"lines": pi["log"]}, "look_get": {"scene": "dusk"}, "device_health": pi["health"],
                "wifi_state": {"network": "Home", "address": "192.168.1.9"}, "bluetooth_state": {"devices": pi.get("devices", [])},
                "wifi_list": {"network": "Home", "address": "192.168.1.9", "networks": [
                    {"name": "Home", "signal": 80, "locked": True}, {"name": "Cafe", "signal": 40, "locked": False}]}}.get(action, {})
    if action == "music_state":
        return dict(pi.get("music", {"step": "missing"}))
    if action == "music_press":
        pi["calls"].append((action, values))
    if action == "music_cover":
        return {"picture": base64.b64encode(state["cover"]).decode()}
    if action in ("voice_start", "speech_play", "speech_stop"):
        sound["log"].append(action if action != "speech_play" else base64.b64decode(values["audio"])[4:].decode())
    if action == "speech_play":
        sound["stop"].clear()
        return {"played": not sound["stop"].wait(sound["length"])}
    if action == "speech_stop":
        sound["stop"].set()
    if action == "speech_set":
        sound["on"] = values["on"]
        return {"speech_on": values["on"]}
    if action == "voice_start":
        sound["starts"] += 1
    if action == "voice_finish":
        time.sleep(0.3)
        if sound["speech"] <= 0:
            raise app.ApiError("I didn't hear anything. Try again.")
        sound["speech"] -= 1
        return {"audio": base64.b64encode(b"RIFF").decode()}
    return {}


app.host = host
labels, texts = {}, []
NAV_X = app.PAGE_X


class Screen(app.App):
    def pressable(self, rect, label, *a, **k):
        labels[label] = pygame.Rect(rect)
        return super().pressable(rect, label, *a, **k)

    def text(self, s, *a, **k):
        texts.append(s)
        super().text(s, *a, **k)


s = Screen()
s.splash_until, s.calm = 0, True  # calm: pages change at once


def draw():
    labels.clear()
    texts.clear()
    s.draw()


def until(check, seconds=8):
    end = time.time() + seconds
    while not check():
        for event in pygame.event.get():
            s.handle(event)
        draw()
        assert time.time() < end, (s.page, s.person, s.people, s.talk, s.toast)
        time.sleep(0.01)


def shot(name):
    draw()
    pygame.image.save(s.screen, "/out/%s.png" % name)


def tap(label):
    draw()
    s.tap(labels[label].center)


def hey(speech, *answers):
    state["answers"], sound["speech"], sound["starts"] = list(answers), speech, 0
    s.start_talk(called=True)


s.jobs.put(None)  # as run() does at the start
until(lambda: s.low)
s.go("Home")
shot("home_low")
assert "Running low" in texts and "See all" in texts and texts.count("On the list") == 2
assert [t for t in texts if t.startswith("Milk ")] == ["Milk 0", "Milk 1", "Milk 2", "Milk 3"]
state["items"] = ITEMS[5:]
s.jobs.put(None)
until(lambda: len(s.items) == 1)
shot("home_low_only")
state["low"] = None  # an older backend, or the Pi's own inventory
state["items"] = ITEMS
s.jobs.put(None)
until(lambda: not s.low)
shot("home_old")
assert s.online and "Running low" not in texts and "Milk 4" in texts

rows = [ITEMS[5], dict(ITEMS[5], name="Prateek's Dove Soap", owner_id=5), dict(ITEMS[0], quantity=3)]
state["items"] = rows
s.jobs.put(None)
until(lambda: len(s.items) == 3)
s.go("Inventory")
shot("inventory_people")
for row in range(3):
    for x in (NAV_X + 546, NAV_X + 798):  # - and +
        s.tap((x, 218 + 84 * row))
until(lambda: len(state["posted"]) == 6)
assert [(path, json.loads(body).get("owner_id", "shared"), json.loads(body)["delta"]) for path, body in state["posted"]] == [
    ("/items/9/adjust", 4, -1), ("/items/9/adjust", 4, 1), ("/items/9/adjust", 5, -1), ("/items/9/adjust", 5, 1),
    ("/items/0/adjust", "shared", -1), ("/items/0/adjust", "shared", 1)], state["posted"]

whose = answer("Whose Dove Soap is it? Prateek or Raj?", asks=True)
sure = answer("Add 1 pcs of Dove Soap for Raj? Say yes or no.", pending=True, text="Raj's")
done = answer("Added 1 pcs of Dove Soap for Raj.", text="haan")
hey(3, whose, sure, done)
until(lambda: s.talk.get("hearing") == "Listening for your answer")
shot("talk_whose")
until(lambda: s.talk.get("hearing") == "Listening for yes or no")
until(lambda: s.turn is None)
assert s.talk["reply"] == done["reply"] and sound["starts"] == 2

hey(1, whose)  # nobody answers
until(lambda: s.turn is None and s.talk["state"] == "answer")
assert s.talk["asks"] and sound["starts"] == 1
shot("talk_silent")
assert "Tap Talk and answer." in texts

state["answers"], sound["speech"], sound["starts"] = [whose], 1, 0  # tapped: it listens for the answer too
tap("Talk")  # Talk
until(lambda: s.turn is None)
assert s.talk["asks"] and sound["starts"] == 2

hey(1, answer(CHECK, pending=True, text="Raj's soap is finished"))
until(lambda: s.turn is None and s.talk["state"] == "answer")
shot("talk_check")
assert any(t.endswith("Say yes or no.") for t in texts), "the whole question must fit"
tap("Yes, do it")
until(lambda: s.talk.get("reply") == "Done.")
hey(99, *[whose] * 12)  # never goes round for ever
until(lambda: s.turn is None and s.talk["state"] == "answer")
assert sound["starts"] == app.ROUNDS == 8

# small talk goes on by itself, and silence ends it without a complaint
s.toast_until = 0
hey(2, answer("Haan, bolo?", asks=True, text="Sara"), answer("Busy day! How was yours?", asks=True, text="how are you"))
until(lambda: s.turn is None and s.talk["state"] == "answer")
assert s.talk["reply"].startswith("Busy day") and sound["starts"] == 2 and time.monotonic() > s.toast_until

# a longer answer: a card that scrolls, with the way back and Undo still there
STEPS = "\n".join("{}. {}".format(n + 1, step) for n, step in enumerate(["Wash the dal well and soak it for twenty minutes, until the water runs clear and the grains look a little swollen", "Boil it with turmeric and salt", "जीरा और लहसुन का तड़का लगाओ"] * 7))
hey(1, answer("Dal tadka, easy one. The steps are on the screen.", text="दाल कैसे बनाते हैं?", details=STEPS))
until(lambda: s.turn is None and s.talk["state"] == "answer")
shot("talk_details")
assert s.reach > 200 and s.offset == 0 and any("Wash the dal" in t for t in texts), s.reach
s.finger_down((700, 600)), s.finger_move((700, 500)), s.finger_move((700, 300)), time.sleep(0.15), s.finger_up((700, 300))
draw()
assert s.offset > 150, s.offset
shot("talk_details_down")
hey(1, answer("Added dal. Want the recipe again?", text="add dal", details=STEPS + "\n", asks=True, changed=True))
until(lambda: s.turn is None and s.talk["state"] == "answer")
shot("talk_details_undo")
assert s.offset == 0 and "Undo the last command" in labels and "Tap Talk and answer." in texts
hey(1, answer("The milk is over.", text="दूध खत्म हो गया"))
until(lambda: s.turn is None and s.talk["state"] == "answer")
shot("talk_hindi")

# an either-or question: three buttons, each with its own meaning
either = dict(answer("Juice is shared by everyone. Should it be just Raj's? Say yes or no.", pending=True, text="juice for Raj"),
              yes_means="keep Tropicana Orange Juice as Raj's", no_means="add Tropicana Orange Juice to the shared stock")
for label, path in (("Keep Tropicana Orange Juice as Raj's", "confirm"), ("Cancel", "drop"),
                    ("Add Tropicana Orange Juice to the shared stock", "cancel")):
    hey(1, either)
    until(lambda: s.turn is None and s.talk["state"] == "answer")
    if path == "confirm":
        shot("talk_either")
    assert "Yes, do it" not in labels
    tap(label)
    until(lambda: s.talk.get("reply") == "Done.")
    assert state["posted"][-1][0] == "/voice/7/" + path

# reading out: first the text, then the voice, and only then the microphone
sound.update(on=True, log=[])
until(lambda: s.wake_word.get("speech_on"))
hey(2, dict(whose, speech="q1"), dict(sure, speech="q2"))
until(lambda: s.talk.get("hearing") == app.READING and "Whose Dove Soap is it? Prateek or Raj?" in texts)
until(lambda: s.turn is None and s.voice is None and s.talk["state"] == "answer")
assert sound["log"] == ["q1", "voice_start", "q2", "voice_start"], sound["log"]  # q2 is not said twice
sound.update(log=[], length=5)
tap("Yes, do it")
until(lambda: "d1" in sound["log"] and s.turn is None)
state["answers"], sound["speech"] = [dict(done, speech=None)], 1
start = time.time()
tap("Talk")  # Talk stops the voice at once
until(lambda: s.turn is None and s.talk.get("reply") == done["reply"])
assert "speech_stop" in sound["log"] and "voice_start" in sound["log"] and time.time() - start < 3, sound["log"]
hey(2, dict(sure, speech="q3"))
until(lambda: "q3" in sound["log"] and s.talk.get("hearing") == app.READING)
state["answers"] = [dict(done, speech=None)]
tap("Talk")  # also in the middle of a question
until(lambda: s.turn is None and s.talk.get("reply") == done["reply"])
hey(1, dict(done, speech="q4"))
until(lambda: "q4" in sound["log"] and s.turn is None)
s.go("Home")
until(lambda: sound["stop"].is_set() and s.voice is None)
sound.update(length=0.1)

# people
s.go("People")
s.jobs.put(None)
until(lambda: "Nobody yet. Add the people who live here." in texts)
rows[0]["product"] = rows[1]["product"] = "Dove Soap"
state["people"] = PEOPLE
s.jobs.put(None)
until(lambda: len(s.people) == 2)
shot("people")
assert texts.count("Dove Soap") == 2 and {"People", "Raj Sharma", "RS", "Prateek", "P"} <= set(texts)
s.open_person(PEOPLE[0])
until(lambda: s.things)
shot("person")
assert {"About 12 days left", "About 1 day left", "Uses about 1 every 3 weeks", "Out"} <= set(texts)
s.open_person(PEOPLE[1])
until(lambda: s.things == [])
shot("person_empty")
last = lambda: (state["posted"][-1][0], json.loads(state["posted"][-1][1]))
tap("Rename")
shot("name")
assert s.names == ["Prateek", ""] and s.part == 1, "only the last name is missing"
tap("Save")
assert s.toast == "Type the last name too." and s.page == "Name"
tap("First name")
for _ in range(7):
    tap("Delete")
for key in ("a", "n", "a", "Space", "k"):  # the space goes on to the last name
    tap(key)
assert s.names == ["Ana", "K"]
shot("name_both")
ana = {"id": 5, "name": "Ana K", "first": "Ana", "last": "K", "short": "Ana"}
state["people"] = [PEOPLE[0], ana]
tap("Save")
until(lambda: s.page == "Person" and s.person["name"] == "Ana K")
assert last() == ("/people/5/rename", {"first": "Ana", "last": "K"})
tap("Delete")
tap("Raj")
shot("remove")
assert last()[0] != "/people/5/delete" and any("still remember" in line for line in texts), texts
tap("Delete Ana")
until(lambda: last() == ("/people/5/delete", {"give_to": 4}))
assert s.page == "People"
state["people"] = PEOPLE
s.jobs.put(None)
until(lambda: len(s.people) == 2 and s.people[1]["name"] == "Prateek")
tap("Add a person")
shot("name_new")
tap("Save")
assert s.toast == "Type the first name."
tap("x")
tap("Space")
tap("y")
tap("Delete")
tap("Delete")  # from an empty last name back to the first
assert s.names == ["", ""] and s.part == 0
for key in ("x", "Space", "y"):
    tap(key)
tap("Save")
until(lambda: s.page == "People" and last() == ("/people", {"first": "X", "last": "Y"}))

# whose, on the Add page; and an item's own page
s.go("Inventory")
tap("Add an item")
tap("c")
tap("Prateek")
shot("add")
tap("Save")
until(lambda: s.page == "Inventory")
assert last()[0] == "/items" and last()[1]["owner"] == 5
state["items"] = rows + [{"id": 9, "name": "Dove Soap", "product": "Dove Soap", "category": "Household", "unit": "pcs",
                          "quantity": 1, "expires_on": None, "on_list": False, "personal": True, "owner_id": None}]
s.jobs.put(None)
until(lambda: len(s.items) == 4)
s.tap((NAV_X + 100, 218))
assert s.page == "Item"
shot("item")
assert {"Raj", "Prateek", "Nobody's yet"} <= set(texts)
state["answers"] = [dict(sure, speech=None)]
tap("Prateek")
until(lambda: s.talk.get("pending"))
assert last() == ("/voice/text", {"text": "Dove Soap is personal, the one in stock is Prateek's"})
s.go("Inventory")
assert s.page == "Inventory"
draw()
s.tap((NAV_X + 100, 218 + 84 * 2))
shot("item_shared")
tap("Each person has their own")
until(lambda: last() == ("/items/0/share", {"personal": True}))

# filters
today = time.strftime("%Y-%m-%d")
def thing(n, name, kind, count, day=None, **more):
    return dict({"id": n, "name": name, "category": kind, "unit": "pcs", "quantity": count, "expires_on": day, "on_list": False}, **more)
own = lambda who: {"personal": True, "owner_id": who, "product": "Soap"}
state["items"] = [thing(20, "Apples", "Fruit", 3, today), thing(21, "Beer", "Drinks", 0), thing(22, "Milk", "Dairy", 1),
                  thing(23, "Raj's Soap", "Household", 2, **own(4)), thing(23, "Prateek's Soap", "Household", 1, **own(5)),
                  thing(23, "Soap", "Household", 1, **own(None))]
state["low"] = [{"product_id": 22, "message": "Milk", "out": False, "on_list": False, "where": "", "owner_id": None},
                {"product_id": 23, "message": "Soap", "out": False, "on_list": False, "where": "", "owner_id": 5}]
state["shopping"] = [{"id": 1, "product_id": 23, "name": "Soap (for Raj)", "category": "Household", "type": "Household", "owner_id": 4},
                     {"id": 2, "product_id": 22, "name": "Milk", "category": "Dairy", "type": "Dairy", "owner_id": None},
                     {"id": 3, "product_id": None, "name": "Bananas", "category": "3 pcs", "type": "Other", "owner_id": None}]
s.jobs.put(None)
until(lambda: len(s.shopping) == 3 and len(s.items) == 6)


def listed(rows):
    draw()
    return [t for t in texts if t in [r["name"] for r in rows]]


def pick(name, value):
    draw()
    tap(next(b for b in labels if b.startswith(name + ": ")))
    tap(value)


s.go("Inventory")
for name, value, expected in (
        ("Whose", "Raj", ["Raj's Soap"]), ("Whose", "Shared", ["Apples", "Beer", "Milk"]), ("Whose", "Nobody's yet", ["Soap"]),
        ("Whose", "All", [i["name"] for i in state["items"]]), ("Type", "Household", ["Raj's Soap", "Prateek's Soap", "Soap"]),
        ("Show", "Running low", ["Prateek's Soap"]), ("Type", "All", ["Milk", "Prateek's Soap"]),
        ("Show", "Run out", ["Beer"]), ("Show", "Use soon", ["Apples"]), ("Whose", "Prateek", [])):
    pick(name, value)
    assert listed(state["items"]) == expected, (name, value, listed(state["items"]))
assert "Nothing matches these filters." in texts and "0 of 6" in texts
tap("Clear")
assert len(listed(state["items"])) == 6 and "Clear" not in labels
tap("Whose: All")
shot("filter_choose")
tap("Raj")
shot("filter_raj")
s.tap((NAV_X + 100, 218))
assert s.page == "Item"
tap("Back")
assert listed(state["items"]) == ["Raj's Soap"], "still filtered after looking at an item"
s.go("Shopping")
assert len(listed(state["shopping"])) == 3 and not any(b.startswith("Show") for b in labels)
pick("Whose", "Raj")
assert listed(state["shopping"]) == ["Soap (for Raj)"]
pick("Whose", "Shared")
pick("Type", "Other")
shot("filter_shopping")
assert listed(state["shopping"]) == ["Bananas"]
s.people = []  # an older backend: nothing to choose, and nothing stays hidden
s.clear_filters()
draw()
assert not any(b.startswith("Whose") for b in labels) and len(listed(state["shopping"])) == 3

# scrolling, from raw touch events to the list
import panel  # noqa: E402
reader = panel.TouchReader((1279, 799), (1280, 800))
KINDS = {"down": s.finger_down, "move": s.finger_move, "up": s.finger_up}


def touch(*events):
    """Each event: (x, y), or None when the finger lifts."""
    seen = []
    for pos in events:
        raw = [(3, 0, pos[0]), (3, 1, pos[1]), (1, 0x14A, 1)] if pos else [(1, 0x14A, 0)]
        for one in raw + [(0, 0, 0)]:
            told = reader.feed(*one)
            if told:
                seen.append(told[0])
                KINDS[told[0]](told[1])
                draw()
    return seen


state["items"] = [thing(100 + n, "Item %02d" % n, "Fruit", 5) for n in range(20)]
s.jobs.put(None)
s.go("Inventory")
until(lambda: len(s.items) == 20)
visible = lambda: [t for t in texts if t.startswith("Item ")]
assert visible()[0] == "Item 00" and "Item 08" not in visible() and "Next" not in labels
posted = len(state["posted"])
assert touch((600, 700), (600, 698)) == ["down", "move"] and s.offset == 0  # a trembling finger doesn't scroll
assert touch((600, 600), (600, 518), None) == ["move", "move", "up"]
s.speed = 0
draw()
assert s.offset == 168 and visible()[0] == "Item 02", (s.offset, visible())
shot("scrolled")
plus = (NAV_X + 798, 218)
time.sleep(0.2)
assert len(state["posted"]) == posted, "scrolling must not press buttons"
touch(plus, None)  # the first row on screen is now the third item
until(lambda: len(state["posted"]) == posted + 1)
assert last()[0] == "/items/102/adjust", last()
touch((600, 700), (600, 600), (600, 400), None)
assert s.speed > 0
moving = s.offset
s.glide(0.05)
assert s.offset > moving and s.speed > 0
draw()
touch(plus, None)  # only stops it
time.sleep(0.2)
assert s.speed == 0 and len(state["posted"]) == posted + 1
for _ in range(8):
    touch((600, 760), (600, 200), None)
s.speed = 0
draw()
assert s.offset == s.reach and visible()[-1] == "Item 19"
shot("scrolled_end")
bottom = max(rect.bottom for rect, _ in s.hits if rect.x > NAV_X + 300 and rect.y > 180)
assert bottom <= 784
s.tap((NAV_X + 820, 100))  # nothing there; the filters above the list still work at once
touch(labels["Type: All"].center)
assert s.choosing == "Type"
touch(None)
s.go("Shopping")
assert s.offset == 0
start = time.time()
s.go("Inventory")
for n in range(60):
    s.offset = n * 10
    s.draw()
print("one picture takes %.0f ms here" % ((time.time() - start) / 60 * 1000))
state["items"] = state["items"][:3]
s.jobs.put(None)
until(lambda: len(s.items) == 3)
assert s.offset == 0 and s.reach == 0
for x in ("press", "lift"):  # a short list: buttons work on touch, as elsewhere
    before = len(state["posted"])
    touch(plus if x == "press" else None)
    until(lambda: len(state["posted"]) == before + (x == "press"))

# the keyboard: a pressed key lights up while it is held, and a moment longer
state["people"] = PEOPLE
s.jobs.put(None)
until(lambda: len(s.people) == 2)
tap("Add an item")
draw()
key = labels["m"].center
is_lit = lambda at: s.screen.get_at((at[0] - 38, at[1]))[:3] == app.ACCENT
assert not is_lit(key)
touch(key)
assert is_lit(key) and s.pause <= 180 and s.form["name"] == "M"
time.sleep(0.25)
draw()
assert is_lit(key), "still held"
shot("add_key")
touch(None)
draw()
assert not is_lit(key) and s.form["name"] == "M"
touch(key, None)
draw()
assert is_lit(key), "a quick tap must be seen too"
time.sleep(0.2)
draw()
assert not is_lit(key)
tap("Delete")
tap("i")
assert s.form["name"] == "Mi" and s.form["category"] == "Vegetables"
for k in ("l", "k"):
    tap(k)
assert s.form["category"] == "Dairy", "the type follows the name"
shot("add_milk")
tap("Snacks")
tap("Space")
assert s.form["category"] == "Snacks", "until a person chooses it"
tap("123")
shot("add_numbers")
for k in "25%":
    if k in labels:
        tap(k)
tap("#+=")
shot("add_symbols")
for k in ("%", "&"):
    tap(k)
tap("ABC")
tap("Z")
assert s.form["name"] == "Milk 25%&Z", s.form["name"]
for layout in ("abc", "ABC", "123", "#+="):  # nothing on the page may overlap
    s.keys = layout
    draw()
    rects = [rect for rect, _ in s.hits if rect.x > app.RAIL]
    assert not any(a.colliderect(b) for n, a in enumerate(rects) for b in rects[:n]), layout
    assert all(rect.bottom <= 800 and rect.right <= 1280 for rect in rects), layout
# pictures: tapped before typing, one fills in the name and type
s.add_by_hand()
draw()
assert s.keys == "abc"
first = (NAV_X + 116 + 47, 336)
s.tap(first)
assert (s.form["name"], s.form["category"], s.form["emoji"]) == ("Potatoes", "Vegetables", "🥔")
draw()
s.tap((first[0] + 101, first[1]))
assert (s.form["name"], s.form["emoji"]) == ("Onions", "🧅"), "a second picture changes its mind"
s.hop = "🧅", time.monotonic() - 0.2
draw()
assert s.pause == 40, "it moves"
s.hop, s.lit = ("🧅", time.monotonic() - 1.5), None
draw()
assert 1000 >= s.pause > 900, "then rests, to spare the Pi"
tap("Save")
until(lambda: s.page == "Inventory")
assert last()[1]["emoji"] == "🧅" and last()[1]["name"] == "Onions"
state["items"] = [dict(state["items"][0], emoji="🍪"), dict(state["items"][1], emoji="🦄"), state["items"][2]]
s.jobs.put(None)
until(lambda: s.items[0].get("emoji"))
shot("pictures")
s.tap((NAV_X + 100, 218))
draw()
s.tap((first[0], 582))
until(lambda: last()[0].endswith("/emoji"))
shot("item_picture")
assert last()[0] == "/items/100/emoji" and last()[1]["emoji"] == "🍎"

# the voice page
s.unlocked = True
s.go("Developer")
tap("Bluetooth")
until(lambda: not s.busy)
shot("sound")
tap("SARA's voice")
until(lambda: s.voices and not s.busy)
shot("voice")
assert "Not ready on the Jetson" in texts
tap("Read answers out is on")
until(lambda: "Read answers out is off" in labels and not s.busy)
s.tap((NAV_X + 1128 - 100, 204 + 84 + 38))
until(lambda: last() == ("/voices", {"voice": "sara-hindi"}) and not s.busy)
s.tap((NAV_X + 1128 - 330, 204 + 84 + 38))
until(lambda: "try" in sound["log"] and not s.busy)

def apart():  # nothing may overlap or stick out
    draw()
    rects = [rect for rect, _ in s.hits if rect.x > app.RAIL]
    assert not any(a.colliderect(b) for n, a in enumerate(rects) for b in rects[:n]), s.page
    assert all(rect.bottom <= 800 and rect.right <= 1280 for rect in rects), s.page


# undo: from the Talk page, and after a command that changed something
s.drop_talk()
s.go("Talk")
shot("talk_undo")
state["answers"] = []
tap("Undo the last command")
until(lambda: s.talk.get("reply") == "Done." and s.turn is None)
assert last()[0] == "/undo"
hey(1, dict(done, changed=True))
until(lambda: s.turn is None and s.talk["state"] == "answer")
draw()
assert "Undo the last command" in labels
hey(1, dict(sure, changed=False))
until(lambda: s.turn is None and s.talk["state"] == "answer")
draw()
assert "Undo the last command" not in labels
s.drop_talk()

# a yes or no after tapping Talk: SARA listens for it, and nothing covers the buttons
question = dict(answer("Add Dheeraj to the household? Say yes or no.", pending=True), changed=True)
sound["speech"], sound["starts"], state["answers"] = 2, 0, [dict(question), done]
s.start_talk()
until(lambda: s.talk.get("hearing", "").startswith("Listening for yes"))
apart()
assert "Undo the last command" not in labels and "Yes, do it" in labels
until(lambda: s.turn is None and s.talk["state"] == "answer")
assert sound["starts"] == 2 and s.talk["reply"] == done["reply"]
sound["speech"], state["answers"] = 1, [dict(question)]  # nobody answers
s.start_talk()
until(lambda: s.turn is None and s.talk["state"] == "answer")
apart()
shot("yes_no")
assert s.toast.startswith("I didn't hear") and "Undo the last command" not in labels
s.show_toast("")
shot("yes_no_later")
assert "Or tap Talk and say yes or no." in texts
tap("Yes, do it")
until(lambda: state["posted"][-1][0] == "/voice/7/confirm" and s.turn is None)

# "Hey Sara" while SARA is still working something out: the new command wins, and the microphone is left alone
state["slow"], state["answers"], sound["speech"] = 1.5, [answer("The old answer.")], 1
s.start_talk()
until(lambda: s.talk["state"] == "thinking")
old, sound["log"] = s.turn, []
hey(1, answer("The old answer."), done)
assert s.turn is not old and old.is_set() and s.talk["state"] == "listening"
until(lambda: s.turn is None and s.talk["state"] == "answer", 12)
assert s.talk["reply"] == done["reply"] and "voice_start" not in sound["log"], (s.talk, sound["log"])
state["slow"], s.busy = 0, "Checking Bluetooth"  # nor does a busy screen lose it
hey(1, done)
assert s.turn
s.busy = ""
until(lambda: s.turn is None and s.talk["state"] == "answer")
s.wake_word = dict(s.wake_word, state="problem")
draw()
assert "No mic" in texts
s.wake_word = dict(s.wake_word, state="listening")

# the buying plan
state["shopping"] = [{"id": 1, "product_id": 7, "name": "Brown Bread", "category": "Grains", "type": "Grains", "owner_id": None}]
s.go("Shopping")
s.jobs.put(None)
until(lambda: s.shopping)
apart()
shot("shopping")
tap("Cheapest way to buy")
draw()
assert "Comparing today's prices. This can take a minute or two." in texts
until(lambda: s.loaded["plan"])
apart()
shot("plan")
assert last() == ("/plan", {"refresh": False})
assert "Check the label: couldn't confirm it has no peanuts (Raj)" in texts, "an allergy warning is on the plan itself"
assert {"₹161", "about ₹30", "2 × Amul Taaza Toned Milk, 1 L", "₹1,068.5", "Items ₹113, delivery fee free (was ₹35), packaging fee ₹13"} <= set(texts), texts
s.open_why(PLAN["groups"][0]["items"][0])
apart()
shot("plan_why")
assert "Harvest Gold Brown Bread on Zepto: Raj hates Harvest Gold" in texts
tap("Not this one")
until(lambda: s.loaded["offers"])
apart()
shot("plan_pick")
assert last() == ("/apps/zepto/search", {"q": "Brown Bread"}) and "Picked now" in labels
tap("Use this")
until(lambda: s.page == "Plan" and s.loaded["plan"])
assert state["posted"][-2][0] == "/apps/zepto/choice" and json.loads(state["posted"][-2][1]) == {"product_id": 7, "key": "mo"}
tap("New prices")
until(lambda: s.loaded["plan"])
assert last() == ("/plan", {"refresh": True})
s.open_why(PLAN["missing"][0])
draw()
assert "Not this one" not in labels
tap("Back")
tap("Shops")
until(lambda: s.loaded["apps"])
apart()
shot("apps")
tap("Off")  # not set up: can't be switched on
assert last()[0] == "/plan"
tap("On")
until(lambda: last() == ("/apps/zepto", {"on": False}) and s.loaded["apps"])
state["refuse"] = "/plan"
s.open_plan()
until(lambda: isinstance(s.loaded["plan"], app.ApiError))
draw()
assert "Not found" in texts and "New prices" in labels

# tastes
s.go("People")
apart()
tap("Everyone's tastes")
until(lambda: s.loaded["tastes"] == [])
shot("tastes_none")
s.open_person(PEOPLE[0])
apart()
tap("Tastes")
until(lambda: s.loaded["tastes"])
apart()
shot("tastes")
before = len(state["posted"])
s.tap((NAV_X + 1020, 116 + 38))  # an allergy asks first
shot("tastes_sure")
assert "Yes, remove" in labels and len(state["posted"]) == before
tap("Yes, remove")
until(lambda: last()[0] == "/tastes/rule/1/delete" and s.loaded["tastes"])
tap("Add")
for layout in ("abc", "ABC", "123", "#+="):
    s.keys = layout
    apart()
s.keys = "abc"
tap("Save")
assert s.toast == "Type a name first."
for key in "nuts":
    tap(key)
tap("Save")
assert s.toast.startswith("Choose one")
tap("Allergic to")
shot("taste")
tap("Save")
until(lambda: s.page == "Tastes")
assert [json.loads(b) for p, b in state["posted"] if p == "/tastes/4"] == [{"rule": "Nuts", "strict": True}]
tap("Add")
tap("a")
tap("Loves")
tap("Save")
until(lambda: s.page == "Tastes")
tap("Add")
tap("Jain")
until(lambda: s.page == "Tastes")
assert [json.loads(b) for p, b in state["posted"] if p == "/tastes/4"][1:] == [{"about": "A", "liking": 2}, {"rule": "Jain", "strict": False}]
tap("Add")
state["refuse"] = "/tastes/4"
tap("Vegan")
until(lambda: s.toast == "Not found")
assert s.page == "Taste", "what was typed stays when it isn't saved"
state["refuse"] = None

# "how did you like it?" comes up when the first pack is finished, and waits on the Home page
state["ask"] = {"id": 3, "text": "How did you like the new Colgate Strong Teeth Toothpaste?", "person": ""}
s.go("Inventory")
draw()
s.tap((NAV_X + 546, 218))
until(lambda: s.page == "Question")
apart()
shot("question")
s.go("Home")
apart()
shot("home_question")
tap(state["questions"][0]["text"])
tap("Didn't like it")
until(lambda: last() == ("/questions/3", {"liking": -1}) and s.page == "Home" and not s.questions)

# running low: everything, with a better buy
state["low"] = [dict(LOW[0], suggestion="Try Sensodyne Toothpaste instead (Everyone loves it): ₹1,400/kg at Zepto last time."), dict(LOW[1], owner_id=4)] + LOW[2:]
s.jobs.put(None)
until(lambda: len(s.low) == 4)
draw()
tap("Running low")
assert s.page == "Low"
apart()
shot("low")
s.tap((NAV_X + 1020, 116 + 84 + 38))
until(lambda: last() == ("/shopping", {"product_id": 1, "owner_id": 4}))

# a new person's page opens when they are added, with "Get to know" on it
state["new"] = {"id": 6, "name": "Mina Das", "first": "Mina", "last": "Das", "short": "Mina"}
s.go("People")
tap("Add a person")
for key in ("m", "Space", "d"):
    tap(key)
tap("Save")
until(lambda: s.page == "Person" and s.person["name"] == "Mina Das")
until(lambda: s.things == [])
apart()
shot("person_new")
assert "Get to know" in labels
state["new"], state["people"] = None, PEOPLE

# getting to know Raj: tapping, typing, a diet rule with yes or no, skipping, the end
NOTED = ["studies engineering", "college 9 to 5 on weekdays", "loves rajma chawal", "vegetarian"]
state["chat"] = [chat("Let's get to know you a little, Raj. " + FIRST + " You can say skip, or stop, any time.")]
s.open_person(PEOPLE[0])
until(lambda: s.things)
apart()
shot("person")
tap("Get to know")
apart()  # while it is on its way
assert "Speak" not in labels
until(lambda: s.turn is None and "asked_at" in s.talk)
apart()
shot("chat")
assert last()[0] == "/people/4/chat" and "Question 1 of 8" in texts and any("kept on the Jetson" in t for t in texts)
tap("Type")
for layout in ("abc", "ABC", "123", "#+="):
    s.keys = layout
    apart()
s.keys = "abc"
tap("Save")
assert s.toast == "Type something first." and s.page == "Write"
for key in "study":
    tap(key)
shot("chat_type")
tap("Cancel")  # the question comes back
until(lambda: s.page == "Talk" and s.turn is None and s.talk.get("chat"))
assert "Speak" in labels
state["chat"] = [chat("College life, busy days! Should I note that you are vegetarian? Say yes or no.", 2, NOTED[:2], pending=True)]
tap("Type")
tap("v")
tap("Save")
until(lambda: s.turn is None and s.talk.get("pending"))
apart()
shot("chat_yes")
assert last() == ("/people/4/chat/answer", {"text": "V"}) and "Yes" in labels and "Speak" not in labels
state["chat"] = [chat("Noted. Are you more of a tea person or a coffee person?", 3, NOTED)]
tap("Yes")
until(lambda: s.turn is None and "Question 3 of 8" in texts)
assert last()[0] == "/voice/7/confirm"
state["chat"] = [chat("Do you like cooking?", 4, NOTED)]
tap("Skip")
until(lambda: s.turn is None and "Question 4 of 8" in texts)
assert last() == ("/people/4/chat/answer", {"text": "skip"})

# SARA's own questions about a name
going = s.talk
for about, reply, press, said, others in (
        ("back", "Wait, Raj Sharma? Are you the Raj Sharma who was here before?", "Yes, that's me", "yes", {"No, I'm new here", "Speak", "Not now"}),
        ("last", "Added 1 L of Milk. By the way, Raj, sorry, I never asked your last name, so I don't mix you up with someone else. What is it?",
         "Not now", "skip", {"Type my last name", "Speak"})):
    s.talk = dict(going, reply=reply, chat=dict(going["chat"], about=about, asked=0, noted=[]))
    apart()
    shot("chat_" + about)
    assert "A quick question" in texts and others <= set(labels) and not {"Skip", "Stop here"} & set(labels), labels
    state["chat"] = [chat("Do you like cooking?", 4, NOTED)]
    tap(press)
    until(lambda: s.turn is None and "Question 4 of 8" in texts)
    assert last() == ("/people/4/chat/answer", {"text": said})

# speaking: SARA goes on listening after each answer, and stops when nobody speaks
sound["speech"], sound["starts"] = 2, 0
state["answers"] = [chat("Nice! What do you do on weekends?", 5, NOTED, text="yes on Sundays"),
                    chat("Badminton is great! What should I keep stocked?", 6, NOTED, text="badminton")]
tap("Speak")
until(lambda: s.talk.get("hearing", "").startswith("Listening"))
apart()
shot("chat_listening")
assert "Do you like cooking?" in texts, "the question stays while SARA listens"
until(lambda: s.turn is None and "Question 6 of 8" in texts)
assert sound["starts"] == 3 and "You said: badminton" in texts
tap("Speak")  # silence
until(lambda: s.turn is None and s.toast.startswith("I didn't hear"))
assert "Question 6 of 8" in texts
tap("Speak")
state["chat"] = [chat("Okay, let's stop here. Here's what I noted: " + "; ".join(NOTED) + ". If anything's wrong, just tell me.",
                      6, NOTED, going=False)]
tap("Stop here")  # also while SARA is listening
until(lambda: s.turn is None and "Close" in labels)
apart()
shot("chat_end")
assert last()[0] == "/people/4/chat/stop" and "Speak" not in labels

# "Hey Sara, get to know Raj": the whole chat hands-free, also past three questions
time.sleep(0.4)  # the pretend microphone finishes the recording that was stopped
hey(5, *[chat("Question number {}?".format(n), n, text="x") for n in range(1, 6)])
until(lambda: s.turn is None and "Question 5 of 8" in texts, 12)
state["chat"] = [{"reply": "Noted. Thanks, Raj!", "status": "done", "speech": None, "chat": None}]
s.talk.update(pending=True, asks=False)
tap("Yes")  # the last question had a yes or no
until(lambda: s.turn is None and "Close" in labels)

# about: what SARA knows, and the recordings
state["about"] = {"facts": [{"id": 1, "text": "Studies engineering"}, {"id": 2, "text": "Plays badminton on Sundays with friends from the office near the station"}], "recordings": 6}
tap("What SARA knows")
until(lambda: s.loaded["about"])
apart()
shot("about")
assert s.page == "About" and "6 recordings of their voice" in texts
before = len(state["posted"])
s.tap((NAV_X + 1020, 116 + 2 * 84 + 38))
shot("about_sure")
assert len(state["posted"]) == before
tap("Yes, delete")
until(lambda: last()[0] == "/people/4/recordings/delete" and s.loaded["about"])
tap("Add")
apart()
tap("t")
tap("Save")
until(lambda: s.page == "About")
assert ("/people/4/about", {"text": "T"}) in [(p, json.loads(b)) for p, b in state["posted"] if p == "/people/4/about"]

# the sleep screen: no menu, only what is worth a glance
day = lambda n: time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * n))
state["low"], state["items"] = LOW, ITEMS + [dict(ITEMS[0], id=77, name="Paneer", expires_on=day(3))]
state["around"] = {"weather": {"temperature": 24, "words": "Clear", "place": "Pune", "picture": "sun"}, "music": True, "events": [
    {"title": "Dentist", "at": day(1) + "T17:30", "whole": False}, {"title": "Raj's birthday", "at": day(2) + "T00:00", "whole": True}]}
art = pygame.Surface((300, 300))
for n in range(300):
    pygame.draw.line(art, (40 + n // 2, 90, 200 - n // 2), (0, n), (300, n))
pygame.draw.circle(art, (250, 220, 120), (190, 120), 60)
pygame.image.save(art, "/tmp/cover.png")
state["cover"] = open("/tmp/cover.png", "rb").read()
state["music"] = {"playing": True, "title": "Kun Faya Kun", "artist": "A. R. Rahman, Javed Ali", "cover": "c1", "at": 61000, "long": 471000,
                  "device": "Kitchen"}
s.jobs.put(None), s.ask_around()
until(lambda: s.low and len(s.items) == 7 and s.around.get("music"))
s.go("Sleep")
threading.Thread(target=s.ask_music, daemon=True).start()
until(lambda: s.cover and s.music.get("title"))
s.room_key = None
shot("sleep")
assert {"Alerts", "Coming up", "24°", "Clear", "Pune", "Dentist", "Tomorrow 17:30", "Raj's birthday", "Use up Paneer", "Kun Faya Kun"} <= set(texts), texts
assert not labels, "no menu and no buttons"
assert s.alerts()[0] == ("Milk 0", "Today", True) and len(s.upcoming(app.datetime.datetime.now())) == 3
for n in range(30):  # only small places are painted anew, and nothing is left behind
    draw()
    time.sleep(0.02)
moving = s.screen.copy()
places = s.draw_page("dusk", time.monotonic())
assert places is None or sum(r.w * r.h for r in places) < 1280 * 800 / 2
for scene in app.look.SCENES:
    s.scene = scene
    shot("sleep_" + scene)
s.scene = "dusk"
state["around"]["weather"] = {"temperature": 19, "words": "Rain", "place": "Pune", "picture": "rain"}
s.ask_around()
until(lambda: s.around["weather"]["picture"] == "rain")
shot("sleep_rain")
state["low"], state["items"] = [], []
s.jobs.put(None)
until(lambda: not s.items and not s.low)
s.around = {"weather": None, "events": None, "music": False}
s.room_key = None
shot("sleep_empty")
assert "Set your town for the weather" in texts
touch((200, 238), None)
assert s.page == "Write" and not s.unlocked, "the town can be typed without opening the Developer page"
s.go("Sleep")
draw()
assert {"All good at home", "Nothing planned"} <= set(texts)
state["low"], state["items"] = LOW, ITEMS
s.jobs.put(None), s.ask_around()
until(lambda: s.low and s.items and s.around.get("music"))

# swiping up brings SARA; a short pull falls back; a tap on nothing only hints
touch((640, 700), (640, 600))
draw()
assert 0.1 < s.lift < 0.15 and s.page == "Sleep"
shot("lift")
s.finger["trail"] = [(0, 600)]
touch(None)
until(lambda: not s.lift and not s.lift_stills)
assert s.page == "Sleep"
room, night, noon = s.room, app.datetime.datetime(2026, 12, 31, 23), app.datetime.datetime(2026, 12, 31, 12)
room.mood = None  # it may have woken by itself
for spot, sign, piece in (((540, 600), "felt", "heart0"), ((80, 600), "shaken", "leaf0"), ((300, 625), "flown", "butterfly"),
                          ((700, 600), "called", "train"), ((800, 420), "fled", "flock0"), ((640, 330), "rippled", "bulb0")):
    touch(spot, None)
    moment = getattr(room, sign)
    assert s.page == "Sleep" and time.monotonic() - (moment if isinstance(moment, float) else moment[-1]) < 1, sign
    assert piece in room.pieces(time.monotonic() + 0.8, False, False), piece
assert time.monotonic() - s.nudged > 1, "these answer by themselves"
shot("sleep_play")
before, drinks = room.kind, set()
touch((278, 550), None)
draw()
assert room.kind != before, "a tap brings another drink"
for hour in range(24):  # chai or coffee by day; after sunset the other drinks as well
    for skip in range(9):
        moment = night.replace(hour=hour)
        room.set_time(moment, [7.1, 18.15])
        room.skip = skip
        room.set_time(moment, [7.1, 18.15])
        assert 5 <= hour < 19 and room.kind in app.lofi.WARM_DRINKS or not 5 <= hour < 19, (hour, room.kind)
        drinks.add(room.kind)
        if hour == 22 and skip in (1, 2):
            assert room.kind in app.lofi.WARM_DRINKS, "chai and coffee are the first after a tap"
            assert "steam3" in room.pieces(5, False, False) and "flame" in room.pieces(5, False, False)
assert drinks == set(app.lofi.WARM_DRINKS + app.lofi.EVENING_DRINKS)
# the cat: another mood with every tap, cross after too many, and then asleep again
moods, before = set(), None
for n in range(200):
    room.pet(1000 + n * 4)
    assert room.mood != before and room.mood != "cross"
    before = room.mood
    moods.add(before)
assert moods == set(room.TAPPED)
for n in range(5):
    room.pet(5000 + n / 4)
assert room.mood == "cross"
room.pet(5002)
assert room.mood == "cross" and room.asleep(5010)
for mood, long in room.MOODS.items():
    room.feel(mood, 6000)
    for n in range(int(long * 10)):
        assert "zed0" not in room.pieces(6000 + n / 10, False, False), mood
    assert "zed0" in room.pieces(6000.1 + long, False, False), mood
room.shaken = room.felt = -99
# the sun and the moon go from left to right, highest in the middle
for hours in ((8, 10, 12, 14, 17), (19, 22, 0, 3, 5)):
    way = [app.lofi.on_arc(app.lofi.sky_place(app.lofi.scene_now(at, [7.1, 18.15]), at, [7.1, 18.15])) for at in (noon.replace(hour=h) for h in hours)]
    assert way == sorted(way) and min(y for _, y in way) == way[2][1] < way[0][1], way
assert [app.lofi.scene_now(noon.replace(hour=h)) for h in (3, 7, 12, 17, 21)] == ["night", "dawn", "day", "dusk", "night"]
s.room_key = None
touch((300, 740), None)
assert s.page == "Sleep" and time.monotonic() - s.nudged < 1
draw()
touch((640, 700), (640, 500), (640, 300), None)
until(lambda: s.page == "Talk")
assert s.talk["state"] == "idle" and sound["on"] is not None and not s.turn, "swiping never opens the microphone"

# only what moves is sent to the panel, and it comes out the same as the whole picture
class Panel:
    whole = parts = 0

    def show(self, pixels, _pitch):
        self.whole, self.pixels = self.whole + 1, bytearray(pixels)

    def show_part(self, surface, places):
        self.parts, pitch, new = self.parts + 1, surface.get_pitch(), surface.get_buffer().raw
        for x, y, w, h in places:
            for row in range(y, y + h):
                self.pixels[row * pitch + x * 2:row * pitch + (x + w) * 2] = new[row * pitch + x * 2:row * pitch + (x + w) * 2]


s.output, s.frame = Panel(), pygame.Surface((1280, 800), 0, 16, (0xF800, 0x07E0, 0x001F, 0))
s.drop_talk()
for page in ("Talk", "Sleep"):
    s.go(page)
    s.output.whole = s.output.parts = 0
    s.nudged = -9
    for n in range(25):
        s.toast = ""
        draw()
        if page == "Talk" and n == 5:
            s.ring_to = 1
    assert s.output.parts > 15 and s.output.whole < 8, (page, s.output.whole, s.output.parts)
    s.frame.blit(s.screen, (0, 0))
    assert s.output.pixels == s.frame.get_buffer().raw, page
s.output = None
s.go("Talk")

# SARA: tapping her opens the pages around her, tapping again closes them
shot("sara")
assert "Tap me to open the pages" in texts and "Shopping" not in labels
s.calm, seen = False, []
touch((640, 372), None)
until(lambda: seen.append(s.ring) or s.ring == 1, 3)
assert any(0.1 < one < 0.9 for one in seen), "it opens smoothly"
s.calm = True
shot("ring")
assert set(app.App.PARTS) and {name for name, _ in app.App.PARTS} <= set(labels) and {name for name, _ in app.App.PARTS} <= set(texts)
rects = [labels[name] for name, _ in app.App.PARTS] + [labels["SARA"], labels["Talk"]]
assert not any(a.colliderect(b) for n, a in enumerate(rects) for b in rects[:n]) and all(pygame.Rect(0, 0, 1280, 800).contains(r) for r in rects)
touch((640, 372), None)
draw()
assert s.ring == 0 and "Shopping" not in labels
touch((640, 372), None)
draw()
draw()
s.calm = False  # a page opens as a growing circle
touch(labels["Shopping"].center, None)
assert s.page == "Shopping" and s.reveal and s.reveal["at"][0] > 640
until(lambda: s.reveal and s.reveal.get("since") and time.monotonic() - s.reveal["since"] > 0.1)
pygame.image.save(s.screen, "/out/reveal.png")
until(lambda: not s.reveal)
s.calm = True
apart()
shot("strip")
tap("SARA")  # back to her, with the pages open
draw()
draw()
assert s.page == "Talk" and s.ring == 1
touch((640, 700), (640, 760), None)
assert s.page == "Talk"
s.go("Talk")
touch((900, 300), (900, 500), None)  # down: sleep
assert s.page == "Sleep"

# Spotify
touch(app.lofi.DISC_AT, None)
assert s.page == "Music"
apart()
shot("music")
assert {"Kun Faya Kun", "A. R. Rahman, Javed Ali", "On Kitchen", "7:51"} <= set(texts), texts
tap("Pause")
until(lambda: last() == ("/music", {"press": "pause"}))
apart()
tap("Disconnect")
shot("music_unlink")
assert s.page == "Unlink" and last()[0] != "/music/disconnect"
tap("Disconnect")
until(lambda: s.page == "Music" and last()[0] == "/music/disconnect")
s.around = {"music": False}

# SARA as a speaker in the Spotify app: each step has its own words
def ask_player(**now):
    pi["music"] = now
    s.ask_music()
    until(lambda: s.music.get("step", "ready") == now["step"])
    apart()


pi["music"] = {}
for step, words in (("key", "spotify-key.sh"), ("expired", "too old"), ("starting", "is starting"), ("waiting", "Pick SARA")):
    ask_player(step=step)
    shot("player_" + step)
    assert words in " ".join(texts), texts
    assert ("Connect Spotify" in labels) == (step == "key"), step
SONG = {"step": "ready", "active": True, "playing": True, "problem": "", "title": "Kun Faya Kun", "artist": "A. R. Rahman", "cover": "c9",
        "at": 61000, "long": 471000, "volume": 40}
ask_player(**dict(SONG, active=False, playing=False, title="", artist="", cover="", at=0, long=0))
shot("player_ready")
assert "In the Spotify app, play a song and pick SARA." in texts and "Disconnect" not in labels, texts
ask_player(**SONG)
until(lambda: s.music.get("title") and s.cover_url == "c9")
shot("player_song")
assert {"Kun Faya Kun", "On SARA", "Volume 40%"} <= set(texts), texts
pi["calls"].clear()
for label, call in (("Louder", {"press": "volume", "volume": 45}), ("Pause", {"press": "pause"}), ("Next", {"press": "next"})):
    tap(label)
    until(lambda: ("music_press", call) in pi["calls"])
s.wake_word = dict(s.wake_word, state="music")
s.go("Talk")
apart()
shot("player_talk")
assert "Music is playing" in texts, texts

# the song's words: three lines, the middle one bright, and they move up when the next one is sung
LINES = ["The kettle hums a morning tune", "सुबह की चाय और धूप", "The window lets the evening in", "", "A very long line about " + "a cat on a warm roof and " * 6, "ਚਾਹ ਤਿਆਰ ਹੈ"]
state["lyrics"] = [[n * 10000, words] for n, words in enumerate(LINES)]
pi["music"] = dict(SONG, title="Kitchen Song", at=15600, long=70000)
s.go("Sleep")
s.ask_music()
until(lambda: s.lyrics["lines"] and s.music["title"] == "Kitchen Song")
now = s.music["asked"]
seen = s.verses(now)
assert [(n, far, round(bright, 2)) for n, _, far, bright in seen] == [(0, -1, .5), (1, 0, 1), (2, 1, .5)], seen
s.awake_at = -99
for _ in range(40):
    s.shine_at -= .2
    draw()
assert s.shine == 0
shot("sleep_verse")
assert not any(name.startswith("card-") for name in s.room.shown), "left alone, the cards are gone"
for n in (0, 1, 2):  # the words end on the right, one under the other, clear of the cards and of the record
    image, (x, y), _ = s.room.shown["verse%d" % n]
    ink = image.get_bounding_rect(200)
    assert abs(x + ink.right - 1240) < 8 and x + ink.left > 480, (n, x, ink)
    assert y + ink.top > 270 and y + ink.bottom < 516, (n, y, ink)
s.lyrics["lines"] = [(0, "Dil से चाय, एक cup और!"), (10000, "ਚਾਹ ਤਿਆਰ ਹੈ, come home"), (20000, LINES[4])]
s.verse["at"] = None
shot("sleep_mixed")
s.lyrics["lines"] = [(n * 10000, words or "• • •") for n, words in enumerate(LINES)]
assert [part for _, part in s.verse_runs("Dil से चाय, एक cup", 30)] == ["Dil ", "से चाय", ", ", "एक ", "cup"], "no boxes where the script changes"
s.verse["at"] = None
s.verses(now)

# the record turns evenly, also when pictures come late
spin, at, steps = app.lofi.Spin(), 100.0, []
for n in range(600):
    at += .4 if n % 25 == 0 else .06 + .03 * (n % 3)
    old = spin.degrees
    steps.append((spin.on(at, True) - old) % 360)
usual = sorted(steps[100:])[250]
assert max(steps[100:]) < usual * 1.7 and min(steps[100:]) > usual * .6, (min(steps[100:]), usual, max(steps[100:]))
at, spin = 0.0, app.lofi.Spin()
for n in range(4000):
    at += .1
    spin.on(at, True)
    if n == 3000:
        begun, far = at, 0
    elif n > 3000:
        far += (spin.degrees - old) % 360
    old = spin.degrees
assert abs(far / (at - begun) - 360 / app.lofi.TURN) < .1, far
assert len({app.lofi.turned(s.room.label, d / 3).get_size() for d in range(0, 1080, 7)}) == 1, "the cover never wobbles"
assert s.verses(now + 5)[1][0] == 1 or s.verses(now + 5.05)
moving = s.verses(now + 5.3)
assert len(moving) >= 4 and any(0 < abs(far) % 1 < 1 for _, _, far, _ in moving), moving
later = s.verses(now + 5.7)
assert [(n, far) for n, _, far, _ in later] == [(1, -1), (2, 0), (3, 1)] and later[2][1] == "• • •", later
assert [n for n, *_ in s.verses(now + 60)] == [4, 5]
places = s.draw_page("dusk", time.monotonic())
s.verse["at"] = None

# the cards fade away, a touch brings them back, and only then a tap on them opens something
s.held = False
touch((600, 120), None)
assert s.page == "Sleep"
assert s.awake_at > time.monotonic() - 1
for _ in range(8):
    s.shine_at -= .2
    draw()
assert s.shine == 1
shot("sleep_glow")
assert s.action_at((600, 120)), "the alerts can be opened"
s.awake_at, s.room_key = -99, (*s.room_key[:2], [], *s.room_key[3:])
draw()
assert s.awake_at > time.monotonic() - 1, "a new alert shows itself"

# the left corners change the volume, by fives, and show it; many quick taps send only what matters
pi["calls"].clear()
s.volume = None
for _ in range(4):
    touch((200, 100), None)
assert s.volume == 60 and s.page == "Sleep"
shot("sleep_volume")
until(lambda: s.volume_sent)
assert [v["volume"] for a, v in pi["calls"] if a == "music_press"][-1] == 60, pi["calls"]
touch((200, 760), None)
assert s.volume == 55
s.volume = 42
assert s.set_volume(-5) and s.volume == 40
s.volume = 98
assert s.set_volume(5) and s.volume == 100 and s.set_volume(5) and s.volume == 100
until(lambda: s.volume_sent)
s.volume_at = -99
s.ask_music()
until(lambda: s.volume is None)
s.go("Music")
s.ask_music()
draw()
apart()
shot("player_verse")
assert s.verse_runs("தமிழ்", 30) is None, "no boxes for letters SARA does not have"
state["lyrics"] = []
pi["music"] = {"step": "missing"}
s.ask_music()
until(lambda: s.music.get("step") == "missing")
apart()
shot("music_none")
tap("Connect Spotify")
until(lambda: s.join_code and s.joining)
apart()
shot("spotify")
assert "Waiting for your phone" in texts and s.join_code.get_width() > 380
state["join"] = {"connected": False, "step": "signing", "problem": ""}
until(lambda: s.joining["step"] == "signing", 5)
draw()
assert "Waiting for you to sign in at Spotify." in texts
state["join"] = {"connected": False, "step": "signing", "problem": "Spotify was not allowed to connect. Sign in again and tap Agree."}
until(lambda: s.joining["problem"], 5)
shot("spotify_problem")
old, state["join"] = s.join_code, {"connected": False, "step": "", "problem": ""}  # too old: another code
until(lambda: s.join_code is not old and s.join_code, 5)
state["join"] = {"connected": True, "step": "", "problem": ""}
until(lambda: s.page == "Music", 5)
assert s.around["music"] and s.toast == "Spotify is connected"
s.around = {"music": False}

# left alone it falls asleep, but not while something is going on
s.go("Inventory")
s.touched = time.monotonic() - app.SLEEP_AFTER - 1
s.turn = threading.Event()
draw()
assert s.page == "Inventory"
s.turn, s.touched = None, time.monotonic() - app.SLEEP_AFTER - 1
draw()
assert s.page == "Sleep"
s.touched = time.monotonic()
s.go("Name")
s.touched = time.monotonic() - app.SLEEP_AFTER - 1
draw()
assert s.page == "Name", "someone may be typing"
s.touched = time.monotonic()

# the wallpaper: the Pi remembers it
assert s.scene == "dusk"
s.go("Wallpaper")
apart()
shot("wallpaper")
tap("Night")
until(lambda: ("look_set", {"scene": "night"}) in pi["calls"])
s.go("Home")
for scene in app.look.SCENES:
    s.scene = scene
    shot("home_" + scene)
s.scene = "auto"

# the Developer page: seven taps in the top right corner of the sleep screen, then the code
s.go("Sleep")
draw()
CORNER = (1260, 20)
s.unlocked = False
for _ in range(6):
    touch(CORNER, None)
touch((640, 500), None)  # somewhere else: starts again
for _ in range(6):
    touch(CORNER, None)
assert s.page == "Sleep"
touch(CORNER, None)
assert s.page == "Pin"
apart()
shot("pin")
for page in app.DEVELOPER:
    s.go(page)
    assert s.page == "Pin", "no way in without the code"


def enter(code):
    for digit in code:
        tap(digit)


enter("12")
tap("Delete")
enter("999")
assert s.page == "Pin" and "Wrong code. Try again." == s.pin_note
shot("pin_wrong")
for _ in range(4):
    enter("4321")
draw()
assert any(t.startswith("Too many tries. Wait") for t in texts)
enter("1234")
assert s.page == "Pin", "not even with the right code"
s.pin_wait = 0
enter("1234")
assert s.page == "Developer"
until(lambda: not s.checking and "backend" in s.links)
apart()
shot("developer")
assert {"Jetson backend", "Bluetooth speaker", "ESP32 camera", "Internet", "Low power. Use a 5.1 V, 2.5 A supply", "Home, 192.168.1.9",
        "No speaker connected", "Not set up"} <= set(texts), texts
assert s.links["backend"][0] == "good" and s.links["wifi"][0] == "good"
pi["health"] = {}  # an older service on the Pi
tap("Check again")
until(lambda: not s.checking)
assert s.links["pi"][0] == "warn"

# restore defaults: what goes, two emails, two codes
INFO = {"ready": False, "minutes": 10, "clears": ["everyone's profiles and what SARA knows about them", "her memory of each person (and of people deleted before) and their voice recordings",
        "likes, dislikes, diet rules and other preferences", "the stock and the shopping list", "chosen voice and models, and her mood"],
        "keeps": ["the training archive (photos, bills and confirmed labels)", "what was said to SARA (without names)", "the AI's guesses and the AI-call log",
                  "the product catalog and prices", "bills and spending"]}
state["resetinfo"] = INFO
tap("Restore defaults")
assert s.page == "Reset"
until(lambda: s.loaded.get("reset"))
apart()
shot("reset_off")
assert "Continue" not in labels and "Not set up on the Jetson yet" in " ".join(texts), texts
s.go("Developer")
INFO["ready"] = True
tap("Restore defaults")
until(lambda: s.loaded.get("reset"))
apart()
shot("reset")
tap("Continue")


def type_in(words):
    draw()
    for key in words:
        if key not in labels:
            tap("#+=" if not key.isalnum() else "123" if key.isdigit() else "abc")
        tap(key)


type_in("asha")
tap("@gmail.com")
state["posted"].clear()
tap("Send codes")
assert not state["posted"], "one email is not enough"
s.tap((1000, 140))
type_in("ben@home.in")
apart()
shot("reset_emails")
assert s.approval["typed"] == ["asha@gmail.com", "ben@home.in"]
state["reset"] = [(403, {"error": "These aren't the emails that can approve a reset"}), (200, {"id": "a" * 32})]
tap("Send codes")
until(lambda: s.approval["note"])
shot("reset_refused")
assert s.page == "Approve" and s.approval["typed"][0] == "asha@gmail.com"
tap("Send codes")
until(lambda: s.page == "Codes")
assert json.loads(state["posted"][-1][1]) == {"emails": ["asha@gmail.com", "ben@home.in"]}
assert s.approval["typed"] == ["", ""] and not any("gmail" in str(key) for key in s.words), "the emails are not kept"
state["reset"] = [(200, {"wrong": "The codes don't match (4 tries left)"}), (200, {"over": "Too many wrong codes; send them again"}),
                  (200, {"cleared": {"people": 3, "facts": 14, "preferences": 1, "voice_recordings": 0, "routines": 2, "stock_lots": 21, "list_entries": 6}})]
type_in("123456654321")
apart()
shot("reset_codes")
assert s.approval["typed"] == ["123456", "654321"]
tap("Restore defaults")
until(lambda: s.approval["note"])
assert s.approval["typed"] == ["", ""]
apart()
shot("reset_wrong")
assert "The codes don't match (4 tries left)" in " ".join(texts)
type_in("123456654321")
tap("Restore defaults")
until(lambda: s.approval.get("over"))
apart()
shot("reset_over")
assert "Send new codes" in labels and "Restore defaults" not in labels
s.approval.update(over=False, until=time.monotonic() - 1)
draw()
assert "Send new codes" in labels, "the time is up"
s.go("Sleep")
assert not s.approval and not s.unlocked, "falling asleep forgets what was typed"
s.unlocked = True
s.go("Codes")
s.approval = {"typed": ["", ""], "at": 0, "note": "", "busy": False, "id": "a" * 32, "until": time.monotonic() + 500}
type_in("123456654321")
before, state["people"] = (state["people"], state["items"], state["low"]), []
state["items"], state["low"] = [], []
s.person = {"id": 4}
tap("Restore defaults")
until(lambda: s.page == "Cleared")
assert not s.people and not s.items and s.person is None and not s.approval and not s.unlocked
apart()
shot("reset_done")
assert {"21", "items in stock", "preference"} <= set(texts) and "voice recordings" not in texts
tap("Done")
assert s.page == "Talk"
state["people"], state["items"], state["low"] = before
s.jobs.put(None)
until(lambda: s.people and s.items)
s.unlocked = True
s.go("Developer")
tap("Weather")
apart()
for key in "pune":
    tap(key)
shot("town")
tap("Save")
until(lambda: s.page == "Developer")
assert ("/place", {"name": "Pune"}) in [(p, json.loads(b)) for p, b in state["posted"] if p == "/place"] and s.unlocked
tap("Wi-Fi")
until(lambda: not s.busy)
apart()
shot("wifi")
tap("Choose")
apart()
shot("password")
s.go("Developer")
pi["devices"] = [{"name": "Minipod", "mac": "AA", "connected": True, "known": True, "mic": True, "audio": True}, {
    "name": "A phone", "mac": "BB", "connected": False, "known": False, "mic": False, "audio": False}]
tap("Bluetooth")
until(lambda: s.devices and not s.busy)
s.show_toast("")
apart()
shot("bluetooth")
tap("Back")
tap("Live log")
until(lambda: isinstance(s.log, list))
apart()
shot("logs")
assert "Line 59" in texts and "Line 0" not in texts and "command" in "".join(texts), "the newest lines are seen first"
touch((700, 400), (700, 460), (700, 700), None)
s.speed = 0
draw()
assert not s.follow and "Line 59" not in texts
tap("Newest")
draw()
assert "Line 59" in texts
s.tap((NAV_X + 500, 760))  # a long line can be read in full
apart()
shot("log_line")
tap("Pause")
pi["log"] = pi["log"][:3]
time.sleep(0.1)
assert len(s.log) == 61
tap("Voice")
until(lambda: s.log and len(s.log) == 3)
assert ("logs", {"source": "voice"}) in pi["calls"]
s.go("Developer")
stopped = len(pi["calls"])
s.go("Touch")
apart()
touch((600, 500), None)
assert len(s.dots) == 1
s.go("Esp")
until(lambda: not s.checking)
apart()
app.CAM = "http://127.0.0.1:9"  # nothing there
s.check_links()
until(lambda: not s.checking and s.links["camera"][0] == "bad")
s.links["camera"] = ("good", "Good signal, on for 3 h", {"version": "8", "signal_dbm": -61, "uptime_s": 10800, "light": False, "saved_wifi": True})
apart()
shot("esp")
s.go("Home")
s.go("Developer")
assert s.page == "Pin", "leaving locks it"
s.unlocked = True
s.go("Developer")
s.touched -= app.LOCK_AFTER + 1
draw()
assert s.page == "Sleep" and not s.unlocked, "and so does walking away"
app.PHONE_URL = "https://192.168.1.9:8443/phone"
s.unlocked, s.touched = True, time.monotonic()
s.go("Phone")
apart()
s.drop_talk()
s.go("Talk")
shot("talk_idle")
s.talk = {"state": "listening"}
until(lambda: s.voice_peak == 0.8 and s.loud > 0.7)
shot("talk_listening")
assert "I stop by myself when you finish." in texts


def reach():  # how far the highest wave goes from SARA's middle
    return max(((x - 640) ** 2 + (y - 372) ** 2) ** 0.5 for _, ring in s.waves(9, "listening", app.ACCENT, 1) for x, y in ring)


loud, sound["heard"] = reach(), 0.4
until(lambda: s.voice_peak == 0.4 and s.loud < 0.45)
middle, sound["heard"] = reach(), 0.02
until(lambda: s.voice_peak == 0.02 and s.loud < 0.06)
s.listened -= 4
shot("talk_quiet")
assert 235 > loud > middle + 20 > reach() + 40, "the waves are as high as the voice is loud"
assert "I can barely hear you. Come closer or speak up." in texts
sound["heard"] = 0.8
s.talk = {"state": "thinking"}
shot("talk_thinking")
s.talk = {"state": "problem", "reply": "I didn't hear anything. Try again, closer to the microphone."}
shot("talk_problem")
s.talk = {"state": "idle"}
for page in ("Camera", "Scan", "Number", "Inventory", "People"):
    s.go(page)
    apart()
    shot("page_" + page.lower())
s.splash_until = time.monotonic() + 0.6
shot("splash")
print("Screen: all checks passed")
os._exit(0)
