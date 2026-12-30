"""The Pi's API in front of the real backend. Run with the backend's Python environment:
    python tests/test_jetson.py <backend folder>"""
import io
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave

HERE = os.path.dirname(os.path.abspath(__file__))


def tone():
    """One second of sound; the backend doesn't send silence to its speech model."""
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 7))) for i in range(16000)))
    return out.getvalue()


WAV = tone()


def call(path, body=None, port=18098, token="tok"):
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), body, {
                "X-Sara-Token": token, "Content-Type": "application/json"}), timeout=30) as reply:
            data = reply.read()
            return reply.status, data if reply.headers["Content-Type"] == "audio/wav" else json.loads(data)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def ok(path, body=None, **k):
    status, reply = call(path, body, **k)
    assert status in (200, 201), (path, status, reply)
    return reply


def backend(path, body=None):
    return ok(path, body, port=18011, token="btok")


def line(name):
    found = [i for i in ok("/items") if i["name"] == name]
    return found[0] if found else None


def restore_defaults():
    """Two emailed codes clear the home; everything that goes wrong is said in plain words."""
    mails, down = os.environ["SARA_TEST_MAILS"], os.environ["SARA_TEST_MAILS"] + ".down"
    info = ok("/reset")
    assert info["ready"] is True and info["minutes"] == 10 and info["clears"] and info["keeps"] and "@" not in json.dumps(info)
    for emails in (None, [], ["a@example.com"], ["a@example.com", ""], ["a@example.com", 5]):
        assert call("/reset/start", {"emails": emails})[0] == 400
    status, said = call("/reset/start", {"emails": ["asha@example.com", "wrong@example.com"]})
    assert status == 403 and "can approve" in said["error"], said
    open(down, "w").close()
    status, said = call("/reset/start", {"emails": ["asha@example.com", "ben@example.com"]})
    assert status == 503 and "send the email" in said["error"], said
    os.unlink(down)

    def codes():
        request = ok("/reset/start", {"emails": ["Ben@example.com ", "asha@example.com"]})["id"]
        with open(mails) as f:
            return request, [row.split()[1] for row in f.read().splitlines()[-2:]]
    request, right = codes()
    wrong = [right[0], "000000" if right[1] != "000000" else "111111"]
    ok("/people", {"first": "Tara", "last": "Rao"})
    assert "4 tries left" in ok("/reset/%s/confirm" % request, {"codes": wrong})["wrong"]
    for _ in range(4):
        said = ok("/reset/%s/confirm" % request, {"codes": wrong})
    assert "Too many wrong codes" in said["over"] and "send the codes again" in ok("/reset/%s/confirm" % request, {"codes": right})["over"]
    assert ok("/people"), "nothing is cleared yet"
    request, right = codes()
    cleared = ok("/reset/%s/confirm" % request, {"codes": right[::-1]})["cleared"]
    assert cleared["people"] >= 1 and ok("/people") == [] == ok("/shopping") and not any(i["quantity"] for i in ok("/items")), cleared
    status, said = call("/reset/start", {"emails": ["asha@example.com", "ben@example.com"]})
    assert status == 429 and "hour" in said["error"], said
    assert call("/reset/" + "g" * 32 + "/confirm", {"codes": right})[0] == 404
    # the answer gets lost: SARA looks whether it happened
    import jetson
    real = jetson.ask
    for left, expected in (([], {"cleared": None}), ([{"id": 1}], None)):
        def lost(method, path, *_a):
            if method == "POST":
                raise jetson.ApiError(504, "late")
            return left
        jetson.ask = lost
        try:
            assert jetson.confirm_reset({"codes": ["123456", "654321"]}, "a" * 32) == expected
        except jetson.ApiError as e:
            assert expected is None and "Nothing seems" in str(e)
    jetson.ask = real


def her_own_words():
    """When SARA goes on listening, now that she says everything her way."""
    sys.path.insert(0, HERE + "/../server")
    import jetson
    jetson.open_chat = lambda reply: None
    for more, asks in (({"listening": True}, True), ({"listening": False}, False), ({}, False),
                       ({"listening": True, "pending": True, "command_id": 4}, False)):  # then it is a yes or no
        answer = jetson.heard(dict({"reply": "I'm good! How was college?", "actions": [{"message": "Say that again?", "changed": False}]}, **more))
        assert answer["asks"] is asks and answer["pending"] is bool(more.get("pending")), answer
    long = jetson.heard({"reply": "Easy one.", "details": "## Dal\n**1.** Wash the dal\n- salt\n  * turmeric\n\n2 * 3 spoons\n"})["details"]
    assert long == "Dal\n1. Wash the dal\n• salt\n  • turmeric\n\n2 * 3 spoons", repr(long)
    assert jetson.heard({"reply": "Hi", "details": None})["details"] is None and jetson.fuller({"details": " \n"}) is None


def run():
    her_own_words()
    for _ in range(300):
        try:
            if call("/health")[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.1)
    assert ok("/people") == [] and ok("/alerts") == []
    raj, prateek = (backend("/people", {"name": n})["id"] for n in ("Raj Sharma", "Prateek Rao"))
    assert ok("/people") == [{"id": prateek, "name": "Prateek Rao", "first": "Prateek", "last": "Rao", "short": "Prateek"},
                             {"id": raj, "name": "Raj Sharma", "first": "Raj", "last": "Sharma", "short": "Raj"}]

    # shared items work as before
    ok("/items", {"name": "Rice", "unit": "kg", "quantity": 5, "category": "Grains", "person": raj})
    rice = line("Rice")
    assert (rice["quantity"], rice["unit"]) == (5, "kg") and "personal" not in rice
    for delta in (1, -0.5):
        ok("/items/%d/adjust" % rice["id"], {"delta": delta, "unit": "kg"})
    assert line("Rice")["quantity"] == 5.5

    # personal items: a line for each person, and + and - change only that person's stock
    soap = backend("/products", {"name": "Soap", "brand": "Dove", "base_unit": "pcs", "category": "personal care",
                                 "personal": True})["id"]
    assert (line("Dove Soap")["quantity"], line("Dove Soap")["owner_id"]) == (0, None)
    ok("/items/%d/adjust" % soap, {"delta": 2, "unit": "pcs", "owner_id": None})
    for owner, count in ((raj, 3), (prateek, 1)):
        ok("/items/%d/adjust" % soap, {"delta": count, "unit": "pcs", "owner_id": owner})
    names = ("Raj's Dove Soap", "Prateek's Dove Soap", "Dove Soap")
    amounts = lambda: [(line(n) or {"quantity": None})["quantity"] for n in names]
    assert amounts() == [3, 1, 2]
    ok("/items/%d/adjust" % soap, {"delta": -1, "unit": "pcs", "owner_id": raj})
    assert amounts() == [2, 1, 2]
    ok("/items/%d/adjust" % soap, {"delta": -1, "unit": "pcs", "owner_id": None})
    assert amounts() == [2, 1, 1], "nobody's soap must not be taken from someone"
    ok("/items/%d/adjust" % soap, {"delta": -5, "unit": "pcs", "owner_id": None})
    assert amounts() == [2, 1, None]
    ok("/items", {"name": "Dove Soap", "unit": "pcs", "quantity": 1, "category": "Household", "person": prateek})
    assert amounts() == [2, 2, None]
    for wrong in ("1", True, 0, 1.5):
        assert call("/items/%d/adjust" % soap, {"delta": 1, "unit": "pcs", "owner_id": wrong})[0] == 400, wrong

    # only her name: she goes on listening
    said = ok("/voice/text", {"text": "Sara"})
    assert said["asks"] and not said["pending"] and said["details"] is None and said["reply"], said

    # a follow-up question, then yes
    said = ok("/voice/text", {"text": "bought soap"})
    print(said)
    assert said["asks"] and not said["pending"] and said["reply"].startswith("Whose Dove Soap")
    said = ok("/voice/text", {"text": "Raj's"})
    print(said)
    assert said["pending"] and not said["asks"] and "for Raj" in said["reply"]
    done = ok("/voice/text", {"text": "haan"})
    assert not done["pending"] and not done["asks"] and amounts() == [3, 2, None], done

    # who is speaking: typed, and as a recording
    said = ok("/voice/text", {"text": "bought my soap", "person": prateek})
    assert said["pending"] and "for Prateek" in said["reply"], said
    ok("/voice/%d/cancel" % said["command_id"], {})
    said = ok("/voice?person=%d" % raj, WAV)
    assert said["pending"] and "for Raj" in said["reply"], said
    ok("/voice/%d/confirm" % said["command_id"], {})
    assert amounts() == [4, 2, None]
    assert "Who is speaking" in ok("/voice", WAV)["reply"]
    status, reply = call("/voice?person=999", WAV)
    assert status == 404 and "Choose the name again" in reply["error"], reply
    assert call("/voice/text", {"text": "add milk", "person": "Raj"})[0] == 400
    assert call("/voice?person=1&x=2", WAV)[0] == 404

    # running low
    ok("/voice/text", {"text": "add milk"}), ok("/voice/text", {"text": "yes"})
    milk = line("Milk")["id"]
    milks = lambda path="/alerts": [a for a in ok(path) if a["product_id"] == milk]
    assert milks() == []
    put = urllib.request.Request("http://127.0.0.1:18011/routines", json.dumps(
        {"product_id": milk, "amount": 1, "unit": "l", "every_days": 1}).encode(),
        {"X-Sara-Token": "btok", "Content-Type": "application/json"}, method="PUT")
    urllib.request.urlopen(put).read()
    ok("/shopping", {"product_id": rice["id"]})  # any change asks the backend again
    low = milks()
    print(ok("/alerts"))
    assert [(a["product_id"], a["out"], a["on_list"]) for a in low] == [(milk, False, False)]
    assert low[0]["message"].startswith("Milk: about 2 days")
    ok("/shopping", {"product_id": milk})
    assert milks()[0]["on_list"] and len(milks("/alerts?person=%d" % raj)) == 1
    assert call("/alerts?person=999")[0] == 404 and call("/alerts?person=x")[0] == 404
    # an either-or question: yes, no and cancel each do something else
    juice = lambda: {i["name"]: i["quantity"] for i in ok("/items") if "uice" in i["name"]}
    ok("/items", {"name": "Juice", "unit": "L", "quantity": 1, "category": "Drinks"})
    said = ok("/voice/text", {"text": "juice for Raj"})
    print(said)
    assert said["pending"] and said["yes_means"] and said["no_means"]
    ok("/voice/%d/drop" % said["command_id"], {})
    assert juice() == {"Juice": 1}, "cancel changes nothing"
    said = ok("/voice/text", {"text": "juice for Raj"})
    done = ok("/voice/%d/cancel" % said["command_id"], {})
    assert juice() == {"Juice": 2}, "no adds it for everyone"

    # SARA's voice
    assert done["speech"] and ok("/speech/" + done["speech"])[:4] == b"RIFF"
    assert ok("/speech/" + ok("/voice/text", {"text": "juice for Raj"})["speech"])[8:12] == b"WAVE"
    ok("/voice/text", {"text": "cancel"})
    assert call("/speech/" + "0" * 32)[0] == 404 and call("/speech/abc")[0] == 404
    assert call("/speech/" + done["speech"], token="wrong")[0] == 401
    voices = lambda: [(v["id"], v["in_use"], v["ready"]) for v in ok("/voices")]
    assert voices() == [("sara", True, True), ("sara-hindi", False, True), ("broken", False, False)], voices()
    assert ok("/voices/try", {"voice": "sara-hindi"})[:4] == b"RIFF" and voices()[0][1]
    ok("/voices", {"voice": "sara-hindi"})
    assert voices()[1][1] and not voices()[0][1]
    assert call("/voices", {"voice": "nobody"})[0] == 422 and call("/voices", {})[0] == 400

    # whose: chosen on the Add page, and changed later
    status, reply = call("/items", {"name": "Rice", "unit": "kg", "quantity": 1, "category": "Grains", "owner": raj})
    assert status == 409 and "shared by everyone" in reply["error"] and line("Rice")["quantity"] == 5.5
    ok("/items", {"name": "Comb", "unit": "pcs", "quantity": 1, "category": "Household", "owner": raj, "person": prateek})
    comb = line("Raj's Comb")
    assert comb["owner_id"] == raj and comb["product"] == "Comb"
    ok("/items/%d/share" % rice["id"], {"personal": True})
    assert line("Rice")["personal"] and line("Rice")["owner_id"] is None and line("Rice")["quantity"] == 5.5
    ok("/items/%d/share" % rice["id"], {"personal": False})
    assert "personal" not in line("Rice") and call("/items/%d/share" % rice["id"], {"personal": 1})[0] == 400

    # the shopping list says whose; one entry for each person
    for owner in (raj, prateek, raj):
        ok("/shopping", {"product_id": soap, "owner_id": owner})
    names = [e["name"] for e in ok("/shopping")]
    assert {(e["type"], e["owner_id"]) for e in ok("/shopping")} >= {("Household", raj), ("Household", prateek), ("Dairy", None)}
    assert sorted(n for n in names if "Soap" in n) == ["Dove Soap (for Prateek)", "Dove Soap (for Raj)"], names
    ok("/shopping/%d/done" % next(e["id"] for e in ok("/shopping") if e["name"].endswith("Raj)")), {})
    assert not line("Raj's Dove Soap")["on_list"] and line("Prateek's Dove Soap")["on_list"]

    # pictures: suggested from the name, or chosen and remembered
    assert (line("Rice")["emoji"], line("Milk")["emoji"], line("Prateek's Dove Soap")["emoji"]) == ("🍚", "🥛", "🧼")
    assert {e["emoji"] for e in ok("/shopping") if "Soap" in e["name"]} == {"🧼"}
    ok("/items", {"name": "Bhujia", "unit": "pcs", "quantity": 1, "category": "Snacks", "emoji": "🥜"})
    assert line("Bhujia")["emoji"] == "🥜" and ok("/emojis")[0][0]
    ok("/items/%d/emoji" % line("Bhujia")["id"], {"emoji": "🌶️"})
    assert line("Bhujia")["emoji"] == "🌶️"
    assert call("/items/1/emoji", {"emoji": "<b>"})[0] == 400 and call("/items/1/emoji", {})[0] == 400
    assert call("/items", {"name": "X", "unit": "pcs", "quantity": 1, "category": "Snacks", "emoji": 5})[0] == 400 and not line("X")
    ok("/items", {"name": "Lays", "unit": "pcs", "quantity": 1, "category": "Snacks", "emoji": "🍿"}, port=18097)  # the Pi's own
    assert ok("/items", port=18097)[0]["emoji"] == "🍿"
    ok("/shopping", {"product_id": 1}, port=18097)
    assert ok("/shopping", port=18097)[0]["emoji"] == "🍿"

    # people: add, rename, their things, delete and hand over
    assert call("/people", {"name": "Sam"})[0] == 400 and call("/people", {"first": "Sam", "last": " "})[0] == 400
    sam = ok("/people", {"first": "raj", "last": "kumar"})["id"]
    assert {p["short"] for p in ok("/people")} == {"Raj Sharma", "Raj Kumar", "Prateek"} and line("Raj Sharma's Comb"), "two Rajs are kept apart"
    assert call("/people", {"first": "Raj", "last": "Sharma"})[0] == 409
    ok("/people/%d/rename" % sam, {"first": "Sam", "last": "Das"})
    assert call("/people/%d/rename" % sam, {"first": "Raj", "last": "Sharma"})[0] == 409 and "Sam Das" in str(ok("/people")) and line("Raj's Comb")
    assert ok("/people/%d" % sam) == []
    things = ok("/people/%d" % raj)
    print(things)
    assert [(t["name"], t["quantity"]) for t in things] == [("Comb", 1), ("Dove Soap", 4)]
    assert [t["emoji"] for t in things] == [line("Raj's Comb")["emoji"], "🧼"]
    ok("/people/%d/delete" % raj, {"give_to": sam})
    assert line("Sam's Comb") and not line("Raj's Comb") and call("/people/%d" % raj)[0] == 404
    ok("/people/%d/delete" % sam, {"give_to": None})
    assert line("Comb")["owner_id"] is None and [p["name"] for p in ok("/people")] == ["Prateek Rao"]

    # tastes: a rule, an allergy, likes about an item and a brand, and one for everyone
    me = ok("/people")[0]["id"]
    mine, home = "/tastes/%d" % me, "/tastes/0"
    assert ok(mine) == [] and call("/tastes/999", {"rule": "vegan", "strict": False})[0] in (404, 422)
    ok(mine, {"rule": "vegetarian", "strict": False})
    ok(mine, {"rule": "peanuts", "strict": True})
    ok(mine, {"about": "Milk", "liking": 2})
    ok(mine, {"about": "Harvest Gold", "liking": -2})
    ok(home, {"about": "Amul", "liking": 1})
    backend("/preferences/qualities", {"person_id": me, "quality": "low sugar", "want": 1, "category": "biscuits"})
    rows = ok(mine)
    print(rows)
    assert [(t["kind"], t["text"]) for t in rows] == [
        ("rule", "Vegetarian"), ("rule", "Allergic to peanuts"), ("like", "Prateek hates Harvest Gold"),
        ("like", "Prateek loves Milk"), ("quality", "Wants low sugar biscuits")], rows
    assert rows[1]["strict"] and not rows[0]["strict"] and [t["text"] for t in ok(home)] == ["Everyone likes Amul"]
    for bad in ({}, {"rule": "vegan"}, {"about": "Milk", "liking": 0}, {"about": "Milk", "liking": True}, {"about": "", "liking": 1}):
        assert call(mine, bad)[0] == 400, bad
    ok("/tastes/rule/%d/delete" % rows[0]["id"], {})
    assert len(ok(mine)) == 4 and call("/tastes/rule/999/delete", {})[0] == 404 and call("/tastes/person/1/delete", {})[0] == 404

    # the buying plan: a hated brand is left out, and why; another product can be chosen
    for entry in ok("/shopping"):
        ok("/shopping/%d/done" % entry["id"], {})
    ok("/items", {"name": "Brown Bread", "unit": "g", "quantity": 400, "category": "Grains"})
    ok("/items", {"name": "Dragonfruit", "unit": "pcs", "quantity": 1, "category": "Fruit"})
    for name in ("Brown Bread", "Dragonfruit"):
        ok("/shopping", {"product_id": line(name)["id"]})
    plan = ok("/plan", {})
    print(plan)
    [group], [missing] = plan["groups"], plan["missing"]
    [bread] = group["items"]
    assert (group["place"], group["total"], bread["name"], bread["key"]) == ("Zepto", 80, "Britannia Brown Bread", "br"), plan
    assert group["fees"][0]["amount"] == 35 and missing["label"] == "Dragonfruit" and plan["summary"]
    assert "Harvest Gold" in bread["left_out"][0]["name"] and "hates" in bread["left_out"][0]["why"]
    assert bread["product_id"] == line("Brown Bread")["id"]
    assert [a["id"] for a in ok("/apps")] == ["zepto", "instamart"] and [(a["on"], a["ready"]) for a in ok("/apps")] == [(True, True), (False, False)]
    found = ok("/apps/zepto/search", {"q": "Brown Bread"})
    assert {o["key"] for o in found} >= {"hg", "br"} and call("/apps/nope/search", {"q": "x"})[0] == 404
    ok("/apps/zepto/choice", {"product_id": bread["product_id"], "key": "hg"})
    assert call("/apps/zepto/choice", {"product_id": True, "key": "hg"})[0] == 400
    ok("/apps/zepto", {"on": False})
    assert not ok("/apps")[0]["on"] and call("/apps/zepto", {"on": 1})[0] == 400
    ok("/apps/zepto", {"on": True})

    # undo: only what was said, and it says when there is nothing
    said = ok("/voice/text", {"text": "add milk"})
    before = line("Milk")["quantity"]
    ok("/voice/%d/confirm" % said["command_id"], {})
    assert line("Milk")["quantity"] == before + 2
    done = ok("/undo", {})
    print(done)
    assert done["reply"] and not done["pending"] and line("Milk")["quantity"] == before

    # "How did you like it?": asked once, when the first pack of another brand is finished
    old = backend("/products", {"name": "Toothpaste", "brand": "Pepsodent", "category": "personal care", "base_unit": "pcs"})["id"]
    new = backend("/products", {"name": "Toothpaste", "brand": "Colgate", "category": "personal care", "base_unit": "pcs"})["id"]
    for product in (old, new):
        ok("/items/%d/adjust" % product, {"delta": 1, "unit": "pcs"})
        asked = ok("/items/%d/adjust" % product, {"delta": -1, "unit": "pcs"})
    assert "Colgate" in asked["question"], asked
    question, *others = ok("/questions")  # newest first
    for other in others:
        ok("/questions/%d" % other["id"], {"skip": True})
    assert len(ok("/questions")) == 1
    assert question["text"] == asked["question"]
    assert call("/questions/%d" % question["id"], {"liking": 5})[0] == 400
    ok("/questions/%d" % question["id"], {"liking": 2})
    assert ok("/questions") == [] and "Everyone loves Colgate Toothpaste" in [t["text"] for t in ok(home)]

    # getting to know someone: by voice after adding them, and from the screen
    said = ok("/voice/text", {"text": "add Mina"})
    assert said["asks"] and not said["pending"] and "last name" in said["reply"], said
    said = ok("/voice/text", {"text": "add Mina Das"})
    assert said["pending"] and said["chat"] is None and not said["changed"], said
    done = ok("/voice/%d/confirm" % said["command_id"], {})
    mina = next(p["id"] for p in ok("/people") if p["name"] == "Mina Das")
    assert done["asks"] and "What do you do" in done["reply"], done
    assert done["chat"] == {"person": mina, "name": "Mina Das", "open": True, "asked": 1, "of": 8, "noted": [], "about": ""}
    said = ok("/voice", WAV)  # any voice now answers Mina's question
    assert said["asks"] and said["chat"]["asked"] == 2 and said["chat"]["noted"] == ["plays badminton"], said
    known = ok("/people/%d/about" % mina)
    assert known["recordings"] == 1 and [f["text"] for f in known["facts"]] == ["Plays badminton"]
    ok("/people/%d/recordings/delete" % mina, {})
    ok("/people/%d/about/%d/delete" % (mina, known["facts"][0]["id"]), {})
    ok("/people/%d/about" % mina, {"text": "college till 5"})
    known = ok("/people/%d/about" % mina)
    assert known["recordings"] == 0 and [f["text"] for f in known["facts"]] == ["College till 5"]
    said = ok("/people/%d/chat/answer" % mina, {"text": "I am vegetarian"})
    assert said["pending"] and not said["asks"] and said["text"] == "I am vegetarian", said
    assert call("/people/%d/chat/answer" % mina, {"text": "tea"})[0] == 409, "yes or no first"
    done = ok("/voice/%d/confirm" % said["command_id"], {})
    assert done["asks"] and "vegetarian" in " ".join(done["chat"]["noted"]).lower(), done
    assert ok("/people/%d/chat" % mina)["chat"] == done["chat"]
    said = ok("/people/%d/chat/answer" % mina, {"text": "skip"})
    assert said["chat"]["asked"] == done["chat"]["asked"] + 1
    end = ok("/people/%d/chat/stop" % mina, {})
    assert not end["chat"]["open"] and not end["asks"] and "noted" in end["reply"]
    assert call("/people/%d/chat" % mina)[0] == 404
    assert "has ended" in call("/people/%d/chat/answer" % mina, {"text": "tea"})[1]["error"]
    first = ok("/people/%d/chat" % mina, {})
    assert first["asks"] and first["speech"] and first["chat"]["asked"] == 1
    ok("/people/%d/chat/stop" % mina, {})
    assert call("/people/%d/about" % mina, {"text": " "})[0] == 400
    ok("/people/%d/delete" % mina, {})
    # she comes back, and SARA asks whether it is her
    again = ok("/people", {"first": "Mina", "last": "Das"})["id"]
    said = ok("/people/%d/chat" % again, {})
    assert said["chat"]["about"] == "back" and said["asks"] and "who was here before" in said["reply"], said
    said = ok("/people/%d/chat/answer" % again, {"text": "yes"})
    assert "Welcome back" in said["reply"] and [f["text"] for f in ok("/people/%d/about" % again)["facts"]], said
    ok("/people/%d/delete" % again, {})

    restore_defaults()
    for path in ("/reset", "/people/1/chat", "/people/1/about", "/questions", "/apps", "/tastes/0", "/alerts", "/people", "/voices", "/speech/" + "a" * 32):
        status, reply = call(path, port=18097)
        assert status == 503, (path, status, reply)
        assert call(path, token="wrong")[0] == 401


if __name__ == "__main__":
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(PYTHONDONTWRITEBYTECODE="1", SARA_HOST="127.0.0.1", SARA_TOKEN="tok", SARA_PERSONALITY="false")
    with tempfile.TemporaryDirectory() as folder:
        os.mkdir(folder + "/local")
        api = [sys.executable, HERE + "/../server/sara_api.py"]
        os.environ["SARA_TEST_MAILS"] = folder + "/mails"
        env.update(SARA_TEST_MAILS=folder + "/mails", SARA_RESET_EMAILS="asha@example.com,ben@example.com",
                   SARA_SMTP_USER="sara@example.com", SARA_SMTP_PASSWORD="pretend")
        running = [
            subprocess.Popen([sys.executable, HERE + "/backend_server.py", os.path.abspath(sys.argv[1]), "18011",
                              folder + "/data"], env=env),
            subprocess.Popen(api, env=dict(env, SARA_PORT="18098", SARA_DB=folder + "/unused.db",
                                           SARA_BACKEND_URL="http://127.0.0.1:18011", SARA_BACKEND_TOKEN="btok")),
            subprocess.Popen(api, env=dict(env, SARA_PORT="18097", SARA_DB=folder + "/local/local.db"))]
        try:
            run()
            print("Jetson inventory: all checks passed")
        finally:
            for process in running:
                process.terminate()
            for process in running:
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:  # the test backend sometimes hangs while it stops
                    process.kill()
